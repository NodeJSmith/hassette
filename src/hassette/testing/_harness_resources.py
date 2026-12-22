"""The test harness's root and the doubles it builds in place of services that touch the outside world.

``HarnessHassette`` is a real ``Hassette``: it builds the whole production tree and starts it in production's
startup waves. It overrides only the root's factory methods (``Hassette._build_*``), each returning a
``Resource``-subclass double that does no outside I/O: no network, no file, no port. Every other service is the
production one.
"""

import asyncio
import inspect
import itertools
import traceback
from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any, ClassVar, TypeVar, cast
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from hassette.bus.error_context import BusErrorContext
from hassette.clock import Clock
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.config import HassetteConfig
from hassette.core.api_resource import ApiResource
from hassette.core.command_executor import CommandExecutor, job_owner_bucket
from hassette.core.core import Hassette
from hassette.core.database_service import DatabaseService
from hassette.core.failure_report import FailureSinkT
from hassette.core.file_watcher import FileWatcherService
from hassette.core.integration_service import IntegrationService
from hassette.core.integration_store import InstanceKey, StoredRow
from hassette.core.session_manager import SessionManager
from hassette.core.state_proxy import StateProxy
from hassette.core.telemetry.lifecycle_rows import LifecycleChange
from hassette.core.telemetry.query_service import TelemetryQueryService
from hassette.core.web_api_service import WebApiService
from hassette.core.web_ui_watcher import WebUiWatcherService
from hassette.core.websocket_service import WebsocketService
from hassette.exceptions import EntityNotFoundError, HassetteError
from hassette.integration.declarations import Declaration, EntityState
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.task_bucket.task_bucket import bucket_owner
from hassette.testing._harness_support import harness_dispatch
from hassette.testing._ws_mocks import mark_websocket_service_connected
from hassette.testing.config import TEST_TOKEN

T = TypeVar("T")

OFFLINE_READ_TYPES: dict[str, Callable[[], Any]] = {"get_states": list, "get_config": dict, "get_services": dict}
"""What the offline websocket double answers each read message type with: a fresh empty result per call."""

OFFLINE_LIST_PATHS = ("states", "history/period", "logbook")
"""REST paths (or prefixes) the offline ``ApiResource`` double answers with an empty list; other reads get ``{}``."""


_LIFECYCLE_METHODS = frozenset(
    {"serve", "on_initialize", "on_shutdown", "before_shutdown", "after_shutdown", "cleanup"}
)
"""``CommandExecutor`` methods ``HarnessCommandExecutor`` keeps real: its lifecycle hooks, not its commands."""

_UNWRAPPED_SYNC_METHODS = frozenset(
    {
        "enqueue_record",
        "register_listener",
        "register_job",
        "mark_listener_cancelled",
        "mark_job_removed",
        "write_queue_open_or_report",
        "queue_row_write",
    }
)
"""Synchronous ``CommandExecutor`` methods whose real body would write to the database, so the double mocks them
without calling through."""

_WRAPPED_SYNC_METHODS = frozenset(
    {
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
"""Synchronous ``CommandExecutor`` methods safe to run for real in the double: they write no database row.

Every synchronous public method is in exactly one of this set and ``_UNWRAPPED_SYNC_METHODS``; the double raises on
one in neither, so a new public database writer can't run for real unnoticed. A private helper is covered only by
the public method that calls it, so one that writes must be reached only from ``_UNWRAPPED_SYNC_METHODS``."""


class OfflineHomeAssistantError(HassetteError):
    """Raised when code under ``HassetteHarness`` writes to Home Assistant through the root ``Api``.

    The harness is offline: its HA transport answers reads with empty results and refuses every write, so a
    framework service that writes to Home Assistant fails the test instead of the write being swallowed. App code
    under ``AppTestHarness`` writes through its ``RecordingApi`` and never reaches this.
    """


def offline_write_error(what: str) -> OfflineHomeAssistantError:
    """The error a write on the offline HA transport raises, naming the write and the builder for a real one."""
    return OfflineHomeAssistantError(
        f"{what} needs Home Assistant, but HassetteHarness is offline. Use with_api_mock() to send REST calls "
        "to a local test server, or AppTestHarness, whose RecordingApi records an app's calls."
    )


class HarnessHassette(Hassette):
    """The root the test harness builds: production's tree, with doubles for the services that touch the outside.

    The constructor stores which doubles to swap for a real service before it calls ``Hassette.__init__``, which is
    what calls the factory methods. ``report_service_failure`` reports a failure without routing it, so a required
    service failing in a harness never latches a fatal reason or requests shutdown.
    """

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
        super().__init__(config, clock=clock)
        self.failure_sink = failure_sink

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


class HarnessCommandExecutor(CommandExecutor):
    """Command-executor double shared by the bus and the scheduler, as production shares the real one.

    Each public method ``CommandExecutor`` defines is a mock built from the real method's spec, so tests can replace
    ``side_effect``s and assert calls: an ``AsyncMock`` for a coroutine method, a ``MagicMock`` that wraps the real
    one for a sync method (so sync members stay sync). ``execute`` runs each command's handler or job through
    ``harness_dispatch``, the register methods return ids by production's rule (the same natural key keeps its id),
    and the methods that would write a row (``enqueue_record``, the register and removal methods) persist nothing.
    It loads no stored ids at startup.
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
            if (
                name.startswith("_")
                or name in _LIFECYCLE_METHODS
                or name == "execute"
                or not inspect.isfunction(member)
            ):
                continue
            bound = member.__get__(self)
            if inspect.iscoroutinefunction(member):
                setattr(self, name, AsyncMock(spec=bound))
            elif name in _UNWRAPPED_SYNC_METHODS:
                # Not wrapped: the real method would queue a write for the database, which the double has none of.
                setattr(self, name, MagicMock(spec=bound))
            elif name in _WRAPPED_SYNC_METHODS:
                setattr(self, name, MagicMock(spec=bound, wraps=bound))
            else:
                raise TypeError(
                    f"CommandExecutor.{name} is in neither _UNWRAPPED_SYNC_METHODS nor _WRAPPED_SYNC_METHODS; "
                    "add it to the one that says whether its real body writes to the database"
                )
        self.execute = AsyncMock(spec=CommandExecutor.execute.__get__(self), side_effect=self.dispatch)
        # Ids follow production's rule (same key, same id) from the double's own unloaded RegistrationIds.
        self.register_listener.side_effect = self.registration_ids.row_id_for_listener
        self.register_job.side_effect = self.registration_ids.row_id_for_job
        self.upsert_app_manifest.side_effect = next_id_async

    async def on_initialize(self) -> None:
        """Load no stored registration ids: the harness has no database."""

    async def serve(self) -> None:
        mark_ready(self, reason="Harness command executor double")
        await self.shutdown_event.wait()

    async def dispatch(self, cmd: InvokeHandler | ExecuteJob) -> None:
        """Run the command's handler or job and its error handler, reporting a failure to its owner."""
        if isinstance(cmd, InvokeHandler):
            invoker = cmd.listener.invoker
            await harness_dispatch(
                invoke_fn=lambda: invoker.invoke(cmd.event),
                error_handler=invoker.error_handler or cmd.app_level_error_handler,
                make_error_context=lambda exc: BusErrorContext(
                    exception=exc,
                    traceback="".join(traceback.format_exception(exc)),
                    topic=cmd.topic,
                    listener_name=repr(cmd.listener),
                    event=cmd.event,
                ),
                report=partial(self.hassette.report_failure, bucket_owner(invoker.task_bucket)),
            )
            return
        await harness_dispatch(
            invoke_fn=cmd.callable,
            error_handler=cmd.job.error_handler or cmd.app_level_error_handler,
            make_error_context=lambda exc: SchedulerErrorContext(
                exception=exc,
                traceback="".join(traceback.format_exception(exc)),
                job_name=cmd.job.name,
                job_group=cmd.job.group,
                args=cmd.job.args,
                kwargs=dict(cmd.job.kwargs),
            ),
            report=partial(
                self.hassette.report_failure,
                bucket_owner(job_owner_bucket(cmd, fallback=self.hassette.task_bucket)),
            ),
        )


class HarnessWebsocketService(ParkedServeMixin, WebsocketService):
    """Websocket double: reports a live connection from initialization on, and never connects.

    So the app bootstrap gate and ``StateProxy``'s initial sync proceed. Reads answer with empty results
    (``OFFLINE_READ_TYPES``); every other message is a write and raises ``OfflineHomeAssistantError``.
    """

    required: ClassVar[bool] = True

    async def on_initialize(self) -> None:
        mark_websocket_service_connected(self, reason="Harness websocket double (offline)")

    async def send_and_wait(self, *, retry_on_timeout: bool = True, on_resolve: Any = None, **data: Any) -> Any:
        message_type = data.get("type")
        if message_type in OFFLINE_READ_TYPES:
            return OFFLINE_READ_TYPES[message_type]()
        raise offline_write_error(f"Websocket message {message_type!r}")

    async def send_json(self, **data: Any) -> None:
        raise offline_write_error(f"Websocket message {data.get('type')!r}")

    async def send_fire_and_forget(self, on_resolve: Any, **data: Any) -> None:
        raise offline_write_error(f"Websocket message {data.get('type')!r}")


class OfflineApiResponse:
    """The response the offline ``ApiResource`` double returns for a REST read: status 200 and an empty body."""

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
    """REST double: no session, reads answer with empty results, and any other method raises.

    ``GET states/<entity_id>`` raises ``EntityNotFoundError``, as Home Assistant's 404 for an unknown entity does.
    """

    async def on_initialize(self) -> None:
        mark_ready(self, reason="Harness API double (offline)")

    async def on_shutdown(self) -> None:
        pass

    # dup-ignore-start: overrides and stubs must repeat Api.rest_request's signature
    async def rest_request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        suppress_error_message: bool = False,
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        # dup-ignore-end
        if method.upper() != "GET":
            raise offline_write_error(f"REST {method.upper()} {url}")
        path = url.strip("/")
        if path.startswith("states/"):
            raise EntityNotFoundError(f"{path}: no entity (HassetteHarness is offline)")
        body: Any = [] if path.startswith(OFFLINE_LIST_PATHS) else {}
        return cast("aiohttp.ClientResponse", OfflineApiResponse(body))

    async def get_history_raw(self, *_args: Any, **_kwargs: Any) -> Any:
        return []


class HarnessStateProxy(StateProxy):
    """StateProxy that never installs the periodic poll job.

    Harness tests drive synchronization explicitly, and a background poll would issue
    ``get_states`` calls against the mock API on its own schedule. Without a poll job, a failed
    synchronization falls back to StateProxy's backoff retry instead of waiting for the next poll.
    """

    async def _install_poll_job(self) -> None:
        self.poll_job = None


class HarnessIntegrationService(IntegrationService):
    """IntegrationService that keeps declarations and entity state in memory only.

    It never creates an ``EntityStore``, so the harness opens no ``hassette-state.db`` and never refuses one: each
    write job runs straight away with no storage step. The commit and ``set()`` rules (the replace-set commit, the
    restore check, the identical-``set()`` no-op, the owner check) are the base class's and hold unchanged. A write
    here never fails, so failed-write behavior needs the real service.
    """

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
