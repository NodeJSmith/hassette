import asyncio
import contextlib
import copy
import itertools
import logging
import threading
import traceback
import typing
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from hassette_wire import ResourceStatus
from whenever import Instant, ZonedDateTime
from yarl import URL

from hassette import HassetteConfig, context
from hassette.api import Api
from hassette.bus import Bus
from hassette.bus.error_context import BusErrorContext
from hassette.clock import Clock
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.const import HASSETTE_LOGGER_NAME
from hassette.conversion import STATE_REGISTRY, TYPE_REGISTRY
from hassette.core.api_resource import ApiResource
from hassette.core.app_bootstrap_coordinator import AppBootstrapCoordinator
from hassette.core.app_handler import AppHandler
from hassette.core.bus_service import BusService
from hassette.core.command_executor import CommandExecutor, job_owner_bucket
from hassette.core.event_stream_service import ChannelState
from hassette.core.failure_report import describe_exception
from hassette.core.file_watcher import FileWatcherService
from hassette.core.scheduler_service import SchedulerService
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.core.websocket_service import WebsocketService
from hassette.resources.operations import start_children_and_wait
from hassette.scheduler import Scheduler
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.state_manager import StateManager
from hassette.task_bucket import TaskBucket, make_exception_handler, make_task_factory
from hassette.task_bucket.task_bucket import bucket_owner
from hassette.testing._harness_graph import DEPENDENCIES, STARTUP_ORDER
from hassette.testing._harness_resources import (
    HarnessEventStreamService,
    HarnessHassette,
    HarnessIntegrationService,
    HarnessStateProxy,
)
from hassette.testing._harness_support import (
    Timeouts,
    add_note,
    collect_shutdown_errors,
    harness_dispatch,
)
from hassette.testing._reset import (
    reset_app_handler,
    reset_integration,
    reset_state_proxy,
)
from hassette.testing._server import SimpleTestServer
from hassette.testing._time_control import ManualClock, advance_seconds
from hassette.testing._ws_mocks import configure_ready_websocket_mock
from hassette.testing.config import TEST_TOKEN

if typing.TYPE_CHECKING:
    from hassette.config.classes import AppManifest
    from hassette.core.core import Hassette
    from hassette.core.integration_service import IntegrationService
    from hassette.core.state_proxy import StateProxy
    from hassette.events import AnyEvent, HassStateDict


class HassetteHarness:
    """Test harness for Hassette with fluent configuration API.

    Use builder methods (`with_bus()`, `with_scheduler()`, etc.) to declare
    which components the test needs.  Dependencies are resolved automatically
    at startup — e.g. `with_state_proxy()` will pull in `scheduler` (and through it
    `bus`) without the caller having to add them explicitly.
    """

    def __init__(
        self,
        config: HassetteConfig,
        *,
        clock: Clock | None = None,
        unused_tcp_port: int = 0,
        skip_global_set: bool = False,
    ) -> None:
        """Build the harness.

        Args:
            config: The Hassette config for the instance under test.
            clock: The instance clock. Defaults to a ``ManualClock`` frozen at the current wall time, in
                ``config.timezone``. Pass a ``ManualClock(start)`` to choose the start time, or a ``Clock`` to
                run on wall time (``advance_time`` and ``set_time`` then raise ``TypeError``).
            unused_tcp_port: Port for the mock HA API server.
            skip_global_set: Don't set ``HASSETTE_INSTANCE`` here; the caller sets it before starting.
        """
        self.config = config
        self.unused_tcp_port = unused_tcp_port
        self._components: set[str] = set()
        self.clock = ManualClock(tz=config.timezone) if clock is None else clock

        # HarnessHassette.__init__ calls enable_basic_logging() which sets propagate=False and clears handlers.
        # We restore propagate=True afterwards so pytest's caplog fixture can capture hassette log records.
        self.hassette = HarnessHassette(config=self.config, clock=self.clock)
        logging.getLogger(HASSETTE_LOGGER_NAME).propagate = True
        self._exit_stack = contextlib.AsyncExitStack()  # canonical cleanup registry for background-task starters
        self.api_mock: SimpleTestServer | None = None
        self.api_base_url = URL.build(scheme="http", host="127.0.0.1", port=self.unused_tcp_port, path="/api/")

        self._previous_task_factory: typing.Any = None
        self._previous_exception_handler: typing.Any = None
        # What this harness installed, so stop() restores the previous hooks only if these are still in place.
        self._installed_task_factory: typing.Any = None
        self._installed_exception_handler: typing.Any = None
        self._hassette_ctx_token: typing.Any = None  # Token[Hassette] | None
        self._original_app_manifests: dict[str, AppManifest] | None = None
        self._require_state_capability = True

        if not skip_global_set:
            self._hassette_ctx_token = context.set_global_hassette(self.hassette)
        self.config.set_validated_app_manifests()

    @property
    def state_proxy(self) -> "StateProxy":
        """The StateProxy instance managed by this harness."""
        sp = self.hassette._state_proxy
        if sp is None:
            raise RuntimeError("StateProxy is not available — ensure with_state_proxy() was called")
        return sp

    @property
    def bus_service(self) -> "BusService":
        """The BusService instance managed by this harness."""
        bs = self.hassette._bus_service
        if bs is None:
            raise RuntimeError("BusService is not available — ensure with_bus() was called")
        return bs

    @property
    def scheduler_service(self) -> "SchedulerService":
        """The SchedulerService instance managed by this harness."""
        ss = self.hassette._scheduler_service
        if ss is None:
            raise RuntimeError("SchedulerService is not available — ensure with_scheduler() was called")
        return ss

    @property
    def mock_executor(self) -> AsyncMock:
        """The mock CommandExecutor that with_scheduler() injects into the SchedulerService."""
        ss = self.hassette._scheduler_service
        if ss is None:
            raise RuntimeError("CommandExecutor mock is not available; ensure with_scheduler() was called")
        return cast("AsyncMock", ss._executor)

    @property
    def integration_service(self) -> "IntegrationService":
        """The in-memory IntegrationService managed by this harness."""
        service = self.hassette._integration_service
        if service is None:
            raise RuntimeError("IntegrationService is not available — ensure with_integration() was called")
        return service

    @property
    def bus(self) -> "Bus":
        """The Bus instance managed by this harness."""
        b = self.hassette._bus
        if b is None:
            raise RuntimeError("Bus is not available — ensure with_bus() was called")
        return b

    @property
    def scheduler(self) -> "Scheduler":
        """The Scheduler instance managed by this harness."""
        s = self.hassette._scheduler
        if s is None:
            raise RuntimeError("Scheduler is not available — ensure with_scheduler() was called")
        return s

    @property
    def app_handler(self) -> "AppHandler":
        """The AppHandler instance managed by this harness."""
        ah = self.hassette._app_handler
        if ah is None:
            raise RuntimeError("AppHandler is not available — ensure with_app_handler() was called")
        return ah

    @property
    def file_watcher(self) -> "FileWatcherService":
        """The FileWatcherService instance managed by this harness."""
        fw = self.hassette._file_watcher
        if fw is None:
            raise RuntimeError("FileWatcherService is not available — ensure with_file_watcher() was called")
        return fw

    @property
    def task_bucket(self) -> "TaskBucket":
        """The TaskBucket instance managed by this harness."""
        return self.hassette.task_bucket

    @property
    def shutdown_event(self) -> asyncio.Event:
        """The shutdown asyncio.Event from the underlying Hassette instance."""
        return self.hassette.shutdown_event

    @property
    def api(self) -> "Api":
        """The Api instance managed by this harness."""
        a = self.hassette._api
        if a is None:
            raise RuntimeError("Api is not available — harness has not been started")
        return a

    @property
    def states(self) -> "StateManager":
        """The StateManager instance managed by this harness."""
        s = self.hassette._states
        if s is None:
            raise RuntimeError("StateManager is not available — harness has not been started")
        return s

    async def send_event(self, event: "AnyEvent") -> None:
        """Delegate send_event to the underlying Hassette instance."""
        await self.hassette.send_event(event)

    async def reset(self) -> None:
        """Reset all active components to a clean state for the next test.

        Each component is reset independently — Bus and Scheduler are siblings of
        StateProxy under the harness, not children of it. Resetting StateProxy does
        not clear bus listeners or scheduler jobs; each must be reset explicitly.

        Components are only reset when active (``has_component()`` guard or non-None
        check). The cost is negligible per test — one ``remove_all_listeners()`` and
        one ``remove_all_jobs()`` call at most.

        The integration service resets before the app handler: re-bootstrapped apps commit their
        declared entities and become owners, so they must land on an already-clean service.
        """
        if self.has_component("integration"):
            reset_integration(self.integration_service)
        # app_handler resets next: re-bootstrap registers fresh listeners/jobs,
        # then bus/scheduler resets clear any stale test-added ones.
        if self.has_component("app_handler") and self._original_app_manifests is not None:
            await reset_app_handler(self.app_handler, self._original_app_manifests)
        if self.has_component("state_proxy"):
            await reset_state_proxy(
                self.state_proxy,
                require_initial_state_capability=self._require_state_capability,
            )
        if self.has_component("bus"):
            self.bus.remove_all_listeners()
        if self.has_component("scheduler"):
            await self.scheduler.remove_all_jobs()
        if self.api_mock is not None:
            self.api_mock.reset()

    def _require_manual_clock(self) -> ManualClock:
        """Return the harness clock as a ``ManualClock``.

        Raises:
            TypeError: If the harness runs on a system clock, which a test can't move.
        """
        if not isinstance(self.clock, ManualClock):
            raise TypeError(
                f"advance_time() and set_time() need a ManualClock; this harness runs on {type(self.clock).__name__}."
            )
        return self.clock

    async def advance_time(self, *, seconds: float = 0, minutes: float = 0, hours: float = 0) -> int:
        """Advance the clock, stepping to each scheduled due time on the way and waiting for what fires.

        Each step moves the clock to the earliest of the next job fire time, the next clock sleeper's deadline
        and the target, then waits until the scheduler has settled (see ``wait_for_scheduler_settled``).
        A zero advance fires whatever is already due.

        Returns:
            The number of job dispatches the scheduler started, including any the job's execution mode then
            skipped. Manual triggers aren't counted.

        Raises:
            TypeError: If the harness runs on a system clock.
            ValueError: If any delta is non-finite or the combined delta is negative.
        """
        clock = self._require_manual_clock()
        target = clock.now().add(seconds=advance_seconds(seconds, minutes, hours))
        fired_before = self._dispatches_started()
        # Settle first so work already due at the current time runs before the next wake time is read.
        await self.wait_for_scheduler_settled()
        while (step := self._next_wake_time()) is not None and step < target:
            clock.set(step)
            await self.wait_for_scheduler_settled()
        clock.set(target)
        await self.wait_for_scheduler_settled()
        return self._dispatches_started() - fired_before

    async def set_time(self, instant: Instant | ZonedDateTime) -> int:
        """Jump the clock to ``instant`` and wait for the jobs due there, each firing once.

        Returns:
            The number of job dispatches the scheduler started, counted as in ``advance_time``.

        Raises:
            TypeError: If the harness runs on a system clock.
            ValueError: If ``instant`` is before the clock's current time.
        """
        clock = self._require_manual_clock()
        fired_before = self._dispatches_started()
        clock.set(instant)
        await self.wait_for_scheduler_settled()
        return self._dispatches_started() - fired_before

    async def wait_for_scheduler_settled(self) -> None:
        """Wait until the scheduler has no runnable work at the clock's current time.

        Settled means both at once: no job on the heap is due at or before now, and the scheduler's bucket has
        no pending work besides ``serve()`` and its sleep. Re-checked after each yield, so chained work (a job
        that schedules ``run_in(0)``, a repeating job re-enqueuing itself) is waited for too. Relies on the
        invariant stated in ``SchedulerService.serve``. A no-op when the harness has no scheduler.

        There is no timeout: if ``serve()`` has died with a job still due, this never returns, and the test's own
        timeout is what ends it.
        """
        service = self.hassette._scheduler_service
        if service is None:
            return
        while True:
            # Yield first so a kick()'s cancellation reaches serve() and it re-reads the heap before the check.
            await asyncio.sleep(0)
            if pending := service.pending_work():
                await asyncio.wait(pending)
                continue
            if not service.has_due_job(self.clock.now()):
                return

    def _next_wake_time(self) -> ZonedDateTime | None:
        """The earliest of the scheduler's next fire time and the clock's next sleeper deadline, if any.

        The heap is read as well as the clock's sleepers because the scheduler's own sleep may not be registered
        yet when a settle returns. Any sleeper on the clock is stepped to the same way.
        """
        candidates = [self._require_manual_clock().next_deadline()]
        if self.hassette._scheduler_service is not None:
            candidates.append(self.hassette._scheduler_service.next_fire_time())
        return min((c for c in candidates if c is not None), default=None)

    def _dispatches_started(self) -> int:
        """How many scheduled-job dispatches the scheduler has started; 0 without a scheduler."""
        service = self.hassette._scheduler_service
        return 0 if service is None else service.dispatches_started

    async def seed_state(self, entity_id: str, state_dict: "HassStateDict") -> None:
        """Seed an entity's state directly into the StateProxy cache.

        Acquires the write lock under asyncio.timeout with a timeout and inserts a deep copy of
        state_dict under entity_id, so later edits to the caller's dict don't reach the cache and
        re-seeding an edited dict reads as a new state. Does not call mark_ready() — lifecycle
        management is the harness's responsibility.

        Args:
            entity_id: The entity ID to seed (e.g., "light.kitchen").
            state_dict: The raw state dictionary to insert.

        Raises:
            RuntimeError: If StateProxy is not available (with_state_proxy() not called).
            TimeoutError: If the lock cannot be acquired within the timeout.
        """
        proxy = self.state_proxy
        lock = proxy.lock
        try:
            async with asyncio.timeout(Timeouts.STATE_SEED_LOCK):
                await lock.acquire()
        except TimeoutError as exc:
            msg = (
                f"seed_state: could not acquire StateProxy lock "
                f"within {Timeouts.STATE_SEED_LOCK}s for entity {entity_id!r}"
            )
            raise TimeoutError(msg) from exc
        try:
            proxy.states[entity_id] = copy.deepcopy(state_dict)
        finally:
            lock.release()

    def with_sync_executor(self) -> "HassetteHarness":
        self._components.add("sync_executor")
        return self

    def with_bus(self) -> "HassetteHarness":
        self._components.add("bus")
        return self

    def with_scheduler(self) -> "HassetteHarness":
        self._components.add("scheduler")
        return self

    def with_api_mock(self) -> "HassetteHarness":
        self._components.add("api_mock")
        return self

    def with_state_proxy(self, *, require_initial_state_capability: bool = True) -> "HassetteHarness":
        self._components.add("state_proxy")
        self._require_state_capability = require_initial_state_capability
        return self

    def with_state_registry(self) -> "HassetteHarness":
        self._components.add("state_registry")
        return self

    def with_file_watcher(self) -> "HassetteHarness":
        self._components.add("file_watcher")
        return self

    def with_integration(self) -> "HassetteHarness":
        self._components.add("integration")
        return self

    def with_app_handler(self) -> "HassetteHarness":
        self._components.add("app_handler")
        return self

    def has_component(self, component: str) -> bool:
        """Check whether a component is active (includes transitive deps after start())."""
        return component in self._components

    def _resolve_dependencies(self) -> None:
        """Add implicit dependencies."""
        changed = True
        while changed:
            changed = False
            for component in list(self._components):
                deps = DEPENDENCIES.get(component, set())
                new_deps = deps - self._components
                if new_deps:
                    self._components |= new_deps
                    changed = True

    async def __aenter__(self) -> "HassetteHarness":
        # Python skips __aexit__ when __aenter__ raises, so undo a partial start here —
        # otherwise HASSETTE_INSTANCE, the timezone and the task factory leak to later tests.
        # The startup failure stays the one raised: a teardown failure becomes a note on it.
        try:
            await self.start()
        except BaseException as exc:
            try:
                await self.stop()
            except Exception as teardown_exc:
                failures = teardown_exc.exceptions if isinstance(teardown_exc, ExceptionGroup) else (teardown_exc,)
                for failure in failures:
                    add_note(exc, f"HassetteHarness teardown also failed: {describe_exception(failure)}")
            raise

        assert self.hassette._loop is not None, "Event loop is not running"
        assert self.hassette._loop.is_running(), "Event loop is not running"
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.stop()

    async def start(self) -> "HassetteHarness":
        self._resolve_dependencies()
        self._setup_loop_emulation()
        await self._start_components()
        self._install_default_mocks()

        self.hassette.ready_event.set()
        await start_children_and_wait(self.hassette, timeout=Timeouts.WAIT_FOR_READY)
        await self._maybe_wait_for_state_capability()

        self._capture_original_app_manifests()

        return self

    async def _maybe_wait_for_state_capability(self) -> None:
        if not self.has_component("state_proxy"):
            return
        websocket_service = self.hassette.websocket_service
        generation = websocket_service.get_connected_generation()
        if generation is None:
            return
        if not self._require_state_capability:
            return
        ready = await self.state_proxy.wait_initial_state_capability(timeout=Timeouts.WAIT_FOR_READY)
        if not ready:
            raise TimeoutError("Timed out waiting for StateProxy initial state capability")

    def _setup_loop_emulation(self) -> None:
        """Emulate run_forever() on the real Hassette.

        Populates the backing slots that the public loop / loop_thread_id accessors read. These
        are read-only properties with no setter, so the harness writes the private slots
        directly — the same way run_forever does — rather than reaching through a public accessor.
        """
        loop = asyncio.get_running_loop()
        loop_thread_id = threading.get_ident()
        self.hassette._loop = loop
        self._previous_task_factory = loop.get_task_factory()
        self.hassette._loop_thread_id = loop_thread_id
        bucket = TaskBucket(
            cast("Hassette", self.hassette),
            parent=self.hassette,  # pyright: ignore[reportArgumentType]
            sync_executor=self.hassette.sync_executor,
        )
        self.hassette.task_bucket = bucket
        self._installed_task_factory = make_task_factory(self.hassette.task_bucket)
        loop.set_task_factory(self._installed_task_factory)  # pyright: ignore[reportArgumentType]
        self._previous_exception_handler = loop.get_exception_handler()
        self._installed_exception_handler = make_exception_handler(bucket, self._previous_exception_handler)
        loop.set_exception_handler(self._installed_exception_handler)

    async def _start_components(self) -> None:
        """Start components in dependency order via their registered starter coroutines."""
        for component in STARTUP_ORDER:
            if not self.has_component(component):
                continue
            starter = self._starters.get(component)
            if starter:
                await starter(self)

    def _install_default_mocks(self) -> None:
        """Set up API, websocket, and state mocks not already provided by a real component."""
        if not self.hassette._api_service:
            self.hassette._api_service = AsyncMock()
            self.hassette._api_service.ready_event = asyncio.Event()
            self.hassette._api_service.ready_event.set()

        if not self.hassette._websocket_service:
            self.hassette._websocket_service = Mock()
            configure_ready_websocket_mock(self.hassette._websocket_service)

        if not self.hassette._api:
            self.hassette._api = AsyncMock()
            self.hassette._api.sync = Mock()
            self.hassette._api.get_states_raw = AsyncMock(return_value=[])

        self.hassette._states = self.hassette.add_child(StateManager)

        if not self.has_component("bus"):
            self.hassette.send_event = AsyncMock()

    def _capture_original_app_manifests(self) -> None:
        """Snapshot app manifests after startup so reset() can restore them between tests."""
        if self.has_component("app_handler"):
            self._original_app_manifests = {
                k: v.model_copy(deep=True) for k, v in self.app_handler.registry.manifests.items()
            }

    async def stop(self) -> None:
        self.hassette.shutdown_event.set()
        shutdown_errors: list[Exception] = []

        try:
            await self._shut_down_children_and_streams(shutdown_errors)
            await collect_unretrieved_task_failures()
        finally:
            self._restore_context_and_loop()

        if shutdown_errors:
            raise ExceptionGroup("errors during harness teardown", shutdown_errors)

    async def _shut_down_children_and_streams(self, shutdown_errors: list[Exception]) -> None:
        """Stop children, event streams, and exit stack, collecting errors as it goes."""
        # A bus that never entered its drain loop (startup failed first) will never dispatch what was sent, so
        # stop counting those events before teardown, as Hassette._fail_startup() does: otherwise the children's
        # STOPPED events keep the bus busy and its shutdown waits out the dispatch-idle timeout. A no-op for a
        # draining bus.
        if self.hassette._bus_service is not None:
            with collect_shutdown_errors(shutdown_errors):
                await self.hassette._bus_service.close_streams_unless_draining()

        # Shut down in reverse order so dependents stop before their dependencies.
        for resource in reversed(self.hassette.children):
            with collect_shutdown_errors(shutdown_errors):
                await resource.shutdown()

        # Close event streams after all children have stopped — children send
        # STOPPED status events during shutdown, so streams must stay open until then.
        # Use _close_streams_now() to bypass the no-op override on HarnessEventStreamService,
        # which prevents test-initiated hassette.shutdown() calls from closing streams prematurely.
        with collect_shutdown_errors(shutdown_errors):
            ess = self.hassette._event_stream_service
            if isinstance(ess, HarnessEventStreamService) and ess.channel_state is ChannelState.OPEN:
                await ess._close_streams_now()

        with collect_shutdown_errors(shutdown_errors):
            await self._exit_stack.aclose()

        # Assert clean AFTER all other cleanup so assertion errors are not masked.
        with collect_shutdown_errors(shutdown_errors, exc_types=AssertionError):
            if self.api_mock is not None:
                self.api_mock.assert_clean()

    def _restore_context_and_loop(self) -> None:
        """Reset the global singleton and loop state — runs unconditionally, even after a teardown error.

        Reset the global singleton ahead of the loop teardown below so a failure restoring the
        loop can't skip it. ``stop()`` calls this from a ``finally`` so it runs even when
        ``_shut_down_children_and_streams`` raises past its collected-error net; skipping the reset
        would leak HASSETTE_INSTANCE and poison every subsequent test on the worker with
        "already set" errors.

        The reset itself can raise ValueError when stop() is driven from a different
        contextvars.Context than the one active when the Token was created — e.g. a synchronous
        request.addfinalizer() callback resuming a module-scoped harness fixture (see
        tests/integration/conftest.py::hassette_instance for the general mechanism this mirrors).
        ContextVar.reset() across Context boundaries is invalid by design; the mutation it would
        undo was scoped to that now-finished setup Task's own context copy anyway, so there is
        nothing left to leak. Suppress and continue so the task-factory restore below still runs
        even when this happens.
        """
        if self._hassette_ctx_token is not None:
            with contextlib.suppress(ValueError):
                context.HASSETTE_INSTANCE.reset(self._hassette_ctx_token)

        loop = self.hassette._loop
        if loop is not None:
            # Restore only what is still ours: a harness started after this one, on the same loop and still
            # running, installed its own over ours, and putting back what we replaced would remove it.
            if loop.get_task_factory() is self._installed_task_factory:
                loop.set_task_factory(self._previous_task_factory)
            if loop.get_exception_handler() is self._installed_exception_handler:
                loop.set_exception_handler(self._previous_exception_handler)
        self.hassette._loop = None
        self.hassette._loop_thread_id = None

    async def _start_sync_executor(self) -> None:
        self.hassette._sync_executor_service = self.hassette.add_child(SyncExecutorService)

    async def _start_bus(self) -> None:
        # Use HarnessEventStreamService so that test-initiated hassette.shutdown() calls do not
        # close the anyio streams and break subsequent tests sharing this module-scoped fixture.
        self.hassette._event_stream_service = self.hassette.add_child(HarnessEventStreamService)
        # The harness's counterpart of run_forever()'s first step: open before any child can send a status event.
        self.hassette._event_stream_service.open_streams()

        async def _stub_execute(cmd: Any) -> None:
            if isinstance(cmd, InvokeHandler):
                await harness_dispatch(
                    invoke_fn=lambda: cmd.listener.invoker.invoke(cmd.event),
                    error_handler=cmd.listener.invoker.error_handler or cmd.app_level_error_handler,
                    make_error_context=lambda exc: BusErrorContext(
                        exception=exc,
                        traceback="".join(traceback.format_exception(exc)),
                        topic=cmd.topic,
                        listener_name=repr(cmd.listener),
                        event=cmd.event,
                    ),
                    report=partial(self.hassette.report_failure, bucket_owner(cmd.listener.invoker.task_bucket)),
                )

        mock_executor = make_stub_executor(_stub_execute, register_method="register_listener")
        mock_executor.reconcile_registrations = AsyncMock()
        self.hassette._bus_service = self.hassette.add_child(BusService, executor=mock_executor)
        self.hassette._bus = self.hassette.add_child(Bus)

    async def _start_scheduler(self) -> None:
        async def _stub_execute(cmd: Any) -> None:
            if isinstance(cmd, ExecuteJob):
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

        mock_executor = make_stub_executor(_stub_execute, register_method="register_job")
        self.hassette._scheduler_service = self.hassette.add_child(SchedulerService, executor=mock_executor)
        self.hassette._scheduler = self.hassette.add_child(Scheduler)

    async def _start_file_watcher(self) -> None:
        self.hassette._file_watcher = self.hassette.add_child(FileWatcherService)

    async def _start_app_handler(self) -> None:
        self.hassette._command_executor = Mock(spec=CommandExecutor)
        self.hassette._command_executor.reconcile_registrations = AsyncMock()
        self.hassette._app_handler = self.hassette.add_child(AppHandler)

    async def _start_integration(self) -> None:
        self.hassette._integration_service = self.hassette.add_child(HarnessIntegrationService)

    async def _start_app_bootstrap_coordinator(self) -> None:
        self.hassette._app_bootstrap_coordinator = self.hassette.add_child(AppBootstrapCoordinator)

    async def _start_api_mock(self) -> None:
        mock_server = SimpleTestServer()
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", mock_server.handle_request)

        runner = web.AppRunner(app)
        await runner.setup()
        self._exit_stack.push_async_callback(runner.cleanup)

        site = web.TCPSite(runner, self.api_base_url.host, self.api_base_url.port)
        await site.start()
        self._exit_stack.push_async_callback(site.stop)

        self.hassette._websocket_service = Mock(spec=WebsocketService)
        configure_ready_websocket_mock(self.hassette._websocket_service)

        self.hassette._api_service = self.hassette.add_child(
            ApiResource,
            rest_url=str(self.api_base_url),
            headers_factory=lambda: {"Authorization": f"Bearer {TEST_TOKEN}"},
        )
        self.hassette._api = self.hassette.add_child(Api)

        self.api_mock = mock_server

    async def _start_state_proxy(self) -> None:
        if self.hassette._websocket_service is None:
            self.hassette._websocket_service = Mock()
            self.hassette._websocket_service._status = ResourceStatus.RUNNING
            configure_ready_websocket_mock(self.hassette._websocket_service)
        self.hassette._state_proxy = self.hassette.add_child(HarnessStateProxy)

    async def _start_state_registry(self) -> None:
        self.hassette._state_registry = STATE_REGISTRY
        self.hassette._type_registry = TYPE_REGISTRY

    _starters: typing.ClassVar[dict[str, Callable[["HassetteHarness"], typing.Awaitable[None]]]] = {
        "sync_executor": _start_sync_executor,
        "bus": _start_bus,
        "scheduler": _start_scheduler,
        "file_watcher": _start_file_watcher,
        "api_mock": _start_api_mock,
        "integration": _start_integration,
        "app_bootstrap_coordinator": _start_app_bootstrap_coordinator,
        "app_handler": _start_app_handler,
        "state_proxy": _start_state_proxy,
        "state_registry": _start_state_registry,
    }


def make_stub_executor(dispatch: Callable[[Any], Awaitable[None]], *, register_method: str) -> AsyncMock:
    """Build a mock `CommandExecutor` whose `execute` runs `dispatch` and whose register method returns fresh ids.

    Args:
        dispatch: Awaited with each command passed to `execute`.
        register_method: Name of the registration method (e.g. `register_listener`) to stub with an
            incrementing id counter starting at 1.

    Returns:
        The configured `AsyncMock(spec=CommandExecutor)`.
    """
    id_counter = itertools.count(1)

    async def _register_stub(*_args: Any, **_kwargs: Any) -> int:
        return next(id_counter)

    mock_executor = AsyncMock(spec=CommandExecutor)
    mock_executor.execute = AsyncMock(side_effect=dispatch)
    setattr(mock_executor, register_method, AsyncMock(side_effect=_register_stub))
    return mock_executor


async def collect_unretrieved_task_failures() -> None:
    """Let finished tasks' done-callbacks run, so unretrieved task failures reach the loop handler.

    A task's failure is reported when it is garbage-collected (``make_exception_handler``); a task that ended in
    the last loop turn or two is still held by its pending done-callbacks. A failed task something still
    references, or one held in a reference cycle, is not reported (a known limitation). No ``gc.collect()``
    runs here: a full collection blocks the loop for time proportional to the whole process heap, which starves
    other harnesses sharing the loop, and no peer harness (HA's ``hass`` fixture, anyio's test runner) collects
    per test either.
    """
    for _ in range(2):  # the 0-2 loop turns a finished task waits on its done-callbacks
        await asyncio.sleep(0)
