"""Integration tests for AppTestHarness time control.

Tests freeze_time, advance_time, trigger_due_jobs, and the _TestClock internals.
"""

import math
from contextlib import AsyncExitStack
from unittest.mock import Mock

import pytest
from whenever import SYSTEM_TZ, Instant, ZonedDateTime

import hassette.testing._time_control as time_control
import hassette.utils.date_utils as date_utils
from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness
from hassette.testing._time_control import TimeControlMixin


async def daily_job_run_at(harness: AppTestHarness) -> ZonedDateTime:
    """Return the next run time of the `daily` job SimTestApp registers on initialize."""
    scheduler_service = harness.require_harness().hassette._scheduler_service
    assert scheduler_service is not None
    jobs = await scheduler_service._job_queue.get_all()
    daily_job = next((j for j in jobs if j.name == "daily"), None)
    assert daily_job is not None, "daily job not found"
    assert daily_job.next_run is not None
    return daily_job.next_run


class SimConfig(AppConfig):
    """Minimal AppConfig for simulation tests."""


class SimTestApp(App[SimConfig]):
    """Test app with handler and scheduler job."""

    handler_call_count: int
    service_calls: list[tuple[str, str, dict]]

    async def on_initialize(self) -> None:
        self.handler_call_count = 0
        self.service_calls = []
        await self.bus.on_state_change("sensor.temp", handler=self.on_temp, name="sim_temp")
        await self.scheduler.run_daily(self.daily_task, at="07:00", name="daily")

    async def on_temp(self, event: RawStateChangeEvent) -> None:
        await self.api.turn_on("light.alert")
        self.handler_call_count += 1

    async def daily_task(self) -> None:
        await self.api.call_service("cover", "open_cover", entity_id="cover.blinds")
        self.service_calls.append(("cover", "open_cover", {"entity_id": "cover.blinds"}))


def make_time_control_host() -> tuple[TimeControlMixin, AsyncExitStack]:
    """A standalone TimeControlMixin host whose exit stack releases the clock, as AppTestHarness._setup does."""
    control = TimeControlMixin()
    exit_stack = AsyncExitStack()
    exit_stack.callback(control._release_freeze_time)
    control._exit_stack = exit_stack
    return control, exit_stack


async def test_freeze_time_patches_now():
    """freeze_time patches hassette's now() to return the frozen time."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        result = date_utils.now()
        expected = frozen.to_tz(SYSTEM_TZ)
        assert result == expected, f"Expected {expected}, got {result}"


async def test_freeze_time_idempotent():
    """freeze_time can be called multiple times; second call replaces the first."""
    frozen1 = Instant.from_utc(2026, 4, 7, 6, 0)
    frozen2 = Instant.from_utc(2026, 4, 7, 8, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen1)
        harness.freeze_time(frozen2)
        result = date_utils.now()
        expected = frozen2.to_tz(SYSTEM_TZ)
        assert result == expected


async def test_a_job_due_only_on_the_wall_clock_does_not_run_during_teardown():
    """Teardown keeps the clock frozen until the app has stopped, so releasing it can't make a job due (#4677)."""
    frozen = Instant.from_utc(2026, 1, 1, 12, 0)
    ran: list[str] = []
    now_during_shutdown: list[ZonedDateTime] = []

    class PendingJobApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            now_during_shutdown.append(date_utils.now())

        async def verify(self) -> None:
            ran.append("verify")

    async with AppTestHarness(PendingJobApp, config={"instance_name": "pending_job"}) as harness:
        harness.freeze_time(frozen)
        # Due 90 s after the frozen time, which is long past on the wall clock.
        await harness.app.scheduler.run_in(harness.app.verify, 90, name="verify")

    # The direct check: whether the job runs also depends on when the scheduler notices the clock moved.
    assert now_during_shutdown == [frozen.to_tz(SYSTEM_TZ)]
    assert ran == []


async def test_advance_time_without_freeze_raises():
    """advance_time raises RuntimeError if freeze_time has not been called."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        with pytest.raises(RuntimeError, match="freeze_time"):
            harness.advance_time(seconds=60)


async def test_advance_time_moves_clock():
    """After freeze_time + advance_time, now() returns the advanced time."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        harness.advance_time(seconds=60)
        result = date_utils.now()
        expected = frozen.to_tz(SYSTEM_TZ).add(seconds=60)
        assert result == expected


async def test_advance_time_hours_and_minutes():
    """advance_time accepts hours and minutes parameters."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        harness.advance_time(hours=1, minutes=30)
        result = date_utils.now()
        expected = frozen.to_tz(SYSTEM_TZ).add(hours=1, minutes=30)
        assert result == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seconds", math.nan),
        ("seconds", math.inf),
        ("minutes", -math.inf),
    ],
)
async def test_advance_time_rejects_non_finite_values(field: str, value: float):
    """advance_time rejects values that cannot produce a finite clock delta."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        with pytest.raises(ValueError, match=rf"{field} must be finite"):
            harness.advance_time(**{field: value})


async def test_advance_time_rejects_negative_total_duration():
    """advance_time is forward-only even when multiple units are combined."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        with pytest.raises(ValueError, match="total duration must be non-negative"):
            harness.advance_time(minutes=1, seconds=-61)


async def test_advance_time_rejects_overflowed_total_duration():
    """Individually finite units cannot overflow into an infinite total delta."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        with pytest.raises(ValueError, match="total duration must be finite"):
            harness.advance_time(hours=1e308)


async def test_freeze_time_fails_closed_and_releases_lock(monkeypatch: pytest.MonkeyPatch):
    """A missing patch target fails without poisoning later freeze attempts."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        monkeypatch.setattr(harness, "_NOW_PATCH_TARGETS", ("hassette.utils.date_utils.missing_now",))
        with pytest.raises(AttributeError, match=r"hassette\.utils\.date_utils\.missing_now"):
            harness.freeze_time(frozen)

        monkeypatch.setattr(harness, "_NOW_PATCH_TARGETS", ("hassette.utils.date_utils.now",))
        harness.freeze_time(frozen)
        assert date_utils.now() == frozen.to_tz(SYSTEM_TZ)


async def test_freeze_time_cleans_up_started_patchers_when_start_raises(monkeypatch: pytest.MonkeyPatch):
    """A non-AttributeError while starting patchers fully cleans up freeze state."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    started_patcher = Mock()
    failing_patcher = Mock()
    start_error = RuntimeError("patcher start failed")
    failing_patcher.start.side_effect = start_error
    monkeypatch.setattr(time_control, "patch", Mock(side_effect=[started_patcher, failing_patcher]))

    control, exit_stack = make_time_control_host()
    monkeypatch.setattr(control, "_NOW_PATCH_TARGETS", ("first.target", "second.target"))

    try:
        with pytest.raises(RuntimeError) as exc_info:
            control.freeze_time(frozen)

        assert exc_info.value is start_error
        started_patcher.start.assert_called_once_with()
        failing_patcher.start.assert_called_once_with()
        started_patcher.stop.assert_called_once_with()
        failing_patcher.stop.assert_not_called()
        assert control._test_clock is None
        assert control._time_patcher is None
        assert not control._freeze_time_lock_held
        assert not time_control.FREEZE_TIME_LOCK.locked()
    finally:
        await exit_stack.aclose()


async def test_failed_freeze_cleanup_cannot_release_another_owner(monkeypatch: pytest.MonkeyPatch):
    """A stale exit callback cannot unlock a later harness's active patch."""
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)
    first, first_stack = make_time_control_host()
    second, second_stack = make_time_control_host()
    third, third_stack = make_time_control_host()
    monkeypatch.setattr(first, "_NOW_PATCH_TARGETS", ("hassette.utils.date_utils.missing_now",))

    try:
        with pytest.raises(AttributeError):
            first.freeze_time(frozen)

        second.freeze_time(frozen)
        await first_stack.aclose()

        with pytest.raises(RuntimeError, match="freeze_time is already held"):
            third.freeze_time(frozen)
    finally:
        await third_stack.aclose()
        await second_stack.aclose()
        await first_stack.aclose()


async def test_trigger_due_jobs_fires_scheduled():
    """Freeze at 6:00, advance to 7:00, trigger — daily job fires."""
    # The app registers run_daily at 7:00 during on_initialize.
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        job_run_at = await daily_job_run_at(harness)

        # Freeze time to 1 second after the job's scheduled run time
        # Advance by setting frozen time to just after job's run time
        # Use the job's ZonedDateTime directly as a ZonedDateTime
        harness.freeze_time(job_run_at.add(seconds=1))

        count = await harness.trigger_due_jobs()
        assert count == 1
        # call_service records domain+service as args, entity_id as kwargs
        harness.api_recorder.assert_called("call_service", entity_id="cover.blinds")


async def test_trigger_due_jobs_returns_count():
    """trigger_due_jobs returns the number of jobs fired."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        daily_run_at = await daily_job_run_at(harness)

        harness.freeze_time(daily_run_at.add(seconds=1))
        count = await harness.trigger_due_jobs()
        assert count == 1


async def test_trigger_due_jobs_snapshot_prevents_infinite_loop():
    """trigger_due_jobs fires a repeating job exactly once per call, not infinitely."""
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        daily_run_at = await daily_job_run_at(harness)

        # Freeze time far in the future so the rescheduled job would also be due
        harness.freeze_time(daily_run_at.add(hours=48))

        count = await harness.trigger_due_jobs()
        # Should fire exactly 1 job (snapshot-based), not loop infinitely
        assert count == 1


async def test_trigger_due_jobs_no_due_jobs_returns_zero():
    """trigger_due_jobs returns 0 when no jobs are due at the frozen time."""
    frozen_past = Instant.from_utc(2000, 1, 1, 0, 0)  # very far in the past
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen_past)
        count = await harness.trigger_due_jobs()
        assert count == 0


async def test_freeze_time_cleanup_on_exit():
    """After exiting AppTestHarness, now() returns real time (not frozen)."""
    frozen = Instant.from_utc(2000, 1, 1, 0, 0)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(frozen)
        assert date_utils.now() == frozen.to_tz(SYSTEM_TZ)

    # After exit, now() returns real time (not the frozen 2000-01-01)
    real_now = date_utils.now()
    frozen_time = frozen.to_tz(SYSTEM_TZ)
    assert real_now != frozen_time, f"now() is still returning frozen time after harness exit: {real_now}"


async def test_freeze_time_accepts_zoned_datetime():
    """freeze_time accepts a ZonedDateTime directly (not just Instant)."""
    zdt = ZonedDateTime(2026, 4, 7, 6, 0, tz=SYSTEM_TZ)
    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness:
        harness.freeze_time(zdt)
        result = date_utils.now()
        assert result == zdt


class SimTestApp2(App[SimConfig]):
    """Second test app class — avoids per-class lock contention with SimTestApp."""

    async def on_initialize(self) -> None:
        pass


async def test_freeze_time_concurrent_lock_raises():
    """A second harness calling freeze_time while the first holds the lock raises RuntimeError.

    Uses a behavioral test: attempt a second freeze_time() inside an active freeze context
    and assert it raises RuntimeError. This verifies the lock is held without inspecting
    internal lock state directly.
    """
    frozen = Instant.from_utc(2026, 4, 7, 6, 0)

    async with AppTestHarness(SimTestApp, config={"instance_name": "sim_test_app"}) as harness1:
        harness1.freeze_time(frozen)

        # Use a different App class to avoid per-class asyncio.Lock deadlock.
        # Attempting a second freeze_time() while the first is active must raise RuntimeError
        # because the global lock is held.
        async with AppTestHarness(SimTestApp2, config={"instance_name": "sim_test_app2"}) as harness2:
            with pytest.raises(RuntimeError, match="freeze_time is already held"):
                harness2.freeze_time(frozen)
