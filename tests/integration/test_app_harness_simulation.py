"""Integration tests for harness time control: ``start=``, ``advance_time`` and ``set_time``.

Every harness runs on a ``ManualClock``. Advancing steps through each due time and waits until the scheduler
settles; setting an absolute time jumps there and fires each due job once.
"""

import asyncio
import math

import pytest
from whenever import Instant, ZonedDateTime

import hassette.utils.date_utils as date_utils
from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.clock import Clock
from hassette.exceptions import HassetteNotInitializedError
from hassette.scheduler.triggers import Once
from hassette.testing import AppTestHarness, HassetteHarness, ManualClock
from hassette.testing.config import make_test_config
from tests.support.factories import make_probe_app

START = Instant.from_utc(2026, 4, 7, 6, 0)
CHICAGO = "America/Chicago"


class SimTestApp(App[AppConfig]):
    """Registers a 07:00 daily job on initialize."""

    service_calls: int

    async def on_initialize(self) -> None:
        self.service_calls = 0
        await self.scheduler.run_daily(self.daily_task, at="07:00", name="daily")

    async def daily_task(self) -> None:
        await self.api.call_service("cover", "open_cover", entity_id="cover.blinds")
        self.service_calls += 1


DueInAMinuteApp = make_probe_app(lambda app: app.scheduler.run_in(app.task, 60, name="due"), counter=True)
EveryMinuteApp = make_probe_app(lambda app: app.scheduler.run_every(app.task, seconds=60, name="tick"), counter=True)


async def test_start_is_in_effect_before_on_initialize():
    """Jobs registered in on_initialize resolve against the start instant, not wall time."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START, timezone=CHICAGO) as harness:
        jobs = await harness.require_harness().scheduler_service.get_all_jobs()
        daily = next(j for j in jobs if j.name == "daily")

        assert date_utils.now() == START.to_tz(CHICAGO)
        assert daily.next_run == ZonedDateTime(2026, 4, 7, 7, 0, tz=CHICAGO)


async def test_default_start_is_frozen_wall_time():
    """With no start, the clock starts at the wall time, truncated to the second, and stays there until moved."""
    before = Instant.now().round("second", mode="floor")
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}) as harness:
        frozen = date_utils.now()
        await asyncio.sleep(0.01)

        assert date_utils.now() == frozen
        assert before <= frozen.to_instant() <= Instant.now()
        assert harness.app.now() == frozen


async def test_set_time_converts_to_the_clock_timezone():
    """A ZonedDateTime in another zone names the same instant in the clock's zone."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START, timezone=CHICAGO) as harness:
        await harness.set_time(ZonedDateTime(2026, 4, 7, 9, 0, tz="Europe/London"))

        assert date_utils.now() == ZonedDateTime(2026, 4, 7, 3, 0, tz=CHICAGO)


async def test_set_time_backwards_raises():
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        with pytest.raises(ValueError, match="cannot move backwards"):
            await harness.set_time(START.subtract(seconds=1))


async def test_set_time_fires_a_due_job_and_returns_the_count():
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START, timezone=CHICAGO) as harness:
        count = await harness.set_time(ZonedDateTime(2026, 4, 7, 7, 0, 1, tz=CHICAGO))

        assert count == 1
        harness.api_recorder.assert_called("call_service", entity_id="cover.blinds")


async def test_set_time_jump_fires_a_repeating_job_once():
    """A jump past many periods fires each due job once, as production does after a stall."""
    async with AppTestHarness(EveryMinuteApp, config={"instance_name": "tick"}, start=START) as harness:
        count = await harness.set_time(START.add(hours=1))

        assert count == 1
        assert harness.app.fired_count == 1


async def test_advance_time_steps_through_each_due_time():
    """Advancing one hour over a 60 s job fires it 60 times: advance_time stops at each due time."""
    async with AppTestHarness(EveryMinuteApp, config={"instance_name": "tick"}, start=START) as harness:
        count = await harness.advance_time(hours=1)

        assert count == 60
        assert harness.app.fired_count == 60
        assert date_utils.now() == START.to_tz(date_utils.active_tz()).add(hours=1)


async def test_advance_time_moves_the_clock_by_hours_and_minutes():
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        await harness.advance_time(hours=1, minutes=30)

        assert date_utils.now().to_instant() == START.add(hours=1, minutes=30)


async def test_zero_advance_returns_zero_with_nothing_due():
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        assert await harness.advance_time() == 0


async def test_advance_waits_for_chained_work_due_now():
    """A job that schedules another job due at the current time is waited for in the same advance."""

    class ChainApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            self.ran: list[str] = []
            await self.scheduler.run_in(self.first, 10, name="first")

        async def first(self) -> None:
            self.ran.append("first")
            await self.scheduler.run_once(self.second, at=self.now(), name="second")

        async def second(self) -> None:
            self.ran.append("second")

    async with AppTestHarness(ChainApp, config={"instance_name": "chain"}, start=START) as harness:
        count = await harness.advance_time(seconds=10)

        assert harness.app.ran == ["first", "second"]
        assert count == 2


async def test_firing_count_is_consistent_when_another_job_registers():
    """serve() is the only consumer of the heap, so the count includes a job it fires after a kick.

    Registering a second job kicks serve(); the due job it then fires must still be counted.
    """
    async with AppTestHarness(DueInAMinuteApp, config={"instance_name": "probe"}, start=START) as harness:
        await harness.app.scheduler.run_in(harness.app.task, 3600, name="other")
        count = await harness.advance_time(seconds=120)

        assert count == 1
        assert harness.app.fired_count == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seconds", math.nan),
        ("seconds", math.inf),
        ("minutes", -math.inf),
    ],
)
async def test_advance_time_rejects_non_finite_values(field: str, value: float):
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        with pytest.raises(ValueError, match=rf"{field} must be finite"):
            await harness.advance_time(**{field: value})


async def test_advance_time_rejects_negative_total_duration():
    """advance_time is forward-only even when multiple units are combined."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        with pytest.raises(ValueError, match="total duration must be non-negative"):
            await harness.advance_time(minutes=1, seconds=-61)


async def test_advance_time_rejects_overflowed_total_duration():
    """Individually finite units cannot overflow into an infinite total delta."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START) as harness:
        with pytest.raises(ValueError, match="total duration must be finite"):
            await harness.advance_time(hours=1e308)


async def test_a_job_due_only_on_the_wall_clock_does_not_run_during_teardown():
    """The clock stays frozen through teardown, so a job due only on the wall clock never runs (#4677)."""
    ran: list[str] = []
    now_during_shutdown: list[ZonedDateTime] = []

    class PendingJobApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            now_during_shutdown.append(date_utils.now())

        async def verify(self) -> None:
            ran.append("verify")

    past = Instant.from_utc(2026, 1, 1, 12, 0)
    async with AppTestHarness(PendingJobApp, config={"instance_name": "pending_job"}, start=past) as harness:
        # Due 90 s after the start, which is long past on the wall clock.
        await harness.app.scheduler.run_in(harness.app.verify, 90, name="verify")

    assert [moment.to_instant() for moment in now_during_shutdown] == [past]
    assert ran == []


async def test_now_raises_after_the_harness_exits():
    """Outside any instance, the current time has no owner."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START):
        pass

    with pytest.raises(HassetteNotInitializedError):
        date_utils.now()


async def test_once_resolves_against_the_registration_time():
    """A Once built outside any instance resolves its day when the job is scheduled, not when built."""
    trigger = Once(at="05:00")
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim"}, start=START, timezone=CHICAGO) as harness:
        job = await harness.app.scheduler.schedule(harness.app.daily_task, trigger, name="once")

        # START is 01:00 in Chicago, so 05:00 is later the same day.
        assert job.next_run == ZonedDateTime(2026, 4, 7, 5, 0, tz=CHICAGO)


async def test_concurrent_harnesses_each_see_their_own_clock():
    """Each harness resolves its own instance's clock (#1342)."""
    other_start = Instant.from_utc(2030, 1, 1, 0, 0)
    seen: dict[str, Instant] = {}

    async def run(name: str, start: Instant) -> None:
        async with AppTestHarness(SimTestApp, config={"instance_name": name}, start=start):
            await asyncio.sleep(0)
            seen[name] = date_utils.now().to_instant()

    await asyncio.gather(run("a", START), run("b", other_start))

    assert seen == {"a": START, "b": other_start}


async def test_advancing_a_system_clock_raises(tmp_path):
    """A harness on wall time can't be advanced."""
    async with HassetteHarness(make_test_config(data_dir=tmp_path), clock=Clock()).with_scheduler() as harness:
        with pytest.raises(TypeError, match="ManualClock"):
            await harness.advance_time(seconds=1)


async def test_hassette_harness_defaults_to_a_frozen_manual_clock(tmp_path):
    async with HassetteHarness(make_test_config(data_dir=tmp_path)) as harness:
        assert isinstance(harness.clock, ManualClock)
        assert harness.hassette.clock is harness.clock


# In 2026, Chicago springs forward on 2026-03-08 at 02:00 -> 03:00 and falls back on 2026-11-01 at 02:00 -> 01:00.
SPRING_FORWARD_START = ZonedDateTime(2026, 3, 8, 1, 0, tz=CHICAGO)
FALL_BACK_START = ZonedDateTime(2026, 11, 1, 0, 0, tz=CHICAGO)

DailyInTheGapApp = make_probe_app(lambda app: app.scheduler.run_daily(app.task, at="02:30", name="gap"))
DailyInTheFoldApp = make_probe_app(lambda app: app.scheduler.run_daily(app.task, at="01:30", name="fold"))
HourlyApp = make_probe_app(lambda app: app.scheduler.run_every(app.task, hours=1, name="hourly"))


def iso(moments: list[ZonedDateTime]) -> list[str]:
    """Format fire times with their offsets, so a comparison checks the wall time and the offset."""
    return [moment.format_iso() for moment in moments]


async def test_advance_across_spring_forward_fires_a_gap_time_once_after_the_gap():
    """A daily 02:30 job on the spring-forward day fires once, at 03:30 CDT, as the trigger resolves it."""
    async with AppTestHarness(
        DailyInTheGapApp, config={"instance_name": "gap"}, start=SPRING_FORWARD_START, timezone=CHICAGO
    ) as harness:
        await harness.advance_time(hours=3)

        assert iso(harness.app.fired_at) == ["2026-03-08T03:30:00-05:00[America/Chicago]"]


async def test_advance_the_day_after_spring_forward_returns_to_the_normal_wall_time():
    """Rescheduling from the shifted fire lands on 02:30 CDT the next day, not 03:30."""
    async with AppTestHarness(
        DailyInTheGapApp, config={"instance_name": "gap"}, start=SPRING_FORWARD_START, timezone=CHICAGO
    ) as harness:
        await harness.advance_time(hours=3)
        await harness.advance_time(hours=24)

        assert iso(harness.app.fired_at) == [
            "2026-03-08T03:30:00-05:00[America/Chicago]",
            "2026-03-09T02:30:00-05:00[America/Chicago]",
        ]


async def test_advance_across_fall_back_fires_a_fold_time_once_after_the_transition():
    """A daily 01:30 job on the fall-back day fires once, at the post-transition 01:30 CST, not once per 01:30."""
    async with AppTestHarness(
        DailyInTheFoldApp, config={"instance_name": "fold"}, start=FALL_BACK_START, timezone=CHICAGO
    ) as harness:
        await harness.advance_time(hours=4)

        assert iso(harness.app.fired_at) == ["2026-11-01T01:30:00-06:00[America/Chicago]"]


async def test_advance_across_fall_back_fires_an_interval_job_once_per_elapsed_hour():
    """The repeated 01:00 wall-clock hour neither adds nor drops an hourly fire."""
    async with AppTestHarness(
        HourlyApp, config={"instance_name": "hourly"}, start=FALL_BACK_START, timezone=CHICAGO
    ) as harness:
        await harness.advance_time(hours=4)

        assert iso(harness.app.fired_at) == [
            "2026-11-01T01:00:00-05:00[America/Chicago]",
            "2026-11-01T01:00:00-06:00[America/Chicago]",
            "2026-11-01T02:00:00-06:00[America/Chicago]",
            "2026-11-01T03:00:00-06:00[America/Chicago]",
        ]


async def test_set_time_past_the_spring_forward_gap_fires_a_due_gap_time_job_once():
    """Jumping past the gap fires the 02:30 job once and reschedules it to 02:30 CDT the next day."""
    async with AppTestHarness(
        DailyInTheGapApp, config={"instance_name": "gap"}, start=SPRING_FORWARD_START, timezone=CHICAGO
    ) as harness:
        count = await harness.set_time(ZonedDateTime(2026, 3, 8, 4, 0, tz=CHICAGO))

        jobs = await harness.require_harness().scheduler_service.get_all_jobs()
        gap = next(j for j in jobs if j.name == "gap")

        assert count == 1
        assert iso(harness.app.fired_at) == ["2026-03-08T04:00:00-05:00[America/Chicago]"]
        assert gap.next_run is not None
        assert gap.next_run.format_iso() == "2026-03-09T02:30:00-05:00[America/Chicago]"
