"""Unit tests for the Tier 1 loop-responsiveness watchdog.

Covers:
    - blocking handler trips exactly one warning naming the app, duration ≈ T
    - await asyncio.sleep(T) trips ZERO warnings (responsiveness-based, not wall-clock)
    - default config never raises; ERROR escalates only via filterwarnings("error")
    - double start is no-op; stop leaves no thread alive; re-start works
    - no loop.set_debug anywhere in the watchdog path

Each async test that does a real time.sleep pins its own function-scoped loop so a
synchronous freeze does not starve the session-scoped loop and trip neighbouring tests.
"""

import asyncio
import contextlib
import inspect
import logging
import re
import sys
import threading
import time
import warnings
from collections.abc import AsyncIterator, Callable
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from hassette_wire import StackFrame

from hassette.context import CURRENT_EXECUTION, use
from hassette.core import loop_watchdog as loop_watchdog_module
from hassette.core.command_executor import CommandExecutor
from hassette.core.execution_context import ExecutionContext, ExecutionMarker
from hassette.core.loop_watchdog import WATCHDOG_INTERVAL_SECONDS, LoopWatchdog, StallEpisode, WatchdogEvent
from hassette.exceptions import HassetteBlockingIOWarning
from hassette.types.enums import BlockingIOBehavior
from hassette.types.types import BlockingAttributionReason

from .conftest import make_blocking_io_hassette, make_executor, make_marker_executor

pytestmark = pytest.mark.usefixtures("restore_current_execution")

_LAG = 0.10  # threshold: 100ms
_INTERVAL = WATCHDOG_INTERVAL_SECONDS  # 250ms (check_interval = /3 ≈ 83ms)
_BLOCK = 0.55  # sync-sleep duration > threshold — reliably triggers detection


def make_watchdog(
    loop: asyncio.AbstractEventLoop,
    executor: MagicMock | CommandExecutor,
    *,
    hassette: MagicMock | None = None,
    on_stall: Callable[[WatchdogEvent], object] | None = None,
    seen_before: bool = False,
) -> LoopWatchdog:
    """Build a watchdog for `executor`.

    `seen_before` marks the marker's handler key as already reported, so a stall without captured
    app frames warns on its first episode instead of logging at DEBUG.
    """
    if hassette is None:
        hassette = make_blocking_io_hassette()
    watchdog = LoopWatchdog(
        hassette,
        loop=loop,
        loop_thread_id=threading.get_ident(),
        executor=executor,
        on_stall=on_stall,
    )
    if seen_before:
        marker = CURRENT_EXECUTION.get()
        assert marker is not None
        assert marker.app_key is not None
        watchdog._seen_stall_keys.add((marker.app_key, marker.listener_id, marker.job_id))
    return watchdog


def make_idle_watchdog() -> LoopWatchdog:
    """Build a watchdog whose executor has no execution bound.

    Used by lifecycle tests (start/stop/restart) that only care that the daemon thread starts
    and stops cleanly, not about stall attribution.
    """
    loop = asyncio.get_running_loop()
    executor = MagicMock()
    executor.bound_executions = 0
    return make_watchdog(loop, executor)


async def freeze_loop_and_recover(
    executor: MagicMock,
    *,
    block_seconds: float = _BLOCK,
    clear_marker_before_recovery: bool = False,
) -> None:
    """Freeze the loop thread for `block_seconds` so the watchdog detects a stall, then let it
    recover.

    Every stall-detection test in this file shares this synchronous-freeze-then-async-recover
    shape; only the surrounding warnings-capture context, the watchdog under test, and these two
    parameters vary per test. When `clear_marker_before_recovery` is True, the current
    execution is cleared before the recovery sleep — the "handler" is done, so a
    CPU-starvation tick lag during recovery (common under heavy CI parallelism) finds no live
    execution and opens no second episode, keeping single-warning assertions true under load.
    """
    time.sleep(block_seconds)  # noqa: ASYNC251 — intentional loop freeze; this is what we detect
    if clear_marker_before_recovery:
        executor.bound_executions = 0
        CURRENT_EXECUTION.set(None)
    await asyncio.sleep(_INTERVAL * 2)


@contextlib.asynccontextmanager
async def running_watchdog(watchdog: LoopWatchdog) -> AsyncIterator[LoopWatchdog]:
    """start() `watchdog` on entry, guarantee stop() on exit — even if the body raises."""
    watchdog.start()
    try:
        yield watchdog
    finally:
        watchdog.stop()


async def run_stall_episode(
    loop: asyncio.AbstractEventLoop,
    executor: MagicMock,
    *,
    hassette: MagicMock | None = None,
    block_seconds: float = _BLOCK,
    clear_marker_before_recovery: bool = False,
) -> None:
    """Build a watchdog, start it, freeze the loop thread, let it recover, then stop.

    The watchdog has already seen the marker's handler, so an attributed stall warns rather than
    taking the first-seen DEBUG path.

    The full build/start/detect/recover/stop lifecycle most stall-detection tests in this file
    need. A test that must inspect watchdog state between recovery and stop (e.g. confirming the
    daemon thread survived an escalated warning), or that builds LoopWatchdog directly (e.g. to
    pass on_stall), calls freeze_loop_and_recover directly instead so it can keep its own
    watchdog reference and try/finally around the inspection.
    """
    watchdog = make_watchdog(loop, executor, hassette=hassette, seen_before=True)
    watchdog.start()
    try:
        await freeze_loop_and_recover(
            executor, block_seconds=block_seconds, clear_marker_before_recovery=clear_marker_before_recovery
        )
    finally:
        watchdog.stop()


def test_watchdog_does_not_call_set_debug() -> None:
    """LoopWatchdog must never call loop.set_debug(True)."""
    src = inspect.getsource(loop_watchdog_module)
    assert "set_debug" not in src, "loop_watchdog.py must not reference set_debug"


@pytest.mark.asyncio(loop_scope="function")
async def test_double_start_is_noop() -> None:
    """Starting the watchdog twice is a no-op — second call must not spawn another thread."""
    watchdog = make_idle_watchdog()
    async with running_watchdog(watchdog):
        thread_after_first = watchdog._daemon_thread
        watchdog.start()  # second call — must be a no-op
        assert watchdog._daemon_thread is thread_after_first, "double start spawned a second thread"


@pytest.mark.asyncio(loop_scope="function")
async def test_stop_cleans_up_thread_and_handle() -> None:
    """After stop(), no daemon thread is alive and the tick handle is cancelled."""
    watchdog = make_idle_watchdog()
    watchdog.start()
    thread = watchdog._daemon_thread
    assert thread is not None
    assert thread.is_alive()

    watchdog.stop()

    assert not thread.is_alive(), "daemon thread outlived stop()"
    assert watchdog._tick_handle is None, "tick handle not cleared after stop()"
    assert watchdog._daemon_thread is None, "daemon thread reference not cleared after stop()"


@pytest.mark.asyncio(loop_scope="function")
async def test_stop_before_start_is_noop() -> None:
    """Calling stop() on an unstarted watchdog must not raise."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor()
    watchdog = make_watchdog(loop, executor)
    watchdog.stop()  # must not raise


@pytest.mark.asyncio(loop_scope="function")
async def test_restart_after_stop_works() -> None:
    """After stop(), a second start() re-installs cleanly."""
    watchdog = make_idle_watchdog()
    watchdog.start()
    watchdog.stop()

    # Second start must succeed and spawn a fresh thread.
    watchdog.start()
    try:
        assert watchdog._daemon_thread is not None
        assert watchdog._daemon_thread.is_alive()
    finally:
        watchdog.stop()


@pytest.mark.asyncio(loop_scope="function")
async def test_blocking_sleep_emits_exactly_one_warning() -> None:
    """A time.sleep > threshold on the loop thread produces exactly ONE warning.

    A real time.sleep is required to produce a genuine tick stall; the function-scoped
    loop keeps that freeze from starving other tests.
    """
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="kitchen_lights")

    # filterwarnings("error") is the global default in this test suite, so
    # pytest.warns must temporarily downgrade back to warning to catch it.
    with pytest.warns(HassetteBlockingIOWarning) as record:
        # The "handler" is done: clear its marker (as unbind_execution_context does in
        # production) before yielding — see freeze_loop_and_recover's docstring for why.
        await run_stall_episode(loop, executor, clear_marker_before_recovery=True)

    # Exactly one warning, naming the right app.
    assert len(record) == 1, f"expected 1 warning, got {len(record)}: {[str(w.message) for w in record]}"
    msg = str(record[0].message)
    assert "kitchen_lights" in msg, f"app key not in warning: {msg!r}"
    assert HassetteBlockingIOWarning == record[0].category


@pytest.mark.asyncio(loop_scope="function")
async def test_blocking_sleep_warning_reports_full_duration() -> None:
    """The reported stall duration approximates the full block T, not the detection latency.

    Warn-after means the duration is measured across the whole freeze (tick-starvation span),
    so it must be close to T (~550ms), not the old first-detection value (~threshold ≈ 167ms).
    """
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="my_app")

    with pytest.warns(HassetteBlockingIOWarning) as record:
        await run_stall_episode(loop, executor)

    msg = str(record[0].message)
    match = re.search(r"stall: (\d+)ms", msg)
    assert match is not None, f"no stall duration in warning: {msg!r}"
    reported_ms = int(match.group(1))
    block_ms = _BLOCK * 1000.0
    # Must be close to the real block, not the ~threshold value the old first-detection logic gave.
    # Generous bounds absorb scheduling jitter while still excluding the ~167ms regression.
    assert reported_ms >= block_ms * 0.7, f"duration {reported_ms}ms under-reports block {block_ms:.0f}ms"
    assert reported_ms <= block_ms * 2.0, f"duration {reported_ms}ms over-reports block {block_ms:.0f}ms"


@pytest.mark.asyncio(loop_scope="function")
async def test_async_sleep_produces_no_warning() -> None:
    """Await asyncio.sleep(T) for T >> threshold MUST produce zero warnings.

    The central correctness test: the loop stays responsive across an await, so the tick
    keeps advancing and no stall is ever detected.

    Detection is gated on tick staleness, not marker age. While the handler
    awaits, the loop is free and the tick advances normally — so no stall is
    ever flagged, even though the execution marker has been set for T seconds.
    """
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="slow_but_fine_app")

    # Give the watchdog a live marker (as if an execution is running) and
    # let it run for more than _BLOCK while the loop stays responsive.
    with warnings.catch_warnings():
        warnings.simplefilter("error", HassetteBlockingIOWarning)
        watchdog = make_watchdog(loop, executor)
        async with running_watchdog(watchdog):
            # This must not raise — the loop is free throughout.
            await asyncio.sleep(_BLOCK + _INTERVAL)
    # If we reach here without an exception, zero warnings were emitted. ✓


@pytest.mark.asyncio(loop_scope="function")
async def test_default_config_emits_warning_not_exception() -> None:
    """Under default config (WARN), a stall emits a warning — never an unconditional raise."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="any_app")

    # Temporarily suppress the global "error" filter so we can catch the plain warning.
    with pytest.warns(HassetteBlockingIOWarning):
        await run_stall_episode(loop, executor)
    # Reaching here means: a warning was emitted but no exception was raised ✓


@pytest.mark.asyncio(loop_scope="function")
async def test_error_behavior_emits_via_warnings_not_unconditional_raise() -> None:
    """ERROR behavior still routes through warnings.warn; the watchdog never raises itself.

    ERROR differs from IGNORE (it emits) but not from WARN at the watchdog: both call
    warnings.warn. Escalation to an exception is the user's filterwarnings("error"), applied by
    the warnings machinery — not an unconditional raise from the watchdog. The warning is emitted
    from the daemon thread, so it cannot propagate into this coroutine; we assert it is emitted.
    """
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="strict_app")
    hassette = make_blocking_io_hassette(behavior=BlockingIOBehavior.ERROR)

    with pytest.warns(HassetteBlockingIOWarning):
        await run_stall_episode(loop, executor, hassette=hassette)


@pytest.mark.asyncio(loop_scope="function")
async def test_on_stall_fires_before_warning_and_survives_escalation() -> None:
    """on_stall (persist) is called before warnings.warn, so a filterwarnings('error') escalation
    neither skips persistence nor kills the daemon thread.

    Regression: previously _emit warned before calling on_stall, so an escalated warning raised on
    the daemon thread skipped the persist AND killed the watchdog.
    """
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="persist_app")
    on_stall = MagicMock()
    hassette = make_blocking_io_hassette()

    with warnings.catch_warnings():
        warnings.filterwarnings("error", category=HassetteBlockingIOWarning)
        watchdog = make_watchdog(loop, executor, hassette=hassette, on_stall=on_stall, seen_before=True)
        watchdog.start()
        try:
            # Handler done — clear the marker so a CPU-starvation tick lag during recovery opens
            # no second episode (which would call on_stall twice and fail assert_called_once).
            await freeze_loop_and_recover(executor, clear_marker_before_recovery=True)
            # The daemon must still be alive after the escalated warning (not killed).
            assert watchdog._daemon_thread is not None
            assert watchdog._daemon_thread.is_alive()
        finally:
            watchdog.stop()

    on_stall.assert_called_once()


@pytest.mark.asyncio(loop_scope="function")
async def test_ignore_behavior_suppresses_warning() -> None:
    """BlockingIOBehavior.IGNORE suppresses warning entirely."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="ignored_app")

    # Build a hassette mock whose resolve_blocking_io_behavior returns IGNORE.
    # The simplest way: set the global blocking_io.behavior to IGNORE.
    hassette = make_blocking_io_hassette(behavior=BlockingIOBehavior.IGNORE)
    # Also mock the config accessor path used by resolve_blocking_io_behavior.
    hassette.config.blocking_io.behavior = BlockingIOBehavior.IGNORE

    with warnings.catch_warnings():
        warnings.simplefilter("error", HassetteBlockingIOWarning)
        await run_stall_episode(loop, executor, hassette=hassette)
    # No exception raised → IGNORE suppressed the warning ✓


@pytest.mark.asyncio(loop_scope="function")
async def test_deduplication_one_warning_per_stall_episode() -> None:
    """A single stall episode spanning multiple daemon polls emits exactly ONE warning."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="dedup_app")

    with pytest.warns(HassetteBlockingIOWarning) as record:
        # Sleep long enough that the daemon polls several times (> 3 check intervals).
        await run_stall_episode(loop, executor, block_seconds=_BLOCK * 2, clear_marker_before_recovery=True)

    assert len(record) == 1, f"expected 1 warning for one stall, got {len(record)}"


def test_watchdog_event_fields() -> None:
    """WatchdogEvent carries all fields needed for blocking_events persistence."""
    event = WatchdogEvent(
        app_key="lights_app",
        instance_name="office",
        execution_id="exec-abc",
        stall_duration_ms=350.0,
        tier="watchdog",
        frames=(),
        detected_at=time.time(),
        reason="attributed",
    )
    assert event.tier == "watchdog"
    assert event.app_key == "lights_app"
    assert event.stall_duration_ms == 350.0
    assert event.instance_name == "office"
    assert event.frames == ()
    assert event.stack_text is None
    assert event.reason == "attributed"


def test_no_task_on_the_loop_is_a_framework_stall() -> None:
    """A frozen callback runs in no task, so the execution bound at the time isn't credited."""
    executor = make_marker_executor()
    # A loop that never ran has no current task, and any object can stand in for one.
    watchdog = make_watchdog(cast("asyncio.AbstractEventLoop", object()), executor)

    episode = watchdog._capture_episode()
    assert episode is not None
    assert (episode.marker, episode.reason) == (None, "framework")


@pytest.mark.asyncio(loop_scope="function")
async def test_unreadable_task_is_a_displaced_stall() -> None:
    """When the frozen task can't be read, no app is credited."""
    executor = make_marker_executor()
    watchdog = make_watchdog(asyncio.get_running_loop(), executor)

    with patch("hassette.core.loop_watchdog.asyncio.current_task", side_effect=RuntimeError("unreadable")):
        episode = watchdog._capture_episode()
    assert episode is not None
    assert (episode.marker, episode.reason) == (None, "displaced")


@pytest.mark.asyncio(loop_scope="function")
async def test_uncredited_stall_with_nothing_running_is_not_recorded() -> None:
    watchdog = make_idle_watchdog()

    assert watchdog._capture_episode() is None


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.usefixtures("patch_command_executor_repository")
async def test_uncredited_stall_is_recorded_while_another_execution_still_runs() -> None:
    """One execution ending doesn't hide a freeze from the ones still running."""
    executor = make_executor()
    watchdog = make_watchdog(asyncio.get_running_loop(), executor)
    context = ExecutionContext(app_key="kitchen_lights", instance_name=None)

    _, still_running = executor.bind_execution_context(context)
    _, ended = executor.bind_execution_context(context)
    executor.unbind_execution_context(ended)
    with use(CURRENT_EXECUTION, None):
        assert watchdog._capture_episode() is not None

    executor.unbind_execution_context(still_running)
    assert watchdog._capture_episode() is None


@pytest.mark.asyncio(loop_scope="function")
async def test_ignore_holds_for_an_app_removed_before_the_stall_is_reported() -> None:
    """An app frozen in ``on_shutdown`` can be gone by the time the loop recovers; its setting still applies."""
    executor = make_marker_executor(app_key="leaving_app")
    hassette = make_blocking_io_hassette(behavior=BlockingIOBehavior.WARN)
    hassette.app_handler.get.return_value = MagicMock()
    hassette.app_handler.get.return_value.app_config.blocking_io_behavior = BlockingIOBehavior.IGNORE
    on_stall = MagicMock()
    watchdog = make_watchdog(asyncio.get_running_loop(), executor, hassette=hassette, on_stall=on_stall)

    episode = watchdog._capture_episode()
    assert episode is not None
    hassette.app_handler.get.return_value = None
    watchdog._emit_stall(episode, 0.5)

    on_stall.assert_not_called()


@pytest.mark.asyncio(loop_scope="function")
async def test_uncredited_stall_warning_names_no_app() -> None:
    """A freeze outside the bound execution is recorded with no app, and its warning says <framework>."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="innocent_app")
    captured: list[WatchdogEvent] = []

    with pytest.warns(HassetteBlockingIOWarning) as record, use(CURRENT_EXECUTION, None):
        watchdog = make_watchdog(loop, executor, on_stall=captured.append)
        async with running_watchdog(watchdog):
            await freeze_loop_and_recover(executor, clear_marker_before_recovery=True)

    msg = str(record[0].message)
    assert "innocent_app" not in msg
    assert "<framework>" in msg
    assert (captured[0].app_key, captured[0].execution_id, captured[0].reason) == (None, None, "displaced")


@pytest.mark.asyncio(loop_scope="function")
async def test_stall_captures_structured_frames_of_the_frozen_code() -> None:
    """With stack capture on, the event carries the frozen code's frames, innermost first."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="kitchen_lights")
    captured: list[WatchdogEvent] = []

    # First stall from this location: persisted, logged at DEBUG, no warning.
    watchdog = make_watchdog(
        loop, executor, hassette=make_blocking_io_hassette(capture_stack_on_block=True), on_stall=captured.append
    )
    async with running_watchdog(watchdog):
        await freeze_loop_and_recover(executor, clear_marker_before_recovery=True)

    assert captured
    innermost = captured[0].frames[0]
    assert (innermost.function, innermost.filename, innermost.module) == ("freeze_loop_and_recover", __file__, __name__)
    assert captured[0].stack_text is not None
    assert captured[0].stack_text.splitlines()[0] == (
        f'  File "{__file__}", line {innermost.lineno}, in freeze_loop_and_recover ({__name__})'
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_attributed_block_records_reason_attributed() -> None:
    """A freeze inside an execution is attributed to its app, reason='attributed'."""
    loop = asyncio.get_running_loop()
    executor = make_marker_executor(app_key="kitchen_lights")
    captured: list[WatchdogEvent] = []

    with pytest.warns(HassetteBlockingIOWarning):
        watchdog = make_watchdog(loop, executor, on_stall=captured.append, seen_before=True)
        async with running_watchdog(watchdog):
            await freeze_loop_and_recover(executor, clear_marker_before_recovery=True)

    assert captured
    assert captured[0].app_key == "kitchen_lights"
    assert captured[0].reason == "attributed"
    assert captured[0].execution_id == "exec-test"


# Issue #3307 — a one-off stall is weak evidence, so the first stall per location logs at DEBUG
# and only a repeat warns. These drive _emit_stall directly: no real freeze is needed, and the
# suite's global "error" filter turns any unexpected warning into a failure.
def make_key_watchdog(
    *, hassette: MagicMock | None = None, on_stall: Callable[[WatchdogEvent], object] | None = None
) -> LoopWatchdog:
    """A never-started watchdog for driving _emit_stall directly; its loop is a bare sentinel."""
    return make_watchdog(cast("asyncio.AbstractEventLoop", object()), MagicMock(), hassette=hassette, on_stall=on_stall)


def emit_stall(
    watchdog: LoopWatchdog,
    marker: ExecutionMarker | None,
    frames: tuple[StackFrame, ...],
    reason: BlockingAttributionReason = "attributed",
    *,
    behavior: BlockingIOBehavior = BlockingIOBehavior.WARN,
) -> None:
    """Report a half-second stall credited to ``marker``."""
    episode = StallEpisode(marker=marker, reason=reason, frozen_since=0.0, frames=frames, behavior=behavior)
    watchdog._emit_stall(episode, 0.5)


def make_attributed_marker(app_key: str = "kitchen_lights", *, listener_id: int | None = 7) -> ExecutionMarker:
    return ExecutionMarker(app_key, None, "exec-test", listener_id=listener_id)


def app_frame(lineno: int, function: str = "on_motion") -> StackFrame:
    return StackFrame(filename=__file__, lineno=lineno, function=function, module=__name__)


def test_stall_warning_and_debug_line_carry_the_stack_apart(caplog: pytest.LogCaptureFixture) -> None:
    """The stack is the warning's ``stack`` and the DEBUG record's ``stack_info``, never part of the headline."""
    watchdog = make_key_watchdog()
    marker = make_attributed_marker()
    frames = (app_frame(10),)

    with caplog.at_level(logging.DEBUG, logger=loop_watchdog_module.__name__):
        emit_stall(watchdog, marker, frames)
    with pytest.warns(HassetteBlockingIOWarning) as record:
        emit_stall(watchdog, marker, frames)

    [debug] = [r for r in caplog.records if "Event loop stalled" in r.getMessage()]
    warning = record[0].message
    assert isinstance(warning, HassetteBlockingIOWarning)
    assert "\n" not in warning.summary
    assert "\n" not in debug.getMessage()
    assert warning.stack is not None
    assert warning.stack.startswith("Loop thread stack (non-framework frames):\n  File ")
    assert debug.stack_info == warning.stack
    assert str(warning) == f"{warning.summary}\n{warning.stack}"
    assert debug.funcName == "_emit"


def test_first_seen_stall_logs_debug_and_repeat_warns(caplog: pytest.LogCaptureFixture) -> None:
    """The first stall for a key is persisted and logged at DEBUG with no warning; a repeat warns."""
    on_stall = MagicMock()
    watchdog = make_key_watchdog(on_stall=on_stall)
    marker = make_attributed_marker()
    frames = (app_frame(10),)

    with caplog.at_level(logging.DEBUG, logger=loop_watchdog_module.__name__):
        emit_stall(watchdog, marker, frames)
    assert on_stall.call_count == 1
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG and "Event loop stalled" in r.getMessage()]
    assert len(debug) == 1
    assert "kitchen_lights" in debug[0].getMessage()

    with pytest.warns(HassetteBlockingIOWarning, match="kitchen_lights"):
        emit_stall(watchdog, marker, frames)
    assert on_stall.call_count == 2


def test_stall_keys_are_independent() -> None:
    """A different app-code line, app, or handler is its own key and starts at DEBUG again."""
    watchdog = make_key_watchdog()
    emit_stall(watchdog, make_attributed_marker(), (app_frame(10),))

    # None of these repeats an earlier key, so none warns.
    emit_stall(watchdog, make_attributed_marker(), (app_frame(20),))
    emit_stall(watchdog, make_attributed_marker("other_app"), (app_frame(10),))
    emit_stall(watchdog, make_attributed_marker(listener_id=7), ())
    emit_stall(watchdog, make_attributed_marker(listener_id=8), ())

    with pytest.warns(HassetteBlockingIOWarning):
        emit_stall(watchdog, make_attributed_marker(listener_id=8), ())


def test_stall_key_uses_innermost_app_code_frame() -> None:
    """Library frames inside the app-code frame don't split the key: the app line decides it."""
    watchdog = make_key_watchdog()
    requests_frame = StackFrame(filename=f"{sys.prefix}/lib/site-packages/requests/api.py", lineno=1, function="get")
    httpx_frame = StackFrame(filename=f"{sys.prefix}/lib/site-packages/httpx/api.py", lineno=5, function="get")
    marker = make_attributed_marker()

    expected = ("kitchen_lights", __file__, 10, "on_motion")
    assert watchdog._stall_key("kitchen_lights", marker, (requests_frame, app_frame(10))) == expected
    assert watchdog._stall_key("kitchen_lights", marker, (httpx_frame, app_frame(10))) == expected
    # No app-code frame at all: fall back to the handler.
    assert watchdog._stall_key("kitchen_lights", marker, (requests_frame,)) == ("kitchen_lights", 7, None)


@pytest.mark.parametrize("reason", ["displaced", "framework"])
def test_unattributed_stall_warns_on_first_sight(reason: BlockingAttributionReason) -> None:
    """Displaced and framework stalls skip the first-seen demotion and warn every time."""
    watchdog = make_key_watchdog()
    with pytest.warns(HassetteBlockingIOWarning, match="<framework>"):
        emit_stall(watchdog, None, (app_frame(10),), reason)
    assert not watchdog._seen_stall_keys


def test_attributed_stall_without_app_key_warns_on_first_sight() -> None:
    """A confirmed task with no app_key (framework-owned execution) is unattributed and always warns."""
    watchdog = make_key_watchdog()
    marker = ExecutionMarker(None, None, "exec-test", listener_id=7)
    with pytest.warns(HassetteBlockingIOWarning, match="<framework>"):
        emit_stall(watchdog, marker, (app_frame(10),))
    assert not watchdog._seen_stall_keys


def test_ignore_behavior_skips_first_seen_tracking() -> None:
    """IGNORE returns before persistence and before the key is recorded."""
    on_stall = MagicMock()
    watchdog = make_key_watchdog(on_stall=on_stall)
    emit_stall(watchdog, make_attributed_marker(), (app_frame(10),), behavior=BlockingIOBehavior.IGNORE)
    on_stall.assert_not_called()
    assert not watchdog._seen_stall_keys


def test_seen_stall_keys_bounded_and_cleared_when_full() -> None:
    """The seen set never exceeds its cap; adding a key to a full set clears it first."""
    watchdog = make_key_watchdog()
    cap = loop_watchdog_module._MAX_SEEN_STALL_KEYS
    for i in range(cap):
        assert watchdog._is_first_sighting(("app", i, None))
    assert len(watchdog._seen_stall_keys) == cap
    assert not watchdog._is_first_sighting(("app", 0, None))

    assert watchdog._is_first_sighting(("app", cap, None))
    assert watchdog._seen_stall_keys == {("app", cap, None)}
    # A key seen before the clear is first-seen again.
    assert watchdog._is_first_sighting(("app", 0, None))
