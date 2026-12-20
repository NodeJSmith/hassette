"""Tests for Scheduler job name uniqueness validation."""

from typing import TYPE_CHECKING, cast

import pytest

from hassette.exceptions import SchedulerNameRequiredError
from hassette.scheduler.triggers import After, Every, Once
from hassette.types.types import IfExistsPolicy
from tests.support.factories import make_scheduled_job, make_scheduler
from tests.support.helpers import noop

if TYPE_CHECKING:
    from unittest.mock import Mock


class TestJobNameUniqueness:
    async def test_duplicate_name_raises(self) -> None:
        scheduler = make_scheduler()
        scheduler.add_job(make_scheduled_job(name="daily_backup"))

        with pytest.raises(ValueError, match="daily_backup"):
            scheduler.add_job(make_scheduled_job(name="daily_backup"))

    async def test_different_names_ok(self) -> None:
        scheduler = make_scheduler()
        scheduler.add_job(make_scheduled_job(name="job_a"))
        scheduler.add_job(make_scheduled_job(name="job_b"))

        assert set(scheduler._jobs_by_name) == {"job_a", "job_b"}

    async def test_removal_allows_reuse(self) -> None:
        scheduler = make_scheduler()
        job = make_scheduled_job(name="ephemeral")
        scheduler.add_job(job)
        assert "ephemeral" in scheduler._jobs_by_name

        # Simulate callback-based removal (as fired by scheduler_service.dequeue_job)
        scheduler._on_job_removed(job)
        assert "ephemeral" not in scheduler._jobs_by_name

        # Re-adding with the same name should now succeed
        scheduler.add_job(make_scheduled_job(name="ephemeral"))
        assert "ephemeral" in scheduler._jobs_by_name

    async def test_remove_all_clears_names(self) -> None:
        scheduler = make_scheduler()
        scheduler.add_job(make_scheduled_job(name="a"))
        scheduler.add_job(make_scheduled_job(name="b"))
        assert set(scheduler._jobs_by_name) == {"a", "b"}

        scheduler.remove_all_jobs()
        assert scheduler._jobs_by_name == {}


class TestIfExistsSkip:
    async def test_skip_returns_existing_when_matching(self) -> None:
        """if_exists='skip' returns the existing job when everything matches."""
        scheduler = make_scheduler()
        fn = lambda: None  # noqa: E731
        job1 = make_scheduled_job(name="poll", job=fn)
        added = scheduler.add_job(job1)

        job2 = make_scheduled_job(name="poll", job=fn)
        result = scheduler.add_job(job2, if_exists="skip")

        assert result is added

    async def test_skip_raises_when_config_differs(self) -> None:
        """if_exists='skip' still raises when the name matches but config differs."""
        scheduler = make_scheduler()
        fn_a = lambda: None  # noqa: E731
        fn_b = lambda: None  # noqa: E731
        scheduler.add_job(make_scheduled_job(name="poll", job=fn_a))

        with pytest.raises(ValueError, match="poll"):
            scheduler.add_job(make_scheduled_job(name="poll", job=fn_b), if_exists="skip")

    async def test_skip_checks_trigger_equality(self) -> None:
        """if_exists='skip' considers trigger type and value."""
        scheduler = make_scheduler()
        fn = lambda: None  # noqa: E731
        trigger_30s = Every(seconds=30)
        trigger_60s = Every(seconds=60)

        scheduler.add_job(make_scheduled_job(name="poll", job=fn, trigger=trigger_30s))

        # Same trigger config → skip
        same_trigger = Every(seconds=30)
        result = scheduler.add_job(make_scheduled_job(name="poll", job=fn, trigger=same_trigger), if_exists="skip")
        assert result is scheduler._jobs_by_name["poll"]

        # Different trigger config → error
        with pytest.raises(ValueError, match="poll"):
            scheduler.add_job(make_scheduled_job(name="poll", job=fn, trigger=trigger_60s), if_exists="skip")

    async def test_skip_treats_equivalent_once_spellings_as_unchanged(self) -> None:
        """Once('7:5') then Once('07:05') under one name returns the existing job."""
        scheduler = make_scheduler()
        fn = lambda: None  # noqa: E731
        scheduler.add_job(make_scheduled_job(name="wake", job=fn, trigger=Once("7:5")))

        result = scheduler.add_job(make_scheduled_job(name="wake", job=fn, trigger=Once("07:05")), if_exists="skip")
        assert result is scheduler._jobs_by_name["wake"]

    async def test_skip_raises_when_once_if_past_differs(self) -> None:
        """Same time, different if_past is a changed trigger."""
        scheduler = make_scheduler()
        fn = lambda: None  # noqa: E731
        scheduler.add_job(make_scheduled_job(name="wake", job=fn, trigger=Once("07:05")))

        with pytest.raises(ValueError, match="trigger"):
            scheduler.add_job(
                make_scheduled_job(name="wake", job=fn, trigger=Once("07:05", if_past="error")), if_exists="skip"
            )

    async def test_error_mode_always_raises_on_duplicate(self) -> None:
        """Default if_exists='error' raises even when config matches."""
        scheduler = make_scheduler()
        fn = lambda: None  # noqa: E731
        scheduler.add_job(make_scheduled_job(name="poll", job=fn))

        with pytest.raises(ValueError, match="poll"):
            scheduler.add_job(make_scheduled_job(name="poll", job=fn))


class TestIfExistsReplace:
    async def test_replace_cancels_old_and_registers_new(self) -> None:
        """if_exists='replace' cancels the existing job and registers the new one."""
        scheduler = make_scheduler(wire_removal=True)
        fn_old = lambda: None  # noqa: E731
        fn_new = lambda: None  # noqa: E731
        old_job = scheduler.add_job(make_scheduled_job(name="sensor_check", job=fn_old))

        new_job = make_scheduled_job(name="sensor_check", job=fn_new)
        result = scheduler.add_job(new_job, if_exists="replace")

        assert result is new_job
        assert scheduler._jobs_by_name["sensor_check"] is new_job
        assert old_job._dequeued is True

    async def test_replace_with_no_existing_job(self) -> None:
        """if_exists='replace' with no pre-existing job behaves like a normal add."""
        scheduler = make_scheduler(wire_removal=True)
        fn = lambda: None  # noqa: E731
        job = make_scheduled_job(name="fresh_job", job=fn)

        result = scheduler.add_job(job, if_exists="replace")

        assert result is job
        assert scheduler._jobs_by_name["fresh_job"] is job

    async def test_replace_preserves_group_membership_of_new_job(self) -> None:
        """if_exists='replace' cleans up old job's group and adds new job to its group."""
        scheduler = make_scheduler(wire_removal=True)
        fn_old = lambda: None  # noqa: E731
        fn_new = lambda: None  # noqa: E731
        old_job = make_scheduled_job(name="check", job=fn_old, group="monitors")
        scheduler.add_job(old_job)

        new_job = make_scheduled_job(name="check", job=fn_new, group="monitors")
        scheduler.add_job(new_job, if_exists="replace")

        assert new_job in scheduler._jobs_by_group["monitors"]
        assert old_job not in scheduler._jobs_by_group["monitors"]

    async def test_replace_returns_new_job_not_old(self) -> None:
        """if_exists='replace' returns the newly registered job object."""
        scheduler = make_scheduler(wire_removal=True)
        fn = lambda: None  # noqa: E731
        old_job = scheduler.add_job(make_scheduled_job(name="poller", job=fn))

        new_job = make_scheduled_job(name="poller", job=fn, trigger=Every(seconds=120))
        result = scheduler.add_job(new_job, if_exists="replace")

        assert result is new_job
        assert result is not old_job

    async def test_replace_cross_group(self) -> None:
        """if_exists='replace' moves from old group to new group correctly."""
        scheduler = make_scheduler(wire_removal=True)
        fn_old = lambda: None  # noqa: E731
        fn_new = lambda: None  # noqa: E731
        old_job = make_scheduled_job(name="check", job=fn_old, group="old_group")
        scheduler.add_job(old_job)

        new_job = make_scheduled_job(name="check", job=fn_new, group="new_group")
        scheduler.add_job(new_job, if_exists="replace")

        assert "old_group" not in scheduler._jobs_by_group or scheduler._jobs_by_group["old_group"] == set()
        assert new_job in scheduler._jobs_by_group["new_group"]

    @pytest.mark.parametrize("if_exists", ["error", "replace"])
    async def test_rejected_registration_changes_nothing(self, if_exists: IfExistsPolicy) -> None:
        """A registration rejected while building its record leaves the existing job live and registers nothing.

        Everything that can raise runs before the collision is resolved, so nothing needs rolling back.
        """
        scheduler = make_scheduler(wire_removal=True)
        old_job = scheduler.add_job(make_scheduled_job(name="sensor_check", group="monitors"))
        service = cast("Mock", scheduler.hassette.scheduler_service)
        service.add_job.reset_mock()
        service.build_registration.side_effect = ValueError("bad record")

        new_job = make_scheduled_job(name="sensor_check", group="monitors")
        with pytest.raises(ValueError, match="bad record"):
            scheduler.add_job(new_job, if_exists=if_exists)

        assert scheduler._jobs_by_name["sensor_check"] is old_job
        assert scheduler._jobs_by_group["monitors"] == {old_job}
        assert old_job._dequeued is False
        service.remove_for_replace.assert_not_called()
        service.add_job.assert_not_called()


class TestSchedulerNameRequired:
    """Empty ``name=""`` raises SchedulerNameRequiredError on every registration entry point."""

    async def test_schedule_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.schedule(noop, Every(hours=1), name="")

    async def test_run_in_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_in(noop, 5, name="")

    async def test_run_once_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_once(noop, at="23:59", name="")

    async def test_run_every_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_every(noop, minutes=5, name="")

    async def test_run_minutely_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_minutely(noop, minutes=5, name="")

    async def test_run_hourly_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_hourly(noop, hours=1, name="")

    async def test_run_daily_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_daily(noop, at="07:00", name="")

    async def test_run_cron_empty_name_raises(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.run_cron(noop, "0 9 * * 1-5", name="")

    async def test_add_job_empty_name_raises(self) -> None:
        """add_job() bypasses schedule() entirely, so it needs its own guard."""
        scheduler = make_scheduler()
        job = make_scheduled_job(name="")
        with pytest.raises(SchedulerNameRequiredError):
            scheduler.add_job(job)


class TestSchedulerKeywordOnlyParams:
    """name, group, jitter, timeout, and timeout_disabled are keyword-only on every method."""

    async def test_schedule_positional_name_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.schedule(noop, After(seconds=5), "positional_name")  # pyright: ignore[reportCallIssue]

    async def test_run_in_positional_name_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.run_in(noop, 5, "positional_name")  # pyright: ignore[reportCallIssue]

    async def test_run_in_positional_group_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.run_in(noop, 5, "n", "grp")  # pyright: ignore[reportCallIssue]

    async def test_run_every_positional_jitter_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.run_every(noop, 1, 0, 0, "n", None, 1.0)  # pyright: ignore[reportCallIssue]

    async def test_run_daily_positional_timeout_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.run_daily(noop, "07:00", "n", None, None, 5.0)  # pyright: ignore[reportCallIssue]

    async def test_run_hourly_positional_timeout_disabled_raises_typeerror(self) -> None:
        scheduler = make_scheduler()
        with pytest.raises(TypeError):
            scheduler.run_hourly(noop, 1, "n", None, None, None, True)  # pyright: ignore[reportCallIssue]
