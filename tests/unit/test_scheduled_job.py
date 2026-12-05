"""Tests for Job dataclass — group, jitter, trigger_id matching."""

import pytest
from hassette_wire import ScheduleStatus
from whenever import ZonedDateTime

import hassette.utils.date_utils as date_utils
from hassette.scheduler.triggers import Every
from tests.support.factories import make_scheduled_job
from tests.support.helpers import noop


class TestMatchesTriggerID:
    def test_matches_same_trigger_id(self) -> None:
        """Two jobs with Every(hours=1) triggers match regardless of object identity."""
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1))
        job2 = make_scheduled_job(job=noop, trigger=Every(hours=1))
        # These are different object instances, but same trigger_id
        assert job1.trigger is not job2.trigger
        assert job1.matches(job2)

    def test_matches_different_trigger_id(self) -> None:
        """Every(hours=1) vs Every(hours=2) do not match."""
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1))
        job2 = make_scheduled_job(job=noop, trigger=Every(hours=2))
        assert not job1.matches(job2)

    def test_diff_fields_reports_changed_every_start(self) -> None:
        """Every(hours=1) with different start anchors reports a changed trigger."""
        start = ZonedDateTime(2025, 8, 18, 0, 0, 0, tz="America/Chicago")
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1, start=start))
        job2 = make_scheduled_job(job=noop, trigger=Every(hours=1, start=start.add(minutes=15)))
        assert job1.diff_fields(job2) == ["trigger"]

    def test_matches_different_group(self) -> None:
        """Same callable, same trigger, but different group → no match."""
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1), group="morning")
        job2 = make_scheduled_job(job=noop, trigger=Every(hours=1), group="evening")
        assert not job1.matches(job2)

    def test_matches_same_group(self) -> None:
        """Same callable, same trigger, same group → match."""
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1), group="morning")
        job2 = make_scheduled_job(job=noop, trigger=Every(hours=1), group="morning")
        assert job1.matches(job2)

    def test_matches_no_trigger(self) -> None:
        """Two jobs with trigger=None compare by trigger identity (both None → match)."""
        job1 = make_scheduled_job(job=noop, trigger=None)
        job2 = make_scheduled_job(job=noop, trigger=None)
        assert job1.matches(job2)

    def test_matches_one_trigger_none_other_not(self) -> None:
        """One job with trigger, one without → no match."""
        job1 = make_scheduled_job(job=noop, trigger=Every(hours=1))
        job2 = make_scheduled_job(job=noop, trigger=None)
        assert not job1.matches(job2)


class TestNewFields:
    def test_group_field_defaults_none(self) -> None:
        """Freshly constructed job has group=None."""
        job = make_scheduled_job()
        assert job.group is None

    def test_jitter_field_defaults_none(self) -> None:
        """Freshly constructed job has jitter=None."""
        job = make_scheduled_job()
        assert job.jitter is None

    def test_no_repeat_field(self) -> None:
        """Job must not have a repeat attribute at runtime."""
        job = make_scheduled_job()
        assert not hasattr(job, "repeat")


class TestSetNextRun:
    def test_set_next_run_sort_index(self) -> None:
        """set_next_run() updates sort_index: (timestamp_nanos, id(self))."""
        job = make_scheduled_job()
        new_time = ZonedDateTime(2030, 1, 1, 12, 0, tz="UTC")
        job.set_next_run(new_time)
        assert job.next_run == new_time.round("second")
        # sort_index tiebreaker is id(self), not job_id
        assert job.sort_index == (new_time.round("second").timestamp(unit="nanosecond"), id(job))


class TestFireAt:
    def test_fire_at_defaults_to_next_run_without_jitter(self) -> None:
        """Without jitter, fire_at == next_run exactly."""
        job = make_scheduled_job()
        assert job.fire_at == job.next_run

    def test_fire_at_equals_next_run_after_set_next_run(self) -> None:
        """set_next_run() updates both next_run and fire_at when no jitter."""
        job = make_scheduled_job()
        new_time = ZonedDateTime(2030, 1, 1, 12, 0, tz="UTC")
        job.set_next_run(new_time)
        assert job.fire_at == job.next_run


# mark_registered() coverage lives in tests/unit/scheduler/test_scheduled_job_mark_registered.py.


class TestUnscheduledJobComparison:
    """A never-scheduled Job carries a placeholder ``sort_index`` so ordering never raises.

    ``sort_index`` is ``init=False`` with no default, so before this it was simply unset on a
    WAITING/COMPLETED/MANUAL job and any ``==``/``<``/``in`` against one raised AttributeError.
    """

    @pytest.mark.parametrize("status", [ScheduleStatus.WAITING, ScheduleStatus.COMPLETED, ScheduleStatus.MANUAL])
    def test_comparison_does_not_raise(self, status: ScheduleStatus) -> None:
        job = make_scheduled_job(job=noop, schedule_status=status)
        other = make_scheduled_job(job=noop, schedule_status=status)

        assert job == job
        assert job != other
        assert (job < other) is not (other < job)
        assert job in [job, other]

    def test_distinct_unscheduled_jobs_are_unequal(self) -> None:
        """The id(self) tiebreaker is preserved, keeping __hash__'s documented contract true."""
        jobs = [make_scheduled_job(job=noop, schedule_status=ScheduleStatus.WAITING) for _ in range(3)]

        assert len({job.sort_index for job in jobs}) == 3
        assert len(set(jobs)) == 3

    def test_scheduled_job_keeps_real_ordering_key(self) -> None:
        """A SCHEDULED job still sorts by next_run, not by the placeholder."""
        earlier = make_scheduled_job(job=noop, next_run=date_utils.now())
        later = make_scheduled_job(job=noop, next_run=date_utils.now().add(hours=1))
        unscheduled = make_scheduled_job(job=noop, schedule_status=ScheduleStatus.WAITING)

        assert earlier < later
        assert later < unscheduled
