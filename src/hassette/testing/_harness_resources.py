"""The test harness's root and the doubles it builds in place of services that touch the outside world.

``HarnessHassette`` is a real ``Hassette``: it builds the whole production tree and starts it in production's
startup waves. It overrides only the root's factory methods (``Hassette._build_*``), each returning a
``Resource``-subclass double that does no outside I/O: no network, no file, no port. Every other service is the
production one.
"""

import asyncio
import contextlib
import inspect
import itertools
from collections.abc import Callable, Coroutine, Generator, Mapping
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from hassette.clock import Clock
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.config import HassetteConfig
from hassette.core.api_resource import ApiResource
from hassette.core.command_executor import CommandExecutor, job_owner_bucket
from hassette.core.core import Hassette
from hassette.core.database.service import DatabaseService
from hassette.core.database.session_manager import SessionManager
from hassette.core.database.telemetry.lifecycle_rows import LifecycleChange
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.core.file_watcher import FileWatcherService
from hassette.core.integration_service import CommitCounts, IntegrationService
from hassette.core.integration_store import InstanceKey, StoredRow
from hassette.core.state_proxy import StateProxy
from hassette.core.web_api_service import WebApiService
from hassette.core.web_ui_watcher import WebUiWatcherService
from hassette.core.websocket_service import WebsocketService
from hassette.error_context import ErrorContext
from hassette.exceptions import HassetteError
from hassette.integration.declarations import CommittedEntity, Declaration, EntityState, IntegrationPlatform
from hassette.resources.base import Resource
from hassette.resources.failure_report import FailureSinkT
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service
from hassette.task_bucket.task_bucket import TaskBucket, bucket_owner
from hassette.testing._ws_mocks import mark_websocket_service_connected
from hassette.testing.config import TEST_TOKEN
from hassette.testing.fake_states import FakeStates

if TYPE_CHECKING:
    from hassette.events import AnyEvent, HassStateDict
    from hassette.integration.integration import Integration

T = TypeVar("T")

OFFLINE_EMPTY_READ_TYPES = frozenset({"get_config", "get_services"})
"""Read message types the offline websocket double answers with an empty dict."""

OFFLINE_LIST_PATHS = ("history/period", "logbook")
"""REST path prefixes the offline ``ApiResource`` double answers with an empty list. Entity states come from
``HarnessHassette.fake_states``, and other reads get ``{}``."""


_LIFECYCLE_METHODS = frozenset(
    {"serve", "on_initialize", "on_shutdown", "before_shutdown", "after_shutdown", "cleanup"}
)
"""``CommandExecutor`` methods ``HarnessCommandExecutor`` keeps real: its lifecycle hooks, not its commands."""

_REAL_METHODS = frozenset(
    {
        "execute",
        "execute_handler",
        "execute_job",
        "invoke_error_handler",
        "spawn_error_handler",
        "bind_execution_context",
        "unbind_execution_context",
        "get_drop_counters",
        "get_error_handler_failures",
        "get_filtered_count",
        "handle_failed_result",
        "log_timeout_rate_limited",
        "record_blocking_event",
    }
)
"""``CommandExecutor`` methods the double's mocks call through to: they write no database row."""

_STUBBED_METHODS = frozenset(
    {
        "enqueue_record",
        "register_listener",
        "register_job",
        "mark_listener_cancelled",
        "mark_job_removed",
        "mark_job_status",
        "clear_stale_job_timing",
        "reconcile_registrations",
        "upsert_app_manifest",
        "write_queue_open_or_report",
        "queue_row_write",
    }
)
"""``CommandExecutor`` methods whose real body would write to the database, so the double's mocks don't call through.

Every public method outside ``_LIFECYCLE_METHODS`` is in exactly one of this set and ``_REAL_METHODS``; the double
raises on one in neither, so a new database writer can't run for real, and a new execution method can't silently do
nothing. A private helper is covered only by the public method that calls it, so one that writes must be reached only
from ``_STUBBED_METHODS``."""


class OfflineHomeAssistantError(HassetteError):
    """Raised when code under ``HassetteHarness`` writes to Home Assistant through the root ``Api``.

    The harness is offline: its HA transport answers reads with the seeded states or empty results and refuses
    every write, so a framework service that writes to Home Assistant fails the test instead of the write being
    swallowed. App code under ``AppTestHarness`` writes through its ``FakeApi`` and never reaches this.
    """


def offline_write_error(what: str) -> OfflineHomeAssistantError:
    """The error a write on the offline HA transport raises, naming the write and the builder for a real one."""
    return OfflineHomeAssistantError(
        f"{what} needs Home Assistant, but HassetteHarness is offline. Use with_api_mock() to send REST calls "
        "to a local test server, or AppTestHarness, whose FakeApi records an app's calls."
    )


class HarnessHassette(Hassette):
    """The root the test harness builds: production's tree, with doubles for the services that touch the outside.

    The constructor stores which doubles to swap for a real service before it calls ``Hassette.__init__``, which is
    what calls the factory methods. ``report_service_failure`` reports a failure without routing it, so a required
    service failing in a harness never latches a fatal reason or requests shutdown.
    """

    fake_states: FakeStates
    """What Home Assistant knows about each entity. The offline doubles and ``FakeApi`` answer state reads from it."""

    def __init__(
        self,
        config: HassetteConfig,
        *,
        clock: Clock | None = None,
        api_mock_url: str | None = None,
        real_file_watcher: bool = False,
        failure_sink: FailureSinkT | None = None,
    ) -> None:
        """Build the harness root.

        Args:
            config: The config of the instance under test.
            clock: The instance clock.
            api_mock_url: The REST URL of a local test server; when given, the root runs a real ``ApiResource``
                against it instead of the offline double.
            real_file_watcher: Run the real ``FileWatcherService`` instead of its parked double.
            failure_sink: Receives each failure the root reports.
        """
        self._api_mock_url = api_mock_url
        self._real_file_watcher = real_file_watcher
        self.fake_states = FakeStates()
        super().__init__(config, clock=clock)
        self.failure_sink = failure_sink

    async def send_event(self, event: "AnyEvent") -> None:
        """Send an event, storing a ``state_changed`` event's result in ``fake_states`` first.

        In production Home Assistant has already stored the change by the time its event arrives.
        """
        self.fake_states.apply_event(event)
        await super().send_event(event)

    def _build_database_service(self) -> DatabaseService:
        return self.add_child(HarnessDatabaseService)

    def _build_integration_service(self) -> IntegrationService:
        return self.add_child(HarnessIntegrationService)

    def _build_command_executor(self) -> CommandExecutor:
        return self.add_child(HarnessCommandExecutor)

    def _build_session_manager(self) -> SessionManager:
        return self.add_child(HarnessSessionManager, database_service=self._database_service)

    def _build_websocket_service(self) -> WebsocketService:
        return self.add_child(HarnessWebsocketService)

    def _build_file_watcher(self) -> FileWatcherService:
        if self._real_file_watcher:
            return super()._build_file_watcher()
        return self.add_child(HarnessFileWatcherService)

    def _build_web_ui_watcher(self) -> WebUiWatcherService:
        return self.add_child(HarnessWebUiWatcherService)

    def _build_api_resource(self) -> ApiResource:
        if self._api_mock_url is not None:
            return self.add_child(
                ApiResource,
                rest_url=self._api_mock_url,
                headers_factory=lambda: {"Authorization": f"Bearer {TEST_TOKEN}"},
            )
        return self.add_child(OfflineApiResource)

    def _build_state_proxy(self) -> StateProxy:
        return self.add_child(HarnessStateProxy)

    def _build_telemetry_query_service(self) -> TelemetryQueryService:
        return self.add_child(HarnessTelemetryQueryService)

    def _build_web_api_service(self) -> WebApiService:
        return self.add_child(HarnessWebApiService)

    def report_service_failure(self, service: Service, exc: BaseException) -> None:
        """Report the failure without routing it: no fatal latch, no shutdown request.

        The serve wrapper's report reaches the log and ``failure_sink`` only through here, so this must still
        report; only the routing is skipped.
        """
        self.report_failure(service, exc)


class ParkedServeMixin:
    """A double's ``serve()`` that does no work: it parks until shutdown."""

    shutdown_event: asyncio.Event

    async def serve(self) -> None:
        await self.shutdown_event.wait()


class HarnessDatabaseService(ParkedServeMixin, DatabaseService):
    """Database double: reports ready, opens no file, runs no SQL, and closes each write coroutine unrun.

    A ``submit()`` returns ``None``, so ``SessionManager`` never gets a session id and ``try_session_id()`` returns
    ``None``. Tests that assert on database rows use a real ``Hassette`` with a real database on a temp directory.
    """

    required: ClassVar[bool] = True

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness database double (no file)")

    async def on_shutdown(self) -> None:
        pass

    async def cleanup(self) -> None:
        pass

    async def submit(self, coro: Coroutine[Any, Any, Any]) -> Any:
        coro.close()
        return None

    def enqueue(self, coro: Coroutine[Any, Any, Any]) -> bool:
        coro.close()
        return True

    def enqueue_if_ready(self, make_coro: Callable[[], Coroutine[Any, Any, Any]]) -> bool:
        make_coro().close()
        return True


class HarnessSessionManager(SessionManager):
    """Session-manager double: with no session, discards lifecycle rows instead of reporting each as dropped.

    In production a row with no session is a real loss. Under the harness, ``HarnessDatabaseService`` never gives out
    a session id, so every row would be reported as one. A test that builds the root on a real database and creates a
    session gets production's writes.
    """

    def write_lifecycle_row(self, build: Callable[[], LifecycleChange]) -> None:
        if self._session_id is None:
            return
        super().write_lifecycle_row(build)


class HarnessExecution(CommandExecutor):
    """Production's execution with the two hooks a test needs: ``pytest.fail()`` reporting and error-handler tracking.

    Kept apart from ``HarnessCommandExecutor``, which replaces these methods with mocks that call them.
    """

    required: ClassVar[bool] = True

    def __init__(self, hassette: Hassette, *, parent: Any = None) -> None:
        super().__init__(hassette, parent=parent)
        self._error_handler_tasks: set[asyncio.Task[None]] = set()

    async def execute(self, cmd: InvokeHandler | ExecuteJob) -> None:
        """Run production's ``execute``, reporting a ``pytest.fail()`` in the handler or job with its owner."""
        with self.reporting_test_failure(command_owner(cmd, fallback=self.task_bucket)):
            await super().execute(cmd)

    async def invoke_error_handler(self, handler: Callable[..., Any], ctx: ErrorContext, owner: Resource) -> None:
        """Run production's ``invoke_error_handler``, reporting a ``pytest.fail()`` in the handler with ``owner``."""
        with self.reporting_test_failure(owner):
            await super().invoke_error_handler(handler, ctx, owner)

    @contextlib.contextmanager
    def reporting_test_failure(self, owner: Resource) -> Generator[None, None, None]:
        """Report a failure production lets escape, such as ``pytest.fail()``'s, with ``owner`` and stop it there.

        Production absorbs only an ``Exception``. Anything else would surface when its task is garbage-collected, or
        be blamed on the framework service that dispatched a ``parallel`` run, and the test could pass. Cancellation
        and the interpreter's own exits propagate.
        """
        try:
            yield
        except (Exception, asyncio.CancelledError, GeneratorExit, KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            self.hassette.report_failure(owner, exc)

    def spawn_error_handler(
        self, handler: Callable[..., Any], ctx: ErrorContext, owner_bucket: TaskBucket, *, name: str
    ) -> asyncio.Task[None] | None:
        """Spawn the error handler as production does, keeping its task until it finishes so a wait can find it."""
        task = super().spawn_error_handler(handler, ctx, owner_bucket, name=name)
        if task is not None:
            self._error_handler_tasks.add(task)
            task.add_done_callback(self._error_handler_tasks.discard)
        return task

    def pending_error_handlers(self) -> "list[asyncio.Task[None]]":
        """The spawned error handlers still running.

        They run in the app's ``Bus`` and ``Scheduler`` buckets, which can't be waited for whole: those also hold
        waiting debounces and holds.
        """
        return [task for task in self._error_handler_tasks if not task.done()]


class HarnessCommandExecutor(HarnessExecution):
    """Command-executor double shared by the bus and the scheduler, as production shares the real one.

    Handlers, jobs and error handlers run through production's own execution (timeouts, execution context, failure
    reports, error handlers spawned in their owner's bucket). Two things differ:

    - A failure production doesn't absorb, such as ``pytest.fail()``'s, is reported with its owner
      (``HarnessExecution.reporting_test_failure``), so the test fails.
    - Nothing is persisted. The methods that would write a row (``enqueue_record``, the register and removal methods)
      do nothing, the register methods return ids by production's rule (the same natural key keeps its id), and no
      stored ids are loaded at startup.

    "How the Harness Differs from Production" in ``docs/pages/testing/harness.md`` lists every difference app authors
    can see; keep it current when changing this class.

    Each public method ``CommandExecutor`` defines is a mock built from the real method's spec, so tests can replace
    ``side_effect``s and assert calls: an ``AsyncMock`` for a coroutine method, a ``MagicMock`` for a sync one (so
    sync members stay sync). The ones that touch no database call through to the real method.
    """

    required: ClassVar[bool] = True

    # Declared so a type checker sees each replaced method as the mock it is (see ``__init__``).
    execute: AsyncMock
    register_listener: MagicMock
    register_job: MagicMock
    upsert_app_manifest: AsyncMock
    mark_job_removed: MagicMock
    mark_job_status: AsyncMock
    clear_stale_job_timing: AsyncMock
    mark_listener_cancelled: MagicMock
    reconcile_registrations: AsyncMock
    execute_handler: AsyncMock
    execute_job: AsyncMock
    invoke_error_handler: AsyncMock
    spawn_error_handler: MagicMock
    enqueue_record: MagicMock
    bind_execution_context: MagicMock
    unbind_execution_context: MagicMock
    handle_failed_result: MagicMock
    log_timeout_rate_limited: MagicMock
    record_blocking_event: MagicMock
    get_drop_counters: MagicMock
    get_filtered_count: MagicMock
    get_error_handler_failures: MagicMock

    def __init__(self, hassette: Hassette, *, parent: Any = None) -> None:
        super().__init__(hassette, parent=parent)
        ids = itertools.count(1)

        async def next_id_async(*_args: Any, **_kwargs: Any) -> int:
            return next(ids)

        for name, member in vars(CommandExecutor).items():
            if name.startswith("_") or name in _LIFECYCLE_METHODS or not inspect.isfunction(member):
                continue
            # Looked up on self, so a mock calls HarnessExecution's override where there is one.
            bound = getattr(self, name)
            if name not in _REAL_METHODS | _STUBBED_METHODS:
                raise TypeError(
                    f"CommandExecutor.{name} is in neither _REAL_METHODS nor _STUBBED_METHODS; "
                    "add it to the one that says whether its real body writes to the database"
                )
            mock_cls = AsyncMock if inspect.iscoroutinefunction(member) else MagicMock
            side_effect = bound if name in _REAL_METHODS else None
            setattr(self, name, mock_cls(spec=bound, side_effect=side_effect))
        # Ids follow production's rule (same key, same id) from the double's own unloaded RegistrationIds.
        self.register_listener.side_effect = self.registration_ids.row_id_for_listener
        self.register_job.side_effect = self.registration_ids.row_id_for_job
        self.upsert_app_manifest.side_effect = next_id_async

    async def on_initialize(self) -> None:
        """Load no stored registration ids: the harness has no database."""

    async def serve(self) -> None:
        mark_ready(self, reason="Harness command executor double")
        await self.shutdown_event.wait()


def command_owner(cmd: InvokeHandler | ExecuteJob, *, fallback: TaskBucket) -> Resource:
    """The resource whose handler or job ``cmd`` runs, as production's failure report names it."""
    if isinstance(cmd, InvokeHandler):
        return bucket_owner(cmd.listener.invoker.task_bucket)
    return bucket_owner(job_owner_bucket(cmd, fallback=fallback))


def harness_root(double: Resource) -> HarnessHassette:
    """The root a double was built by, typed as the harness root it always is."""
    return cast("HarnessHassette", double.hassette)


class HarnessWebsocketService(ParkedServeMixin, WebsocketService):
    """Websocket double: reports a live connection from initialization on, and never connects.

    So the app bootstrap gate and ``StateProxy``'s initial sync proceed. ``get_states`` answers from the root's
    ``fake_states`` and the other reads (``OFFLINE_EMPTY_READ_TYPES``) with empty results. Every other message
    is a write and raises ``OfflineHomeAssistantError``.
    """

    required: ClassVar[bool] = True

    async def on_initialize(self) -> None:
        mark_websocket_service_connected(self, reason="Harness websocket double (offline)")

    async def send_and_wait(self, *, retry_on_timeout: bool = True, on_resolve: Any = None, **data: Any) -> Any:
        message_type = data.get("type")
        if message_type == "get_states":
            return harness_root(self).fake_states.all()
        if message_type in OFFLINE_EMPTY_READ_TYPES:
            return {}
        raise offline_write_error(f"Websocket message {message_type!r}")

    async def send_json(self, **data: Any) -> None:
        raise offline_write_error(f"Websocket message {data.get('type')!r}")

    async def send_fire_and_forget(self, on_resolve: Any, **data: Any) -> None:
        raise offline_write_error(f"Websocket message {data.get('type')!r}")


class OfflineApiResponse:
    """The response the offline ``ApiResource`` double returns for a REST read: status 200 and ``body``."""

    status = 200

    def __init__(self, body: Any) -> None:
        self._body = body

    async def json(self, **_kwargs: Any) -> Any:
        return self._body

    async def text(self, **_kwargs: Any) -> str:
        return ""

    def release(self) -> None:
        pass


class OfflineApiResource(ApiResource):
    """REST double: no session. State reads answer from the root's ``fake_states``, other reads with empty results.

    Any other method raises. ``GET states/<entity_id>`` raises ``EntityNotFoundError`` for an entity that isn't
    there, as Home Assistant's 404 does.
    """

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness API double (offline)")

    async def on_shutdown(self) -> None:
        pass

    async def rest_request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        suppress_error_message: bool = False,
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        if method.upper() != "GET":
            raise offline_write_error(f"REST {method.upper()} {url}")
        path = url.strip("/")
        states = harness_root(self).fake_states
        body: Any
        if path == "states":
            body = states.all()
        elif path.startswith("states/"):
            body = states.require(path.removeprefix("states/"))
        else:
            body = [] if path.startswith(OFFLINE_LIST_PATHS) else {}
        return cast("aiohttp.ClientResponse", OfflineApiResponse(body))


class HarnessStateProxy(StateProxy):
    """StateProxy that never installs the periodic poll job, and never answers a ``set_state`` merge from the cache.

    Harness tests drive synchronization explicitly, and a background poll would issue
    ``get_states`` calls against the mock API on its own schedule. Without a poll job, a failed
    synchronization falls back to StateProxy's backoff retry instead of waiting for the next poll.
    """

    async def _install_poll_job(self) -> None:
        self.poll_job = None

    def get_fresh_state(self, entity_id: str) -> "HassStateDict | None":
        """Always miss, so ``set_state`` reads the entity's current attributes from the fake Home Assistant.

        Production decides whether the cache has caught up with the app's last write by comparing ``last_updated``.
        Under a frozen clock every write has the same stamp, so the cache would always look caught up, and a second
        write could drop the attributes of the first.
        """
        return None


class HarnessIntegrationService(IntegrationService):
    """IntegrationService that keeps declarations and entity state in memory only.

    It never creates an ``EntityStore``, so the harness opens no ``hassette-state.db`` and never refuses one: each
    write job runs straight away with no storage step. The commit and ``set()`` rules (the replace-set commit, the
    restore check, the identical-``set()`` no-op, the owner check) are the base class's and hold unchanged. A write
    here never fails, so failed-write behavior needs the real service.

    ``supply_restored`` stands in for the stored rows production loads. A row has a declaration and a supplied value
    has only a key, so supplied values wait in ``_supplied`` until the app declares its entities. Its commit then moves
    them into ``_entities``, where the base class restores, counts and replaces them as it does stored rows.
    """

    def __init__(self, hassette: Hassette, *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        self._supplied: dict[InstanceKey, dict[str, EntityState]] = {}

    def supply_restored(self, instance: InstanceKey, states: Mapping[str, EntityState]) -> None:
        """Set the states ``instance``'s last run left, by entity key. Call before the instance starts."""
        self._supplied[instance] = dict(states)

    def committed(self, instance: InstanceKey, declaration: Declaration) -> CommittedEntity | None:
        """The committed entity or, until the instance commits, the supplied state for ``declaration``'s key.

        A supplied state isn't checked against ``declaration`` here: ``resolve_state`` does that for a handle's read
        and for the commit, as it does for a stored row.
        """
        state = self._supplied.get(instance, {}).get(declaration.key)
        if state is not None:
            return CommittedEntity(declaration, state)
        return super().committed(instance, declaration)

    def entities(self, app_key: str, instance_name: str) -> list[CommittedEntity]:
        """The committed entities or, until the instance commits, the supplied states under placeholder declarations.

        ``Integration`` skips the commit when an app declares nothing and this is empty, so the supplied states must
        show here for such an app's commit to remove them. Before the commit, only that emptiness check reads this.
        """
        supplied = self._supplied.get((app_key, instance_name))
        if supplied:
            return [CommittedEntity(placeholder_declaration(key), supplied[key]) for key in sorted(supplied)]
        return super().entities(app_key, instance_name)

    async def commit_job(
        self, owner: "Integration", declarations: list[Declaration], pending: Mapping[str, EntityState]
    ) -> CommitCounts:
        supplied = self._supplied.pop(owner.instance_key, {})
        if supplied:
            declared = {declaration.key: declaration for declaration in declarations}
            restored = [
                CommittedEntity(declared.get(key, placeholder_declaration(key)), state)
                for key, state in supplied.items()
            ]
            self._entities[owner.instance_key] = {
                (entity.declaration.key, entity.declaration.platform): entity for entity in restored
            }
        return await super().commit_job(owner, declarations, pending)

    async def run_write(self, coro: Coroutine[Any, Any, T]) -> T:
        return await coro

    async def open_store(self) -> list[StoredRow]:
        return []

    async def persist_instance_set(
        self, instance: InstanceKey, entities: list[tuple[Declaration, EntityState]]
    ) -> None:
        pass

    async def persist_state(self, instance: InstanceKey, declaration: Declaration, state: EntityState) -> None:
        pass


def placeholder_declaration(key: str) -> Declaration:
    """A placeholder declaration for a supplied value.

    It covers any supplied value before the commit, and in the commit one whose key the app didn't declare. Its
    platform is arbitrary. Before the commit only an emptiness check sees it, and the commit removes any entity still
    under it.
    """
    return Declaration(key=key, platform=IntegrationPlatform.SENSOR, name=key)


class HarnessTelemetryQueryService(TelemetryQueryService):
    """Telemetry-query double: ready without touching the database, which the harness doesn't open."""

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness telemetry query double (no database)")


class HarnessWebApiService(ParkedServeMixin, WebApiService):
    """Web API double: ready without resolving auth, and binds no port."""

    required: ClassVar[bool] = True

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness web API double (no port)")

    async def before_shutdown(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass


class HarnessFileWatcherService(ParkedServeMixin, FileWatcherService):
    """File-watcher double: ready and parked, watching nothing. ``with_file_watcher()`` runs the real one."""

    required: ClassVar[bool] = False

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness file watcher double (not watching)")


class HarnessWebUiWatcherService(ParkedServeMixin, WebUiWatcherService):
    """Web UI watcher double: ready and parked, watching nothing."""

    required: ClassVar[bool] = False

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness web UI watcher double (not watching)")
