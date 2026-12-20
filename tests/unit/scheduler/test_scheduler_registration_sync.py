"""Scheduler scheduling methods register synchronously.

Covers:
    - Every scheduling method returns its Job directly, with db_id set and no warning
    - Job.source_location populated (add_job backfill)
    - add_job("not-a-job") raises TypeError at call time
"""

import warnings

import pytest

from hassette.clock import Clock
from hassette.scheduler.classes import Job
from hassette.scheduler.triggers import Every
from tests.support.helpers import noop

from .conftest import make_scheduler

_SCHEDULING_METHOD_CALLS = [
    pytest.param(
        lambda s: s.add_job(Job(owner_id="o", next_run=Clock().now(), job=noop, name="t")),
        id="add_job",
    ),
    pytest.param(lambda s: s.schedule(noop, Every(hours=1), name="t"), id="schedule"),
    pytest.param(lambda s: s.run_in(noop, 30, name="t"), id="run_in"),
    pytest.param(lambda s: s.run_every(noop, minutes=5, name="t"), id="run_every"),
    pytest.param(lambda s: s.run_daily(noop, at="08:00", name="t"), id="run_daily"),
    pytest.param(lambda s: s.run_cron(noop, "0 9 * * 1-5", name="t"), id="run_cron"),
    pytest.param(lambda s: s.run_once(noop, at="23:59", name="t"), id="run_once"),
    pytest.param(lambda s: s.run_minutely(noop, minutes=5, name="t"), id="run_minutely"),
    pytest.param(lambda s: s.run_hourly(noop, hours=2, name="t"), id="run_hourly"),
]


@pytest.mark.parametrize("call", _SCHEDULING_METHOD_CALLS)
def test_registration_returns_scheduled_job(call) -> None:
    """Every scheduling method returns a Job with db_id set, with no warning."""
    scheduler = make_scheduler()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        job = call(scheduler)
    assert isinstance(job, Job)
    assert isinstance(job.db_id, int)


# Source threading — Job.source_location is non-empty via add_job backfill


def test_source_location_backfilled_via_schedule() -> None:
    """Source location captured in add_job is backfilled onto Job via schedule()."""
    scheduler = make_scheduler()
    job = scheduler.schedule(noop, Every(hours=1), name="src_schedule")
    assert job.source_location, (
        "Job.source_location must be non-empty — add_job backfills it from the captured source_location."
    )
    assert ":" in job.source_location, f"source_location should be 'file:lineno', got {job.source_location!r}"


def test_source_location_backfilled_via_run_in() -> None:
    """Source location captured in add_job is backfilled onto Job via run_in() two-hop chain."""
    scheduler = make_scheduler()
    job = scheduler.run_in(noop, 30, name="src_run_in")
    assert job.source_location, "source_location must be non-empty"
    assert ":" in job.source_location, f"source_location should be 'file:lineno', got {job.source_location!r}"


def test_source_location_preserved_when_already_set() -> None:
    """add_job backfill does NOT overwrite source_location already set on the job."""
    scheduler = make_scheduler()
    pre_set = "custom_file.py:42"
    job = Job(
        owner_id="test_owner",
        next_run=Clock().now(),
        job=noop,
        name="src_preserve",
        source_location=pre_set,
        registration_source="custom_source",
    )
    result = scheduler.add_job(job)
    assert result.source_location == pre_set, (
        f"add_job must not overwrite a pre-set source_location, got {result.source_location!r}"
    )


# TypeError on add_job("not-a-job") — synchronous, at call time


def test_add_job_wrong_type_raises_typeerror_synchronously() -> None:
    """add_job('not-a-job') raises TypeError at call time."""
    scheduler = make_scheduler()
    with pytest.raises(TypeError, match="Expected Job"):
        scheduler.add_job("not-a-job")  # pyright: ignore[reportArgumentType]
