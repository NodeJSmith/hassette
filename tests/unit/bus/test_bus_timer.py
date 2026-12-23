"""``BusTimer``: the wait shared by ``debounce=`` and ``duration=`` (spec 185 D3, D7)."""

import asyncio
import logging

import pytest
from whenever import ZonedDateTime, patch_current_time

from hassette.bus.bus_timer import BusTimer
from hassette.clock import Clock
from hassette.core.dispatch_tracker import DispatchTracker
from hassette.testing import ManualClock
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, advance_clock, async_noop, make_task_bucket

START = ZonedDateTime(2026, 3, 1, 12, 0, tz="America/Chicago")


class Runs:
    """Records each run of a timer's callback, holding it open until ``release`` is set."""

    def __init__(self) -> None:
        self.started = 0
        self.finished = 0
        self.release = asyncio.Event()

    async def __call__(self) -> None:
        self.started += 1
        await self.release.wait()
        self.finished += 1


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def timer(clock: ManualClock) -> BusTimer:
    timer = BusTimer(make_task_bucket(), clock, "hold")
    timer.tracker = DispatchTracker(logging.getLogger("test"))
    return timer


async def pump_loop() -> None:
    """Let already-scheduled callbacks and task steps run; nothing here waits on real time."""
    for _ in range(5):
        await asyncio.sleep(0)


def tracker_of(timer: BusTimer) -> DispatchTracker:
    assert timer.tracker is not None
    return timer.tracker


@pytest.mark.parametrize("seconds", [0.1, 0.3, 1.1, 600])
async def test_advancing_by_exactly_the_delay_fires(timer: BusTimer, clock: ManualClock, seconds: float) -> None:
    advance_clock(clock, 0.2)  # so the elapsed reading isn't a round number
    runs = Runs()
    timer.arm(seconds, runs)
    assert timer.armed is not None
    assert timer.armed.due == clock.now().add(seconds=seconds)

    advance_clock(clock, seconds)
    assert clock.now() == timer.armed.due
    await pump_loop()

    assert runs.started == 1
    runs.release.set()
    await pump_loop()


async def test_a_wall_clock_step_does_not_fire_the_timer() -> None:
    """A system clock that jumps past the due time leaves the timer waiting for the elapsed delay."""
    clock = Clock("UTC")
    timer = BusTimer(make_task_bucket(), clock, "hold")
    runs = Runs()
    timer.arm(3600, runs)

    # Patches the wall clock only. The timer's task takes its first step inside the block, so it sees the jump.
    with patch_current_time(clock.now().add(hours=2), keep_ticking=False):
        await pump_loop()
        assert runs.started == 0

    timer.cancel()
    await pump_loop()


async def test_wait_counts_from_arming_when_the_clock_moves_before_the_task_starts(
    timer: BusTimer, clock: ManualClock
) -> None:
    """The deadline is fixed in ``arm()``, so a jump before the task's first step still counts."""
    runs = Runs()
    timer.arm(10, runs)
    advance_clock(clock, 10)
    await pump_loop()

    assert runs.started == 1
    runs.release.set()
    await pump_loop()


async def test_cancel_after_the_clock_woke_the_task_still_wins(timer: BusTimer, clock: ManualClock) -> None:
    runs = Runs()
    timer.arm(10, runs)
    await pump_loop()  # asleep on the clock
    advance_clock(clock, 10)
    timer.cancel()
    await pump_loop()

    assert runs.started == 0
    assert tracker_of(timer).is_idle


async def test_rearming_replaces_the_wait(timer: BusTimer, clock: ManualClock) -> None:
    first, second = Runs(), Runs()
    timer.arm(10, first)
    advance_clock(clock, 9)
    timer.arm(10, second)
    advance_clock(clock, 9)
    await pump_loop()
    assert (first.started, second.started) == (0, 0)

    advance_clock(clock, 1)
    await pump_loop()
    assert (first.started, second.started) == (0, 1)
    second.release.set()
    await pump_loop()


async def test_counts_as_dispatch_only_from_firing_until_the_run_ends(timer: BusTimer, clock: ManualClock) -> None:
    tracker = tracker_of(timer)
    runs = Runs()
    timer.arm(10, runs)
    await pump_loop()
    assert tracker.is_idle  # waiting isn't work

    advance_clock(clock, 10)
    await pump_loop()
    assert timer.armed is None
    assert not tracker.is_idle

    # Neither cancelling nor re-arming touches the run in progress, or its count.
    timer.cancel()
    timer.arm(10, async_noop)
    await pump_loop()
    assert not tracker.is_idle

    runs.release.set()
    await pump_loop()
    assert runs.finished == 1
    assert tracker.is_idle
    timer.cancel()


async def test_a_run_that_raises_stops_counting(timer: BusTimer, clock: ManualClock) -> None:
    async def boom() -> None:
        raise ValueError("boom")

    timer.arm(1, boom)
    assert timer.armed is not None
    task = timer.armed.task
    advance_clock(clock, 1)

    with pytest.raises(ValueError, match="boom"):
        await asyncio.wait_for(task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert tracker_of(timer).is_idle


async def test_a_task_cancelled_by_its_bucket_is_no_longer_armed(timer: BusTimer) -> None:
    timer.arm(1, async_noop)
    assert timer.armed is not None
    timer.armed.task.cancel()
    await pump_loop()

    assert timer.armed is None
