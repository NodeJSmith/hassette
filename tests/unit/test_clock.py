"""Tests for the instance clock (``Clock``) and the test clock (``ManualClock``)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from whenever import Instant, TimeDelta, ZonedDateTime, patch_current_time

from hassette.clock import MAX_SLEEP_SECONDS, Clock
from hassette.testing import ManualClock
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.unit.core._fixtures_bus_scheduler import make_scheduler_service

START = ZonedDateTime(2026, 3, 1, 12, 0, tz="America/Chicago")


class TestClockSleepUntil:
    async def test_far_deadline_sleeps_in_capped_chunks_and_rechecks_wall_time(self) -> None:
        """Each loop sleep is capped at MAX_SLEEP_SECONDS and the wall clock is re-read after it."""
        clock = Clock("UTC")
        elapsed = TimeDelta(seconds=0)

        async def pass_time(seconds: float) -> None:
            nonlocal elapsed
            elapsed += TimeDelta(seconds=seconds)

        sleep = AsyncMock(side_effect=pass_time)
        with (
            patch.object(clock, "now", side_effect=lambda: START.add(elapsed)),
            patch.object(clock, "monotonic", side_effect=lambda: elapsed),
            patch("asyncio.sleep", sleep),
        ):
            await clock.sleep_until(START.add(seconds=45))

        assert [call.args[0] for call in sleep.await_args_list] == [MAX_SLEEP_SECONDS, pytest.approx(15.0)]

    async def test_a_clock_step_ends_the_sleep_early(self) -> None:
        """The caller gets to reconsider its deadline after the first chunk that shows the wall clock moved back."""
        clock = Clock("UTC")
        elapsed = TimeDelta(seconds=0)
        step = TimeDelta(seconds=0)

        async def pass_time_and_step_back(seconds: float) -> None:
            nonlocal elapsed, step
            elapsed += TimeDelta(seconds=seconds)
            step = TimeDelta(seconds=-10)

        sleep = AsyncMock(side_effect=pass_time_and_step_back)
        with (
            patch.object(clock, "now", side_effect=lambda: START.add(elapsed + step)),
            patch.object(clock, "monotonic", side_effect=lambda: elapsed),
            patch("asyncio.sleep", sleep),
        ):
            await clock.sleep_until(START.add(seconds=5))

        assert [call.args[0] for call in sleep.await_args_list] == [pytest.approx(5.0)]

    async def test_past_deadline_returns_without_sleeping(self) -> None:
        clock = Clock("UTC")
        sleep = AsyncMock()
        with patch("asyncio.sleep", sleep):
            await clock.sleep_until(clock.now().subtract(seconds=5))

        sleep.assert_not_awaited()

    async def test_none_deadline_sleeps_until_cancelled(self) -> None:
        task = asyncio.create_task(Clock().sleep_until(None))
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class TestClockMonotonic:
    async def test_wall_clock_step_does_not_end_the_sleep(self) -> None:
        """A system clock that jumps an hour ahead leaves an elapsed-time sleep waiting."""
        clock = Clock("UTC")
        deadline = clock.monotonic() + TimeDelta(hours=1)
        with patch_current_time(clock.now().add(hours=2), keep_ticking=False):
            task = asyncio.create_task(clock.sleep_until_monotonic(deadline))
            await asyncio.sleep(0)
            assert not task.done()
        task.cancel()

    async def test_early_wake_sleeps_again(self) -> None:
        clock = Clock("UTC")
        readings = iter([TimeDelta(seconds=0), TimeDelta(seconds=9), TimeDelta(seconds=10)])
        sleep = AsyncMock()
        with patch.object(clock, "monotonic", side_effect=lambda: next(readings)), patch("asyncio.sleep", sleep):
            await clock.sleep_until_monotonic(TimeDelta(seconds=10))

        assert [call.args[0] for call in sleep.await_args_list] == [10, 1]


class TestManualClock:
    async def test_every_move_counts_as_elapsed_time(self) -> None:
        clock = ManualClock(START)
        assert clock.monotonic() == TimeDelta(seconds=0)
        sleeper = asyncio.create_task(clock.sleep_until_monotonic(TimeDelta(hours=1)))
        await asyncio.sleep(0)
        assert clock.next_deadline() == START.add(hours=1)

        clock.set(START.add(hours=1))
        await asyncio.wait_for(sleeper, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert clock.monotonic() == TimeDelta(hours=1)

    def test_start_is_converted_to_the_clock_timezone(self) -> None:
        clock = ManualClock(START, tz="Europe/London")

        assert clock.now().tz_id == "Europe/London"
        assert clock.now().to_instant() == START.to_instant()

    def test_instant_start(self) -> None:
        clock = ManualClock(Instant.from_utc(2026, 3, 1, 18), tz="America/Chicago")

        assert clock.now() == START

    def test_default_start_is_wall_time_truncated_to_the_second(self) -> None:
        wall = Instant.from_utc(2026, 3, 1, 18, 0, 5, nanosecond=700_000_000)

        with patch_current_time(wall, keep_ticking=False):
            clock = ManualClock()

        assert clock.now().to_instant() == Instant.from_utc(2026, 3, 1, 18, 0, 5)

    def test_set_backwards_raises(self) -> None:
        clock = ManualClock(START)

        with pytest.raises(ValueError, match="cannot move backwards"):
            clock.set(START.subtract(seconds=1))

    async def test_set_wakes_due_sleepers_only(self) -> None:
        clock = ManualClock(START)
        soon = asyncio.create_task(clock.sleep_until(START.add(seconds=10)))
        later = asyncio.create_task(clock.sleep_until(START.add(seconds=20)))
        await asyncio.sleep(0)
        assert clock.next_deadline() == START.add(seconds=10)

        clock.set(START.add(seconds=10))
        await asyncio.sleep(0)

        assert soon.done()
        assert not later.done()
        assert clock.next_deadline() == START.add(seconds=20)
        later.cancel()

    async def test_due_deadline_returns_at_once(self) -> None:
        clock = ManualClock(START)

        await asyncio.wait_for(clock.sleep_until(START), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert clock.next_deadline() is None

    async def test_cancelled_sleeper_is_dropped(self) -> None:
        clock = ManualClock(START)
        task = asyncio.create_task(clock.sleep_until(START.add(seconds=10)))
        await asyncio.sleep(0)

        task.cancel()
        await asyncio.wait([task])

        assert clock.next_deadline() is None


async def test_kick_cancels_the_scheduler_sleep() -> None:
    """kick() (fired by add_job) wakes a scheduler sleeping with no next run time."""
    svc = make_scheduler_service()

    sleep_task = asyncio.create_task(svc.sleep(None))
    await asyncio.sleep(0)  # let the sleep reach the clock before kicking
    await asyncio.sleep(0)
    svc.kick()

    await asyncio.wait_for(sleep_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert svc._sleep_task is None


class TestKickWindowNeverSuspends:
    """Pins the invariant ``kick()`` relies on (see ``SchedulerService.serve``).

    ``kick()`` is a no-op while ``serve()`` has no sleep task, so nothing between popping the heap and registering
    the sleep task may suspend: a kick landing in such a gap would be lost. Popping the heap is synchronous; this
    steps ``sleep()`` by hand instead of racing a registration against ``serve()``.
    """

    async def test_sleep_registers_its_task_before_first_suspending(self) -> None:
        svc = make_scheduler_service()

        sleep = svc.sleep(None)
        sleep.send(None)

        assert svc._sleep_task is not None
        sleep_task = svc._sleep_task
        sleep.close()
        sleep_task.cancel()
        await asyncio.wait([sleep_task])
