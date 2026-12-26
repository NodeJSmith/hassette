import asyncio
import inspect
import threading
import typing
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from anyio import ClosedResourceError

import hassette.core.block_io_guard as block_io_guard
import hassette.core.core as core_module
from hassette import Hassette
from hassette.api import Api
from hassette.bus import Bus
from hassette.core.api_resource import ApiResource
from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
from hassette.core.app_lifecycle.handler import AppHandler
from hassette.core.bus_service import BusService
from hassette.core.command_executor import CommandExecutor
from hassette.core.database.service import DatabaseService
from hassette.core.database.session_manager import SessionManager
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.core.event_stream_service import EventStreamService
from hassette.core.file_watcher import FileWatcherService
from hassette.core.integration_service import IntegrationService
from hassette.core.logging_service import LoggingService
from hassette.core.runtime_query_service import RuntimeQueryService
from hassette.core.scheduler_service import SchedulerService
from hassette.core.state_proxy import StateProxy
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.core.web_api_service import WebApiService
from hassette.core.web_ui_watcher import WebUiWatcherService
from hassette.core.websocket.service import WebsocketService
from hassette.exceptions import FatalError
from hassette.resources.base import Resource
from hassette.scheduler import Scheduler
from hassette.state_manager import StateManager
from hassette.testing import wait_for
from hassette.utils.service_utils import WaveOutcome, WaveResult, topological_sort, validate_dependency_graph
from tests.support.factories import make_hassette_event
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, fill_event_channel
from tests.support.run_forever import WAVE_OK, run_forever_expecting_fatal, stub_run_forever_collaborators

if typing.TYPE_CHECKING:
    from hassette.events import Event


def test_unique_name_is_constant(hassette_instance: Hassette) -> None:
    """unique_name always returns the static identifier."""
    assert hassette_instance.unique_name == "Hassette"


def test_constructor_registers_background_services(hassette_instance: Hassette) -> None:
    """Constructor wires up exactly the expected set of background services and resources."""
    child_types = {type(c) for c in hassette_instance.children}

    expected_types = {
        SyncExecutorService,
        EventStreamService,
        DatabaseService,
        IntegrationService,
        LoggingService,
        CommandExecutor,
        BusService,
        SchedulerService,
        SessionManager,
        WebsocketService,
        FileWatcherService,
        WebUiWatcherService,
        ApiResource,
        StateProxy,
        AppBootstrapCoordinator,
        AppHandler,
        RuntimeQueryService,
        TelemetryQueryService,
        WebApiService,
        Bus,
        Scheduler,
        StateManager,
        Api,
    }

    assert child_types == expected_types
    assert hassette_instance.api is not None


@pytest.fixture
def opened_hassette(hassette_instance: Hassette) -> Hassette:
    """``hassette_instance`` with its event streams open, as ``run_forever()`` leaves them."""
    hassette_instance.event_stream_service.open_streams()
    return hassette_instance


async def test_event_streams_closed_reflects_state(opened_hassette: Hassette) -> None:
    """event_streams_closed mirrors the underlying stream lifecycle."""
    assert opened_hassette.event_streams_closed is False, "Streams should start open"
    await opened_hassette.event_stream_service.close_streams()
    assert opened_hassette.event_streams_closed is True, "Streams should close after aclose"


async def test_send_blocked_on_full_channel_is_dropped_when_the_channel_closes(opened_hassette: Hassette) -> None:
    """A send waiting on a full channel returns, dropping its event, once the channel closes."""
    send_stream, _ = opened_hassette.event_stream_service.require_open_streams()  # for the blocked-send count
    fill_event_channel(opened_hassette)
    blocked_send = asyncio.create_task(opened_hassette.send_event(make_hassette_event()))
    await wait_for(lambda: send_stream.statistics().tasks_waiting_send == 1, desc="send blocked on full channel")

    await opened_hassette.event_stream_service.close_streams()

    await asyncio.wait_for(blocked_send, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert opened_hassette.event_streams_closed is True


async def test_failed_startup_close_leaves_a_draining_bus_streams_open(opened_hassette: Hassette) -> None:
    """The boot-time close skips a bus whose drain loop is running, so its teardown telemetry still arrives."""
    bus = opened_hassette.bus_service
    bus._draining = True  # coordinator-internal: stands in for a running drain loop
    await bus.close_streams_unless_draining()
    assert opened_hassette.event_streams_closed is False

    bus._draining = False  # coordinator-internal: the loop has ended
    await bus.close_streams_unless_draining()
    assert opened_hassette.event_streams_closed is True


async def test_failed_startup_close_forgets_events_sent_before_the_drain_loop(opened_hassette: Hassette) -> None:
    """Events counted before a drain loop that never ran won't be dispatched, so they don't keep the bus busy."""
    bus = opened_hassette.bus_service
    await opened_hassette.send_event(make_hassette_event())
    assert not bus.is_dispatch_idle

    await bus.close_streams_unless_draining()

    assert bus.is_dispatch_idle


async def test_bus_drain_loop_closes_streams_on_a_requested_stop(opened_hassette: Hassette) -> None:
    """Every drain-loop exit closes the streams, a requested stop included: nothing would deliver a later event."""
    bus = opened_hassette.bus_service
    serve_task = asyncio.create_task(bus.serve())
    await wait_for(lambda: bus._draining, desc="bus drain loop running")  # coordinator-internal

    opened_hassette.shutdown_event.set()  # a requested stop: process shutdown, not a bus failure
    bus.shutdown_event.set()
    # serve() checks for shutdown only after receiving an event, so send one more to wake it.
    await opened_hassette.send_event(make_hassette_event())

    await asyncio.wait_for(serve_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert opened_hassette.event_streams_closed is True


async def test_bus_serve_on_a_closed_channel_raises(opened_hassette: Hassette) -> None:
    """A drain loop that starts after a failed startup closed the channel fails at its clone."""
    await opened_hassette.event_stream_service.close_streams()

    with pytest.raises(ClosedResourceError):
        await opened_hassette.bus_service.serve()


async def test_bus_drains_events_sent_before_its_loop_started(
    opened_hassette: Hassette, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events sent once the streams open wait in the buffer, and the loop's own clone drains them."""
    bus = opened_hassette.bus_service
    receive = opened_hassette.event_stream_service.receive_stream
    dispatched: list[object] = []

    async def record(_topic: str, event: object) -> None:
        dispatched.append(event)

    monkeypatch.setattr(bus, "dispatch", record)
    early = make_hassette_event()
    await opened_hassette.send_event(early)
    assert receive.statistics().open_receive_streams == 1, "no clone exists before the loop runs"

    serve_task = asyncio.create_task(bus.serve())
    await wait_for(lambda: dispatched == [early], desc="buffered event dispatched")
    assert receive.statistics().open_receive_streams == 2, "the loop holds its own clone"

    opened_hassette.shutdown_event.set()
    bus.shutdown_event.set()
    # serve() checks for shutdown only after receiving an event, so send one more to wake it.
    await opened_hassette.send_event(make_hassette_event())
    await asyncio.wait_for(serve_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert receive.statistics().open_receive_streams == 0, "the loop's clone closed with it"


def test_loop_property_raises_when_not_started(hassette_instance: Hassette) -> None:
    """Loop property raises when Hassette is not running."""
    with pytest.raises(RuntimeError):
        _ = hassette_instance.loop


async def test_loop_property_returns_running_loop(hassette_instance: Hassette) -> None:
    """Loop property returns the configured loop once set."""
    running_loop = asyncio.get_running_loop()
    hassette_instance._loop = running_loop  # coordinator-internal
    assert hassette_instance.loop is running_loop, "loop property should return the configured loop"


async def test_send_event_writes_to_stream(opened_hassette: Hassette) -> None:
    """send_event pushes the event onto the internal stream."""
    payload = SimpleNamespace(topic="topic.demo", value=123)
    await opened_hassette.send_event(cast("Event", payload))

    received_event = await opened_hassette.event_stream_service.receive_stream.receive()
    assert received_event is payload, "send_event should push the event object"
    assert received_event.topic == "topic.demo", "event should carry its topic"


async def test_wait_for_ready_uses_config_timeout(monkeypatch: pytest.MonkeyPatch, hassette_instance: Hassette) -> None:
    """wait_for_ready calls the helper with the configured timeout."""
    waiter = AsyncMock(return_value=True)
    monkeypatch.setattr("hassette.core.core.wait_for_ready", waiter)

    resources = [Mock()]
    result = await hassette_instance.wait_for_ready(cast("list[Resource]", resources))

    waiter.assert_awaited_once_with(
        resources,
        timeout=hassette_instance.config.lifecycle.startup_timeout_seconds,
        shutdown_event=hassette_instance.shutdown_event,
    )
    assert result is True, "Expected wait_for_ready to return True from the helper"


async def test_wait_for_ready_accepts_explicit_timeout(
    monkeypatch: pytest.MonkeyPatch, hassette_instance: Hassette
) -> None:
    """wait_for_ready passes through an explicit timeout."""
    waiter = AsyncMock(return_value=False)
    monkeypatch.setattr("hassette.core.core.wait_for_ready", waiter)

    resources = [Mock()]
    result = await hassette_instance.wait_for_ready(cast("list[Resource]", resources), timeout=42)

    waiter.assert_awaited_once_with(resources, timeout=42, shutdown_event=hassette_instance.shutdown_event)
    assert result is False, "Expected wait_for_ready to return False from the helper"


async def test_run_forever_starts_and_shuts_down(hassette_instance: Hassette) -> None:
    """run_forever uses phased startup: DB first, session, then wave-based remaining services."""
    stubs = stub_run_forever_collaborators(hassette_instance)
    assert stubs.shutdown is not None

    with patch("hassette.core.core.start") as mock_start:
        task = asyncio.create_task(hassette_instance.run_forever())
        asyncio.get_event_loop().call_later(0.5, hassette_instance.shutdown_event.set)
        await wait_for(lambda: mock_start.called, desc="run_forever started")
        await task

    # Phase 1: DB started first, alone
    assert mock_start.call_args_list[0].args == (hassette_instance.database_service,)
    # Phase 2: remaining resources started after session creation (wave-by-wave)
    for child in hassette_instance.children:
        if child is not hassette_instance.database_service:
            mock_start.assert_any_call(child)
    # The wave wait runs once for the DB's own wave, then once per startup wave. The DB wave's bound
    # adds the migration budget to the startup budget.
    assert stubs.wait_for_wave.await_count >= 2
    first_wave_attempts, first_wave_timeout = stubs.wait_for_wave.await_args_list[0].args
    assert list(first_wave_attempts) == [hassette_instance.database_service]
    config = hassette_instance.config
    assert first_wave_timeout == config.lifecycle.startup_timeout_seconds + config.database.migration_timeout_seconds
    # Session created between phase 1 and phase 2
    stubs.mark_orphaned_sessions.assert_awaited_once()
    stubs.create_session.assert_awaited_once()
    stubs.shutdown.assert_awaited()
    assert hassette_instance.loop is asyncio.get_running_loop()
    assert hassette_instance.loop_thread_id == threading.get_ident(), "Thread ID does not match"


async def test_once_listener_cleanup_runs_before_anything_can_register(hassette_instance: Hassette) -> None:
    """Stale once listeners are deleted right after the session exists, before the bus and apps start.

    A once listener that fired in an earlier session keeps its row and executions when it registers again.
    Until it fires again, a later cleanup can't tell it from a stale one and would delete a live listener's row.
    """
    order: list[str] = []
    stubs = stub_run_forever_collaborators(hassette_instance)

    async def wait_for_wave(attempts: dict[Resource, asyncio.Task[None] | None], _timeout: float) -> WaveResult:
        order.append("database wave" if hassette_instance.database_service in attempts else "later wave")
        return WAVE_OK

    stubs.wait_for_wave.side_effect = wait_for_wave
    stubs.create_session.side_effect = lambda: order.append("session")

    def cleanup() -> None:
        order.append("cleanup")
        hassette_instance.shutdown_event.set()  # ends run_forever(); the stubbed waves still run first

    stubs.cleanup_stale_once_listeners.side_effect = cleanup

    with patch("hassette.core.core.start"):
        await hassette_instance.run_forever()

    assert order[:4] == ["database wave", "session", "cleanup", "later wave"]


async def test_run_forever_chains_the_prior_task_factory_and_leaves_it_called(hassette_instance: Hassette) -> None:
    """run_forever() wraps the loop's existing task factory rather than replacing it, and never removes the
    wrapper: a task with no bucket in context still goes through the prior factory after the root stops (D4).
    """
    stub_run_forever_collaborators(hassette_instance, stub_shutdown=False)
    loop = asyncio.get_running_loop()
    built_by_prior: list[str] = []

    def prior_factory(loop: asyncio.AbstractEventLoop, coro: Any, **kwargs: Any) -> "asyncio.Task[Any]":
        built_by_prior.append(getattr(coro, "__name__", "?"))
        return asyncio.Task(coro, loop=loop, **kwargs)  # kwargs-forward-ok: asyncio's task-factory convention

    previous = loop.get_task_factory()
    loop.set_task_factory(prior_factory)
    try:
        with patch("hassette.core.core.start"):
            task = asyncio.create_task(hassette_instance.run_forever())
            await wait_for(lambda: hassette_instance.ready_event.is_set(), desc="run_forever started")
            hassette_instance.shutdown_event.set()
            await task

        async def after_stop() -> None:
            pass

        await asyncio.create_task(after_stop())

        assert loop.get_task_factory() is not prior_factory, "run_forever() wraps the prior factory"
        assert "after_stop" in built_by_prior, "a no-context task still goes through the prior factory"
    finally:
        loop.set_task_factory(previous)


async def test_run_forever_waits_for_migration_longer_than_startup_timeout(
    hassette_instance: Hassette, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database migration that outlasts startup_timeout_seconds but finishes within
    migration_timeout_seconds does not fail startup (#3502).

    Uses a prod-like ratio: the startup timeout is far shorter than the migration timeout, and
    the database becomes ready after the startup timeout has elapsed.
    """
    config = hassette_instance.config
    # monkeypatch so the session-scoped config gets its real budgets back for later tests
    monkeypatch.setattr(config, "lifecycle", config.lifecycle.model_copy(update={"startup_timeout_seconds": 0.2}))
    monkeypatch.setattr(config, "database", config.database.model_copy(update={"migration_timeout_seconds": 5}))

    real_wait_for_wave = hassette_instance._wait_for_wave  # coordinator-internal
    stubs = stub_run_forever_collaborators(hassette_instance)
    assert stubs.shutdown is not None
    db = hassette_instance.database_service

    async def wait_for_wave(attempts: dict[Resource, asyncio.Task[None] | None], timeout: float) -> WaveResult:
        if list(attempts) == [db]:
            return await real_wait_for_wave(attempts, timeout)
        return WAVE_OK

    stubs.wait_for_wave.side_effect = wait_for_wave

    async def mark_orphaned_sessions() -> None:
        # The real session manager needs an open database; fail the way it would if the
        # database phase gave up before the migration finished.
        if not db.is_ready():
            raise RuntimeError("database not ready")

    stubs.mark_orphaned_sessions.side_effect = mark_orphaned_sessions

    def fake_start(resource: Resource) -> None:
        # Slow migration: the database only becomes ready after the startup timeout has passed.
        if resource is db:
            asyncio.get_running_loop().call_later(0.6, db.ready_event.set)

    with patch("hassette.core.core.start", side_effect=fake_start):
        task = asyncio.create_task(hassette_instance.run_forever())
        await wait_for(lambda: hassette_instance.ready_event.is_set(), timeout=5, desc="database phase finished")
        hassette_instance.shutdown_event.set()
        await task

    stubs.create_session.assert_awaited_once()


async def test_run_forever_handles_session_init_failure(hassette_instance: Hassette) -> None:
    """run_forever triggers shutdown and raises FatalError when session initialization raises."""
    stubs = stub_run_forever_collaborators(hassette_instance)
    assert stubs.shutdown is not None
    stubs.mark_orphaned_sessions.side_effect = RuntimeError("db broke")

    await run_forever_expecting_fatal(hassette_instance)

    stubs.mark_orphaned_sessions.assert_awaited_once()
    stubs.create_session.assert_not_awaited()
    stubs.shutdown.assert_awaited()


async def test_run_forever_fails_startup_when_wave_times_out(hassette_instance: Hassette) -> None:
    """run_forever triggers shutdown and raises FatalError when a startup wave times out."""
    # DB wave succeeds, the next wave times out
    stubs = stub_run_forever_collaborators(hassette_instance)
    assert stubs.shutdown is not None
    stubs.wait_for_wave.side_effect = [WAVE_OK, WaveResult(WaveOutcome.TIMEOUT, (hassette_instance.bus_service,))]

    await run_forever_expecting_fatal(hassette_instance)

    assert stubs.wait_for_wave.await_count == 2
    stubs.shutdown.assert_awaited_once()
    assert hassette_instance.ready_event.is_set(), "Ready event was not set"


async def test_run_forever_fails_startup_when_wave_attempt_fails(hassette_instance: Hassette) -> None:
    """A failed initialization attempt in a startup wave is fatal and names the resource."""
    stubs = stub_run_forever_collaborators(hassette_instance)
    failed = WaveResult(WaveOutcome.FAILED, (hassette_instance.bus_service,), (RuntimeError("stream closed"),))
    stubs.wait_for_wave.side_effect = [WAVE_OK, failed]

    await run_forever_expecting_fatal(hassette_instance)

    assert hassette_instance.fatal_shutdown_reason == (
        "startup failure: failed to initialize: BusService (RuntimeError: stream closed)"
    )


async def test_run_forever_exits_cleanly_on_shutdown_during_wave(hassette_instance: Hassette) -> None:
    """A shutdown requested while a wave is starting tears down without a fatal reason."""
    stubs = stub_run_forever_collaborators(hassette_instance)
    assert stubs.shutdown is not None
    stubs.wait_for_wave.side_effect = [WAVE_OK, WaveResult(WaveOutcome.SHUTDOWN)]

    with patch("hassette.core.core.start"):
        await hassette_instance.run_forever()

    assert hassette_instance.fatal_shutdown_reason is None
    stubs.shutdown.assert_awaited_once()


async def test_run_forever_fails_startup_when_database_wave_fails(hassette_instance: Hassette) -> None:
    """The database service's own wave failing is fatal before session tracking starts."""
    stubs = stub_run_forever_collaborators(hassette_instance)
    stubs.wait_for_wave.return_value = WaveResult(WaveOutcome.FAILED, (hassette_instance.database_service,), (None,))

    await run_forever_expecting_fatal(hassette_instance)

    assert (
        hassette_instance.fatal_shutdown_reason == "startup failure: failed to initialize: DatabaseService (cancelled)"
    )
    stubs.mark_orphaned_sessions.assert_not_awaited()


async def test_run_forever_cleans_up_detectors_when_db_start_fails(hassette_instance: Hassette) -> None:
    """A failure starting the database service tears the watchdog and Tier 2 monkeypatches down.

    database_service.start() runs after the watchdog + Tier 2 guard are installed but before the
    managed startup try. Without cleanup-on-failure, a raise here would skip before_shutdown(),
    leaking the daemon thread and process-global patches. This drives the real shutdown() path and
    asserts both detectors are actually gone afterward — not merely that shutdown() was called.
    """
    # dev_mode=True forces Tier 2 to install, so the teardown assertions below are non-vacuous.
    hassette_instance.config.dev_mode = True
    hassette_instance.config.blocking_io.deep_detection_enabled = True

    real_install = block_io_guard.install
    try:
        with (
            patch("hassette.core.core.start", side_effect=RuntimeError("db start broke")),
            patch.object(core_module, "install_block_io_guard", wraps=real_install) as install_spy,
            pytest.raises(FatalError),
        ):
            await hassette_instance.run_forever()

        # The guard really installed (so the next assertion can't pass vacuously), and the real
        # shutdown() path (not mocked) tore both detectors back down.
        install_spy.assert_called_once()
        assert not block_io_guard.is_installed(), "Tier 2 guard leaked after startup failure"
        # coordinator-internal: no public accessor for the watchdog slot
        assert hassette_instance._loop_watchdog is None, "Loop watchdog leaked after startup failure"
    finally:
        # Safety net: never let a failed assertion leak process-global patches into other tests.
        block_io_guard.uninstall()


async def test_before_shutdown_removes_listeners_and_leaves_the_session_open(hassette_instance: Hassette) -> None:
    """before_shutdown removes bus listeners; the session finalize waits for the foundation stage.

    Logging cleanup (shutdown_logging) is NOT performed here — it is handled
    by LoggingService.on_shutdown() via the Resource lifecycle dependency graph.
    """
    hassette_instance.bus.remove_all_listeners = Mock()
    hassette_instance.session_manager.finalize_session = AsyncMock()

    await hassette_instance.before_shutdown()

    hassette_instance.bus.remove_all_listeners.assert_called_once()
    hassette_instance.session_manager.finalize_session.assert_not_awaited()


async def test_before_shutdown_survives_listener_removal_failure(hassette_instance: Hassette) -> None:
    """before_shutdown logs and carries on when remove_all_listeners raises."""
    hassette_instance.bus.remove_all_listeners = Mock(side_effect=RuntimeError("bus error"))

    await hassette_instance.before_shutdown()

    hassette_instance.bus.remove_all_listeners.assert_called_once()


def test_before_shutdown_contains_no_logging_cleanup() -> None:
    """before_shutdown() must not reference shutdown_logging — cleanup is in LoggingService."""
    # shutdown_logging is removed from logging_.py entirely — verify it's not importable
    assert not hasattr(core_module, "shutdown_logging"), (
        "shutdown_logging was re-added to core.py; logging cleanup must stay in LoggingService"
    )

    # Verify before_shutdown source does not contain shutdown_logging reference
    source = inspect.getsource(Hassette.before_shutdown)
    assert "shutdown_logging" not in source, (
        "before_shutdown() must not call shutdown_logging(); use LoggingService.on_shutdown() instead"
    )


def test_init_order_has_no_cycles(hassette_instance: Hassette) -> None:
    """topological_sort completes without raising for the real service graph."""
    all_types = list(dict.fromkeys(type(c) for c in hassette_instance.children))
    # Should not raise ValueError
    result = topological_sort(all_types)
    assert len(result) == len(all_types)


def test_graph_validation_catches_missing_type() -> None:
    """ValueError is raised when a depends_on entry references a type not in Hassette's children.

    Exercises the same validation logic that Hassette.__init__ runs, using a stub service
    whose depends_on points to a type that is absent from the type list.
    """

    class _GhostDep(Resource):
        """A resource type absent from the registered child list."""

    class _StubService(DatabaseService):
        """Stub that declares a dependency on the unregistered _GhostDep."""

        required = False
        depends_on: ClassVar[list[type[Resource]]] = [_GhostDep]

    with pytest.raises(ValueError, match="_GhostDep"):
        validate_dependency_graph([_StubService])
