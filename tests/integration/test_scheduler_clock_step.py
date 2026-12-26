"""Integration tests: what a system clock correction does to scheduled jobs.

A delay or a plain interval counts elapsed time, so a correction must not change the wait. A job that names a time
of day follows the clock.
"""

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import pytest
from whenever import TimeDelta, ZonedDateTime

from hassette.scheduler import After, Every
from hassette.testing import HassetteHarness
from tests.support.helpers import settle
from tests.support.stepping_clock import SteppingClock

if TYPE_CHECKING:
    from hassette.scheduler import Job

START = ZonedDateTime(2026, 3, 2, 12, 0, tz="America/Chicago")
FORWARD = TimeDelta(hours=5, minutes=10)
BACKWARD = TimeDelta(hours=-24)
BOTH_WAYS = pytest.mark.parametrize("step", [FORWARD, BACKWARD], ids=["forward", "backward"])


class FiveMinuteDelay(After):
    def __init__(self) -> None:
        super().__init__(minutes=5)


class FiveMinuteInterval(Every):
    def __init__(self) -> None:
        super().__init__(minutes=5)


class Rig:
    """A running harness on a ``SteppingClock``, with a job callable that counts its runs."""

    def __init__(self, harness: HassetteHarness, clock: SteppingClock) -> None:
        self.harness = harness
        self.clock = clock
        self.scheduler = harness.scheduler
        self.runs = 0

    async def count_run(self) -> None:
        self.runs += 1

    async def step(self, by: TimeDelta) -> None:
        """Correct the system clock by ``by`` and let the scheduler react."""
        self.clock.step_wall(by)
        await settle()
        await self.harness.wait_until_settled()

    async def step_without_settling(self, by: TimeDelta) -> None:
        """Correct the system clock from inside a job's dispatch, which ``step`` would wait on forever."""
        self.clock.step_wall(by)
        await settle()

    async def runs_after(self, seconds: float) -> int:
        """Let ``seconds`` pass and return how many runs that brought."""
        before = self.runs
        await self.harness.advance_time(seconds=seconds)
        return self.runs - before


@pytest.fixture
async def rig(test_config) -> AsyncIterator[Rig]:
    clock = SteppingClock(START, tz="America/Chicago")
    async with HassetteHarness(test_config, clock=clock) as harness:
        yield Rig(harness, clock)


@BOTH_WAYS
async def test_a_delay_is_unchanged_by_a_clock_step(rig: Rig, step: TimeDelta) -> None:
    rig.scheduler.run_in(rig.count_run, 300, name="delay")
    assert await rig.runs_after(100) == 0

    await rig.step(step)

    assert rig.runs == 0, "the step itself must not run the job"
    assert await rig.runs_after(199) == 0
    assert await rig.runs_after(1) == 1


@BOTH_WAYS
async def test_an_interval_is_unchanged_by_a_clock_step(rig: Rig, step: TimeDelta) -> None:
    rig.scheduler.run_every(rig.count_run, seconds=60, name="interval")
    assert await rig.runs_after(90) == 1

    await rig.step(step)

    assert rig.runs == 1, "the step itself must not run the job"
    assert await rig.runs_after(29) == 0
    assert await rig.runs_after(1) == 1
    assert await rig.runs_after(59) == 0
    assert await rig.runs_after(1) == 1


@BOTH_WAYS
async def test_next_run_is_corrected_and_stored(rig: Rig, step: TimeDelta) -> None:
    """``next_run`` and ``fire_at`` move with the step, keeping the jitter between them, and the row follows."""
    job = rig.scheduler.schedule(rig.count_run, After(minutes=5), name="delay", jitter=30)
    assert job.next_run is not None
    assert job.fire_at is not None
    next_run, fire_at = job.next_run, job.fire_at
    mark_job_status = rig.harness.mock_executor.mark_job_status
    mark_job_status.reset_mock()

    await rig.step(step)

    assert job.next_run == next_run.add(step)
    assert job.fire_at == fire_at.add(step)
    mark_job_status.assert_awaited_once()
    assert mark_job_status.await_args.kwargs["next_run"] == job.next_run.timestamp()
    assert mark_job_status.await_args.kwargs["fire_at"] == job.fire_at.timestamp()


@pytest.mark.parametrize("trigger", [FiveMinuteDelay(), FiveMinuteInterval()], ids=["After", "Every"])
async def test_a_subclass_of_a_delay_or_interval_moves_like_its_parent(rig: Rig, trigger: After | Every) -> None:
    job = rig.scheduler.schedule(rig.count_run, trigger, name="subclassed")

    await rig.step(FORWARD)

    assert rig.runs == 0, "the step itself must not run the job"
    assert job.next_run == START.add(FORWARD).add(minutes=5)


async def test_a_job_removed_while_moves_are_being_stored_is_not_stored(rig: Rig) -> None:
    """Moves are stored one at a time. Whichever goes first removes the other, which must then be skipped."""
    jobs = [rig.scheduler.run_in(rig.count_run, 300, name=name) for name in ("first", "second")]
    mark_job_status = rig.harness.mock_executor.mark_job_status
    mark_job_status.reset_mock()

    async def remove_the_other_job(db_id: int, *_args: object, **_kwargs: object) -> None:
        for job in jobs:
            if job.db_id != db_id:
                job.remove()

    mark_job_status.side_effect = remove_the_other_job

    await rig.step(FORWARD)

    mark_job_status.assert_awaited_once()


async def test_a_job_added_before_the_scheduler_notices_a_step_is_not_moved(rig: Rig) -> None:
    """Only the jobs scheduled under the old time are wrong; one scheduled under the new time is already right."""
    old = rig.scheduler.run_in(rig.count_run, 300, name="old")
    rig.clock.step_wall(FORWARD)
    new = rig.scheduler.run_in(rig.count_run, 300, name="new")
    await settle()

    expected = START.add(FORWARD).add(minutes=5)
    assert (old.next_run, new.next_run) == (expected, expected)


@BOTH_WAYS
async def test_a_step_while_the_next_run_is_being_stored_is_corrected(rig: Rig, step: TimeDelta) -> None:
    """The database write can take a while, so the next run must already be queued when it starts."""
    rig.scheduler.run_every(rig.count_run, seconds=60, name="interval")
    mark_job_status = rig.harness.mock_executor.mark_job_status

    async def step_during_first_write(*_args: object, **_kwargs: object) -> None:
        mark_job_status.side_effect = None
        await rig.step_without_settling(step)

    mark_job_status.side_effect = step_during_first_write
    rig.clock.set(rig.clock.now().add(seconds=60))
    await settle()
    await rig.harness.wait_until_settled()
    assert rig.runs == 1

    assert await rig.runs_after(59) == 0
    assert await rig.runs_after(1) == 1


async def test_a_change_under_a_second_moves_nothing(rig: Rig) -> None:
    job = rig.scheduler.run_in(rig.count_run, 300, name="delay")

    await rig.step(TimeDelta(milliseconds=400))

    assert job.next_run == START.add(minutes=5)


def schedule_daily(rig: Rig) -> "Job":
    return rig.scheduler.run_daily(rig.count_run, at="13:00", name="clock_job")


def schedule_once(rig: Rig) -> "Job":
    return rig.scheduler.run_once(rig.count_run, at="13:00", name="clock_job")


def schedule_anchored_interval(rig: Rig) -> "Job":
    trigger = Every(hours=1, start=START.subtract(hours=3))
    return rig.scheduler.schedule(rig.count_run, trigger, name="clock_job")


@pytest.mark.parametrize("schedule", [schedule_daily, schedule_once, schedule_anchored_interval])
async def test_a_job_that_names_a_time_follows_the_clock(rig: Rig, schedule) -> None:
    """Each is due at 13:00 by the clock, however long that takes."""
    job = schedule(rig)
    due = START.add(hours=1)
    assert job.next_run == due

    await rig.step(TimeDelta(minutes=30))
    assert job.next_run == due
    assert await rig.runs_after(30 * 60 - 1) == 0

    await rig.step(TimeDelta(minutes=-10))
    assert job.next_run == due
    assert await rig.runs_after(10 * 60) == 0
    assert await rig.runs_after(1) == 1
