import asyncio
import contextlib
import logging
import typing
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, cast

from aiohttp import web
from whenever import Instant, ZonedDateTime
from yarl import URL

from hassette import HassetteConfig, context
from hassette.clock import Clock
from hassette.const import HASSETTE_LOGGER_NAME
from hassette.resources.failure_report import FailureSinkT, describe_exception
from hassette.testing._factories import clock_stamp
from hassette.testing._harness_resources import HarnessCommandExecutor, HarnessHassette, HarnessIntegrationService
from hassette.testing._harness_support import (
    Timeouts,
    add_note,
    collect_shutdown_errors,
    first_pass_timeout,
    wait_for,
    wait_tasks,
)
from hassette.testing._reset import reset_app_handler, reset_error_handlers, reset_integration, reset_state_proxy
from hassette.testing._server import SimpleTestServer
from hassette.testing._simulation import DEFAULT_SIMULATE_TIMEOUT
from hassette.testing._time_control import ManualClock, advance_seconds
from hassette.testing.exceptions import DrainTimeout
from hassette.testing.fake_states import complete_seeds

if typing.TYPE_CHECKING:
    from hassette.api import Api
    from hassette.bus import Bus
    from hassette.config.classes import AppManifest
    from hassette.core.app_lifecycle.handler import AppHandler
    from hassette.core.bus_service import BusService
    from hassette.core.file_watcher import FileWatcherService
    from hassette.core.scheduler_service import SchedulerService
    from hassette.core.state_proxy import StateProxy
    from hassette.events import AnyEvent, HassStateDict
    from hassette.scheduler import Scheduler
    from hassette.state_manager import StateManager
    from hassette.task_bucket import TaskBucket


LOGGER = logging.getLogger(__name__)

SETTLE_WARNING_SECONDS = 10.0
"""Real time one ``wait_until_settled`` call waits before it logs what it is waiting on."""


class HarnessNotStartedError(RuntimeError):
    """Raised when a test reads ``HassetteHarness.hassette`` (or a service through it) before ``start()``."""


class HassetteHarness:
    """Test harness that runs a real ``Hassette`` root, offline.

    ``start()`` builds a ``HarnessHassette``, makes it the current root, and starts its whole service tree in
    production's startup waves; ``stop()`` stops it through production's shutdown and restores the previous root.
    Doubles replace only the services that touch the outside world: the websocket (reporting a live connection),
    the HA REST transport (offline unless ``with_api_mock()``), the database, command executor and session manager
    (which persist nothing), the web API, and the file and web-UI watchers (the file watcher unless
    ``with_file_watcher()``).

    A harness runs once. ``start()`` registers everything it acquires on one exit stack and unwinds it itself when
    startup fails, so a failed start leaves nothing running and no root current; ``stop()`` unwinds the same stack
    after a successful one. Starting a harness a second time, running or stopped, raises ``RuntimeError``.
    """

    def __init__(
        self,
        config: HassetteConfig,
        *,
        clock: Clock | None = None,
        unused_tcp_port: int = 0,
        failure_sink: FailureSinkT | None = None,
    ) -> None:
        """Build the harness. Nothing is built or started until ``start()``.

        Args:
            config: The Hassette config for the instance under test.
            clock: The instance clock. Defaults to a ``ManualClock`` frozen at the current wall time, in
                ``config.timezone``. Pass a ``ManualClock(start)`` to choose the start time, or a ``Clock`` to
                run on wall time (``advance_time`` and ``set_time`` then raise ``TypeError``).
            unused_tcp_port: Port for the mock HA API server ``with_api_mock()`` starts.
            failure_sink: Receives each failure the root reports (``Hassette.failure_sink``).
        """
        self.config = config
        self.unused_tcp_port = unused_tcp_port
        self.clock = ManualClock(tz=config.timezone) if clock is None else clock
        self.failure_sink = failure_sink
        self.api_mock: SimpleTestServer | None = None
        self.api_base_url = URL.build(scheme="http", host="127.0.0.1", port=self.unused_tcp_port, path="/api/")
        self._use_api_mock = False
        self._use_file_watcher = False
        self._hassette: HarnessHassette | None = None
        self._started = False
        self._exit_stack: contextlib.AsyncExitStack | None = None  # set once start() succeeds; stop() closes it
        self._teardown_errors: list[Exception] = []
        self._original_app_manifests: dict[str, AppManifest] = {}

    def with_api_mock(self) -> "HassetteHarness":
        """Run a real ``ApiResource`` against a local test server (``api_mock``) instead of the offline double."""
        self._use_api_mock = True
        return self

    def with_file_watcher(self) -> "HassetteHarness":
        """Run the real ``FileWatcherService`` instead of its parked double."""
        self._use_file_watcher = True
        return self

    @property
    def hassette(self) -> HarnessHassette:
        """The root this harness runs, from ``start()`` on (and still readable after ``stop()``).

        Raises:
            HarnessNotStartedError: If the harness hasn't started.
        """
        if self._hassette is None:
            raise HarnessNotStartedError("HassetteHarness has not started; use `async with harness:` or start().")
        return self._hassette

    @property
    def state_proxy(self) -> "StateProxy":
        """The root's StateProxy."""
        return self.hassette.state_proxy

    @property
    def bus_service(self) -> "BusService":
        """The root's BusService."""
        return self.hassette.bus_service

    @property
    def scheduler_service(self) -> "SchedulerService":
        """The root's SchedulerService."""
        return self.hassette.scheduler_service

    @property
    def mock_executor(self) -> HarnessCommandExecutor:
        """The command-executor double the bus and the scheduler share; its ``execute`` sees both's commands.

        Every public ``CommandExecutor`` method on it is a mock (see ``HarnessCommandExecutor``), so tests can set
        ``side_effect`` and assert calls on each method, such as ``mock_executor.execute.reset_mock()``.
        """
        return cast("HarnessCommandExecutor", self.hassette.command_executor)

    @property
    def integration_service(self) -> "HarnessIntegrationService":
        """The root's in-memory IntegrationService."""
        return cast("HarnessIntegrationService", self.hassette.integration_service)

    @property
    def bus(self) -> "Bus":
        """The root's Bus."""
        return self.hassette.bus

    @property
    def scheduler(self) -> "Scheduler":
        """The root's Scheduler."""
        return self.hassette._scheduler

    @property
    def app_handler(self) -> "AppHandler":
        """The root's AppHandler."""
        return self.hassette.app_handler

    @property
    def file_watcher(self) -> "FileWatcherService":
        """The root's file watcher: the real one with ``with_file_watcher()``, else a parked double."""
        return self.hassette._file_watcher

    @property
    def task_bucket(self) -> "TaskBucket":
        """The root's TaskBucket."""
        return self.hassette.task_bucket

    @property
    def shutdown_event(self) -> asyncio.Event:
        """The root's shutdown event."""
        return self.hassette.shutdown_event

    @property
    def api(self) -> "Api":
        """The root's Api."""
        return self.hassette.api

    @property
    def states(self) -> "StateManager":
        """The root's StateManager."""
        return self.hassette.states

    async def send_event(self, event: "AnyEvent") -> None:
        """Delegate send_event to the root."""
        await self.hassette.send_event(event)

    async def reset(self) -> None:
        """Reset the root's services to a clean state for the next test of a shared harness.

        The integration service resets before the app handler: re-bootstrapped apps commit their
        declared entities and become owners, so they must land on an already-clean service. The app handler
        resets next: re-bootstrap registers fresh listeners/jobs, then the bus and scheduler resets clear any
        stale test-added ones, along with the app-level error handlers a test set through ``on_error()``. Error
        handlers still running are cancelled, since removing listeners and jobs leaves them running.
        """
        reset_integration(self.integration_service)
        await reset_app_handler(self.app_handler, self._original_app_manifests)
        # Cleared first: resetting the proxy syncs it again, which would read the last test's states back.
        self.hassette.fake_states.clear()
        await reset_state_proxy(self.state_proxy)
        self.bus.remove_all_listeners()
        reset_error_handlers(self.bus, self.scheduler)
        self.scheduler.remove_all_jobs()
        try:
            # Cancelled callbacks finish unwinding against the API mock's current expectations.
            await self._cancel_error_handlers_and_wait()
        finally:
            if self.api_mock is not None:
                self.api_mock.reset()

    async def _cancel_error_handlers_and_wait(self, timeout: float = DEFAULT_SIMULATE_TIMEOUT) -> None:
        """Cancel the running error handlers, then wait for them and the cancelled guarded runs to finish unwinding.

        Removal cancels an in-flight guarded run without waiting for it, so its cleanup would otherwise run during
        the next test. Only tasks being cancelled are waited on: removal can't cancel a ``parallel`` run, so one
        still in flight is left running rather than waited on, and can start its error handler later. So is a run
        that already called ``uncancel()`` and kept going. A sync error handler's thread can't be cancelled either,
        so it may still be running when this returns.

        Raises:
            DrainTimeout: A cancelled run or error handler is still unwinding after ``timeout`` seconds. A run in
                that state can still start its error handler afterwards. One that called ``uncancel()`` during the
                wait also ends here, and isn't named in the message.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        self._cancel_error_handlers()
        # Task lists are passed, never bound here, so a DrainTimeout traceback can't keep a failed task alive.
        while self._cancelling_tasks():
            finished = await wait_tasks(self._cancelling_tasks(), deadline)
            # A run whose cleanup raised has started its error handler by now, even if another is still unwinding.
            self._cancel_error_handlers()
            if not finished:
                names = [t.get_name() for t in self._cancelling_tasks()]
                raise DrainTimeout(
                    f"harness reset: cancelled runs or error handlers did not finish unwinding within {timeout}s; "
                    f"pending task names: {names}"
                )

    def _cancel_error_handlers(self) -> None:
        """Cancel each running error handler, unless it is already unwinding: a second cancel would cut that short."""
        for task in self.mock_executor.pending_error_handlers():
            if not task.cancelling():
                task.cancel()

    def _cancelling_tasks(self) -> "list[asyncio.Task[Any]]":
        """Return the pending runs and error handlers that have a cancellation in progress.

        Reads the root bus's and scheduler's buckets, plus every tracked error handler: an app's error handlers
        run in that app's own buckets.
        """
        buckets = (self.bus.task_bucket, self.scheduler.task_bucket)
        tasks = [t for b in buckets for t in b.pending_tasks()] + self.mock_executor.pending_error_handlers()
        # A root error handler is in both sources.
        return list(dict.fromkeys(t for t in tasks if t.cancelling()))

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
        """Advance the clock, stepping to each due time on the way and waiting for what fires.

        Each step moves the clock to the earliest of the next job fire time, the next debounce or hold, the next
        clock sleeper's deadline and the target, then waits until everything has settled (see ``wait_until_settled``).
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
        await self.wait_until_settled()
        while (step := self._next_wake_time()) is not None and step < target:
            clock.set(step)
            await self.wait_until_settled()
        clock.set(target)
        await self.wait_until_settled()
        return self._dispatches_started() - fired_before

    async def set_time(self, instant: Instant | ZonedDateTime) -> int:
        """Jump the clock to ``instant`` and wait for the jobs, debounces and holds due there, each firing once.

        Returns:
            The number of job dispatches the scheduler started, counted as in ``advance_time``.

        Raises:
            TypeError: If the harness runs on a system clock.
            ValueError: If ``instant`` is before the clock's current time.
        """
        clock = self._require_manual_clock()
        fired_before = self._dispatches_started()
        clock.set(instant)
        await self.wait_until_settled()
        return self._dispatches_started() - fired_before

    async def wait_until_settled(self) -> None:
        """Wait until neither the scheduler nor the bus has runnable work at the clock's current time.

        Settled means all at once: no job on the heap and no waiting debounce or hold is due at or before now, the
        scheduler's bucket has no pending work besides ``serve()`` and its sleep, no error handler is still
        running, and bus dispatch is idle. Each can start the others (a handler calls ``run_in(0)``, a job sends an
        event), so all are re-checked after each yield. Relies on the invariant stated in
        ``SchedulerService.serve``. Tasks a handler left running aren't waited for.

        There is no timeout here, only one warning naming the running work after ``SETTLE_WARNING_SECONDS``. A job or
        handler awaiting something only a later step or the test itself supplies holds this until its own timeout
        cancels it. If ``serve()`` died with a job still due, this never returns, and the test's own timeout ends it.
        """
        warning_timer = asyncio.get_running_loop().call_later(SETTLE_WARNING_SECONDS, self._warn_not_settled)
        try:
            await self._settle()
        finally:
            warning_timer.cancel()

    async def _settle(self) -> None:
        """The loop behind ``wait_until_settled``."""
        service = self.hassette.scheduler_service
        bus_service = self.hassette.bus_service
        while True:
            # Yield first so a kick()'s cancellation reaches serve() and it re-reads the heap before the check.
            await asyncio.sleep(0)
            if pending := [*service.pending_work(), *self.mock_executor.pending_error_handlers()]:
                await asyncio.wait(pending)
                continue
            if not bus_service.is_dispatch_idle:
                await bus_service.await_dispatch_idle(timeout=None)
                continue
            now = self.clock.now()
            # Due timers are read from the listeners: one the clock just woke isn't counted as dispatch until its
            # task resumes.
            if not service.has_due_job(now) and not any(timer.due <= now for timer in bus_service.waiting_timers()):
                return

    def _warn_not_settled(self) -> None:
        """Log what ``wait_until_settled`` is still waiting on."""
        now = self.clock.now()
        bus_service = self.hassette.bus_service
        error_handlers = self.mock_executor.pending_error_handlers()
        # A bus error handler also runs in its Bus's bucket; list it once.
        bus_tasks = [task for task in bus_service.running_work() if task not in error_handlers]
        LOGGER.warning(
            "Still waiting after %g real seconds, with the clock at %s, for running jobs and handlers to finish. "
            "Jobs: %s; bus tasks: %s; error handlers: %s; job still due: %s; events in transit: %d",
            SETTLE_WARNING_SECONDS,
            now,
            [task.get_name() for task in self.hassette.scheduler_service.pending_work()],
            [task.get_name() for task in bus_tasks],
            [task.get_name() for task in error_handlers],
            self.hassette.scheduler_service.has_due_job(now),
            bus_service.dispatch_inbound_count,
        )

    def _next_wake_time(self) -> ZonedDateTime | None:
        """The earliest of the next job fire time, the next debounce or hold, and the clock's next sleeper, if any.

        Jobs and bus timers are read as well as the clock's sleepers because the scheduler's own sleep, or a timer
        just armed, may not be registered on the clock yet when a settle returns.
        """
        candidates = [
            self._require_manual_clock().next_deadline(),
            self.hassette.scheduler_service.next_fire_time(),
            *(timer.due for timer in self.hassette.bus_service.waiting_timers()),
        ]
        return min((c for c in candidates if c is not None), default=None)

    def _dispatches_started(self) -> int:
        """How many scheduled-job dispatches the scheduler has started."""
        return self.hassette.scheduler_service.dispatches_started

    async def seed_state(self, entity_id: str, state_dict: "HassStateDict") -> None:
        """Seed one entity's state, as ``seed_states`` does.

        Raises:
            ValueError: If ``state_dict`` names a different entity, or ``seed_states`` rejects it.
            TimeoutError: As for ``seed_states``.
        """
        if (named := state_dict.get("entity_id")) != entity_id:
            raise ValueError(f"seed_state: the state for {entity_id!r} names a different entity, {named!r}.")
        await self.seed_states([state_dict])

    async def seed_states(self, records: "Iterable[HassStateDict]") -> None:
        """Seed entity states: what Home Assistant knows and what the state cache holds, without sending an event.

        The whole batch is checked first and stored in one step, so a bad record seeds nothing and no code on the
        event loop sees half of it. Each record is copied. ``complete_seeds`` has the rules and what is filled in.

        Waits until every event already sent has reached the cache, so none lands on top of the seed. It doesn't
        wait for those events' handlers.

        Args:
            records: One state per entity, such as ``make_state_dict`` builds.

        Raises:
            ValueError: If a record can't be a Home Assistant state, or two name the same entity.
            TimeoutError: If sent events don't reach the cache, or its lock isn't free, in time. Nothing is seeded.
        """
        seeds = complete_seeds(records, clock_stamp(self.clock))
        if not seeds:
            return
        proxy = self.state_proxy
        try:
            async with asyncio.timeout(Timeouts.STATE_SEED):
                await self._lock_state_cache_when_caught_up()
        except TimeoutError as exc:
            in_transit = self.bus_service.dispatch_inbound_count
            cause = (
                f"{in_transit} sent event(s) still in transit"
                if in_transit
                else "another task holds the state cache's lock"
            )
            raise TimeoutError(
                f"seed_states: could not seed {[seed['entity_id'] for seed in seeds]} within {Timeouts.STATE_SEED}s: "
                f"{cause}"
            ) from exc
        try:
            self.hassette.fake_states.store(seeds)
            proxy.states.update({seed["entity_id"]: seed for seed in seeds})
        finally:
            proxy.lock.release()

    async def _lock_state_cache_when_caught_up(self) -> None:
        """Acquire the state cache's lock at a moment when no sent event is still on its way there."""
        bus_service = self.bus_service
        lock = self.state_proxy.lock
        while True:
            # Wait before locking: applying an event in transit needs the lock too.
            await wait_for(lambda: bus_service.dispatch_inbound_count == 0, timeout=Timeouts.STATE_SEED, interval=0.001)
            await lock.acquire()
            # A handler can send another event while this waits for a contended lock.
            if bus_service.dispatch_inbound_count == 0:
                return
            lock.release()

    async def __aenter__(self) -> "HassetteHarness":
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.stop()

    async def start(self) -> "HassetteHarness":
        """Build a fresh root, make it current, and start its whole tree; wait for the initial state sync.

        Everything acquired is registered on one exit stack that a failed start unwinds before it re-raises, so the
        caller has nothing to stop. The startup failure stays the one raised: a teardown failure becomes a note on it.
        A harness starts once.

        Raises:
            RuntimeError: If the harness was already started (running or stopped), or the root shut down while
                starting.
            FatalError: If a startup wave failed (the root has torn down).
            TimeoutError: If ``StateProxy``'s initial state capability or the first app pass didn't finish in time.
        """
        if self._started:
            state = "running" if self._exit_stack is not None else "stopped or failed to start"
            raise RuntimeError(f"HassetteHarness runs once and this one is {state}; build a new harness.")
        self._started = True
        # So pytest's caplog sees hassette's records even after a create_core() in this process turned it off.
        logging.getLogger(HASSETTE_LOGGER_NAME).propagate = True
        stack = contextlib.AsyncExitStack()
        errors: list[Exception] = []
        try:
            if self._use_api_mock:
                await self._start_api_mock_server(stack, errors)
            root = stack.enter_context(context.use_hassette(self._build_root))
            self._hassette = root
            stack.push_async_callback(self._shutdown_root, root, errors)
            root.event_stream_service.open_streams()
            root.bind_loop()
            if not await root.start_services():
                raise RuntimeError("HassetteHarness: the root was shut down while it was starting")
            if not await root.state_proxy.wait_initial_state_capability(timeout=Timeouts.WAIT_FOR_READY):
                raise TimeoutError("Timed out waiting for StateProxy initial state capability")
            # The first pass sends an event and may start apps, so a test must not begin in the middle of it.
            await asyncio.wait_for(
                root.app_handler.lifecycle.wait_bootstrapped(),
                timeout=first_pass_timeout(self.config, root.app_handler.registry.manifests.values()),
            )
            self._original_app_manifests = {
                key: manifest.model_copy(deep=True) for key, manifest in root.app_handler.registry.manifests.items()
            }
        except BaseException as exc:
            # The stack's callbacks collect their Exceptions into ``errors``; only a cancellation can escape.
            await stack.aclose()
            for failure in errors:
                add_note(exc, f"HassetteHarness teardown also failed: {describe_exception(failure)}")
            raise
        self._teardown_errors = errors
        self._exit_stack = stack
        return self

    def _build_root(self) -> HarnessHassette:
        self.config.set_validated_app_manifests()
        return HarnessHassette(
            self.config,
            clock=self.clock,
            api_mock_url=str(self.api_base_url) if self._use_api_mock else None,
            real_file_watcher=self._use_file_watcher,
            failure_sink=self.failure_sink,
        )

    async def _start_api_mock_server(self, stack: contextlib.AsyncExitStack, errors: list[Exception]) -> None:
        mock_server = SimpleTestServer()
        self.api_mock = mock_server
        # Registered first so it unwinds last: assertion errors aren't masked by the other cleanup.
        stack.push_async_callback(self._assert_mock_clean, mock_server, errors)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", mock_server.handle_request)

        runner = web.AppRunner(app)
        await runner.setup()
        stack.push_async_callback(self._collecting, errors, runner.cleanup)

        site = web.TCPSite(runner, self.api_base_url.host, self.api_base_url.port)
        await site.start()
        stack.push_async_callback(self._collecting, errors, site.stop)

    @staticmethod
    async def _collecting(errors: list[Exception], step: Callable[[], Awaitable[object]]) -> None:
        """Run a teardown step, collecting its ``Exception`` so the steps after it still run."""
        with collect_shutdown_errors(errors):
            await step()

    @staticmethod
    async def _assert_mock_clean(mock_server: SimpleTestServer, errors: list[Exception]) -> None:
        with collect_shutdown_errors(errors, exc_types=AssertionError):
            mock_server.assert_clean()

    @staticmethod
    async def _shutdown_root(root: HarnessHassette, errors: list[Exception]) -> None:
        with collect_shutdown_errors(errors):
            await root.shutdown()
        await collect_unretrieved_task_failures()

    async def stop(self) -> None:
        """Stop the root through production's shutdown, stop the mock server, and restore the previous root.

        Unwinds what ``start()`` registered, newest first, so a cancellation during one step still runs the rest
        and then propagates. Does nothing on a harness that isn't running, including one whose ``start()`` failed
        (it already unwound itself) or that was stopped before.

        Raises:
            ExceptionGroup: The failures teardown collected (including ``api_mock.assert_clean()``'s).
        """
        stack, self._exit_stack = self._exit_stack, None
        if stack is None:
            return
        await stack.aclose()
        if self._teardown_errors:
            errors, self._teardown_errors = self._teardown_errors, []
            raise ExceptionGroup("errors during harness teardown", errors)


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
