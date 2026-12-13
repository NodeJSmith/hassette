"""Tests for the instance clock (``Clock``) and the test clock (``ManualClock``)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fair_async_rlock import FairAsyncRLock
from whenever import Instant, ZonedDateTime, patch_current_time

from hassette.clock import MAX_SLEEP_SECONDS, Clock
from hassette.scheduler.job_queue import HeapQueue, _ScheduledJobQueue
from hassette.testing import ManualClock
from tests.support.factories import make_scheduled_job
from tests.unit.core._fixtures_bus_scheduler import make_scheduler_service

START = ZonedDateTime(2026, 3, 1, 12, 0, tz="America/Chicago")


class TestClockSleepUntil:
    async def test_far_deadline_sleeps_in_capped_chunks_and_rechecks_wall_time(self) -> None:
        """Each loop sleep is capped at MAX_SLEEP_SECONDS and the wall clock is re-read after it."""
        clock = Clock("UTC")
        now_values = iter([START, START.add(seconds=30), START.add(seconds=60)])
        sleep = AsyncMock()
        with patch.object(clock, "now", side_effect=lambda: next(now_values)), patch("asyncio.sleep", sleep):
            await clock.sleep_until(START.add(seconds=45))

        assert [call.args[0] for call in sleep.await_args_list] == [MAX_SLEEP_SECONDS, pytest.approx(15.0)]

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


class TestManualClock:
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

        await asyncio.wait_for(clock.sleep_until(START), timeout=1)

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

    await asyncio.wait_for(sleep_task, timeout=1)
    assert svc._sleep_task is None


class TestKickWindowNeverSuspends:
    """Pins the invariant ``kick()`` relies on (see ``SchedulerService.serve``).

    ``kick()`` is a no-op while ``serve()`` has no sleep task, so nothing between popping the heap and registering
    the sleep task may suspend: a kick landing in such a gap would be lost. A later kick usually heals a lost one,
    which is why these step the coroutines by hand instead of racing a registration against ``serve()``.
    """

    async def test_popping_due_jobs_completes_without_suspending(self) -> None:
        queue = _ScheduledJobQueue.__new__(_ScheduledJobQueue)
        queue._lock = FairAsyncRLock()
        queue._queue = HeapQueue()
        queue.logger = MagicMock()
        queue.hassette = MagicMock()
        queue.hassette.clock = ManualClock(START)
        job = make_scheduled_job(trigger=None)
        job.set_next_run(START)
        await queue.add(job)

        pop = queue.pop_due_and_peek_next(START)
        with pytest.raises(StopIteration) as finished:
            pop.send(None)

        assert finished.value.value == ([job], None)

    async def test_sleep_registers_its_task_before_first_suspending(self) -> None:
        svc = make_scheduler_service()

        sleep = svc.sleep(None)
        sleep.send(None)

        assert svc._sleep_task is not None
        sleep_task = svc._sleep_task
        sleep.close()
        sleep_task.cancel()
        await asyncio.wait([sleep_task])
