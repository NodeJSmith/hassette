"""Unit tests for SchedulerService dispatch_and_log reschedule logic, jitter,
removal callbacks, and _enqueue_then_register protocol dispatch.

Tests cover:
- dispatch_and_log(): None exhaustion completes the job (stays live, not removed)
- dispatch_and_log(): exception from next_run_time() completes the job with TRIGGER_ERROR
  and still runs the current due fire
- dispatch_and_log(): recurring trigger re-enqueues job with updated next_run
- dispatch_and_log(): does not branch on job.repeat (field doesn't exist)
- Jitter: sort_index offset applied; job.next_run not mutated
- Jitter: absent when job.jitter is None
- Removal callbacks: NOT invoked on completion (None exhaustion or trigger error) —
  completion is not removal; the job stays registered and submit-capable
- Removal callbacks: NOT invoked when job is successfully rescheduled
- _enqueue_then_register: uses trigger protocol methods; no isinstance dispatch
"""

import asyncio
import inspect
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fair_async_rlock import FairAsyncRLock
from hassette_wire import ScheduleStatus, ScheduleStatusReason
from whenever import ZonedDateTime

import hassette.core.scheduler_service as hassette_svc_module
import hassette.utils.date_utils as date_utils
from hassette.core.scheduler_service import SchedulerService
from hassette.scheduler.classes import Job
from hassette.scheduler.job_queue import HeapQueue, _ScheduledJobQueue
from hassette.scheduler.triggers import WAITING, Every, _WaitingSentinel
from tests.support.factories import make_scheduled_job

from .conftest import make_scheduler_service

CLEARED_TIMING = {"next_run": None, "fire_at": None, "jitter": None}


def make_interval_trigger(*, next_returns=None, next_raises=None):
    """Create a mock trigger."""
    trig = MagicMock()
    trig.trigger_db_type.return_value = "interval"
    trig.trigger_label.return_value = "every"
    trig.trigger_detail.return_value = "3600s"
    trig.trigger_id.return_value = "every:3600"
    if next_raises is not None:
        trig.next_run_time.side_effect = next_raises
    else:
        trig.next_run_time.return_value = next_returns
    return trig


async def dispatch_with_trigger(
    svc: SchedulerService,
    *,
    next_returns: ZonedDateTime | _WaitingSentinel | None = None,
    next_raises: BaseException | None = None,
    **job_kwargs: Any,
) -> tuple[MagicMock, Job]:
    """Build an interval trigger + job on `svc`, mock run_job_with_guard, and dispatch it.

    Shared setup for dispatch_and_log() tests that only differ in what the trigger's
    next_run_time() returns/raises and (sometimes) the job's db_id. Returns (trigger_mock, job)
    so callers can assert on next_run_time()/run_job_with_guard call counts or resulting job
    state, whichever the test needs.
    """
    trig = make_interval_trigger(next_returns=next_returns, next_raises=next_raises)
    job = make_scheduled_job(trigger=trig, **job_kwargs)
    svc.run_job_with_guard = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

    await svc.dispatch_and_log(job)

    return trig, job


class TestRescheduleNoneRemovesJob:
    async def test_reschedule_none_completes_job(self) -> None:
        """next_run_time() returning None completes the job and is not re-enqueued. Heap
        removal is still attempted defensively (a no-op here since the job was already
        popped before dispatch) in case dispatch_and_log was invoked on a still heap-resident
        job — see tests/integration/test_scheduler.py's tests that force early dispatch via a
        direct dispatch_and_log() call (e.g. test_one_shot_job_skip_records_and_completes) for
        that real heap-resident scenario.
        """
        svc = make_scheduler_service()
        trig = make_interval_trigger(next_returns=None)
        job = make_scheduled_job(trigger=trig)
        svc.run_job_with_guard = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

        # reset call counts after construction
        cast("MagicMock", svc._job_queue).add.reset_mock()

        await svc.dispatch_and_log(job)

        cast("MagicMock", svc._job_queue).remove_job.assert_called_once_with(job)
        cast("MagicMock", svc._job_queue).add.assert_not_called()
        assert job.schedule_status is ScheduleStatus.COMPLETED
        assert job.schedule_status_reason is None
        assert job.next_run is None
        assert job.fire_at is None

    async def test_reschedule_exhausted_job_via_none_trigger(self) -> None:
        """Exhausted job (trigger returns None) completes and stays live."""
        svc = make_scheduler_service()
        trig, job = await dispatch_with_trigger(svc, next_returns=None)

        assert job.schedule_status is ScheduleStatus.COMPLETED
        trig.next_run_time.assert_called_once()
        # The current due fire still runs even though the job completed.
        cast("AsyncMock", svc.run_job_with_guard).assert_called_once()


class TestRescheduleExceptionRemovesJob:
    async def test_reschedule_exception_completes_job_with_trigger_error_and_reports(self) -> None:
        """next_run_time() raising completes the job with TRIGGER_ERROR, reports the exception with the job's
        owner and a note naming the job and trigger, and still runs the current due fire.
        """
        svc = make_scheduler_service()
        trigger_exc = RuntimeError("bad trigger")
        _trig, job = await dispatch_with_trigger(svc, next_raises=trigger_exc)

        cast("MagicMock", svc._job_queue).remove_job.assert_called_once_with(job)
        assert job.schedule_status is ScheduleStatus.COMPLETED
        assert job.schedule_status_reason is ScheduleStatusReason.TRIGGER_ERROR
        cast("AsyncMock", svc.run_job_with_guard).assert_called_once()

        report = cast("MagicMock", svc.hassette.report_failure)
        report.assert_called_once()
        assert report.call_args.args[1] is trigger_exc
        note = report.call_args.kwargs["note"]
        assert f"job {job.name!r}" in note
        assert f"db_id={job.db_id}" in note
        assert "trigger" in note

    async def test_reschedule_exception_does_not_propagate(self) -> None:
        """Exceptions from next_run_time() do NOT propagate — scheduler must not crash."""
        svc = make_scheduler_service()

        # Should not raise
        await dispatch_with_trigger(svc, next_raises=ValueError("trigger broken"))


class TestRescheduleRecurring:
    async def test_reschedule_repeat_recurring(self) -> None:
        """Recurring trigger re-enqueues job with updated next_run."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)
        trig = make_interval_trigger(next_returns=future_time)
        job = make_scheduled_job(trigger=trig)
        original_run = job.next_run
        svc.run_job_with_guard = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

        await svc.dispatch_and_log(job)

        # Job should have been re-enqueued (not removed)
        cast("MagicMock", svc._job_queue).remove_job.assert_not_called()
        cast("MagicMock", svc._job_queue).add.assert_called_once_with(job)

        # next_run should be updated
        assert job.next_run != original_run

    async def test_reschedule_no_repeat_flag_consulted(self) -> None:
        """dispatch_and_log does not reference job.repeat — the field does not exist."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)

        # dispatch must succeed without referencing job.repeat
        _trig, job = await dispatch_with_trigger(svc, next_returns=future_time)

        # Confirm that Job has no 'repeat' attribute
        assert not hasattr(job, "repeat"), "Job must not have a 'repeat' attribute"


class TestJitter:
    async def test_jitter_applied_to_sort_index_not_next_run(self) -> None:
        """After dispatch with jitter: job.next_run unchanged; sort_index timestamp > next_run timestamp."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)
        trig = make_interval_trigger(next_returns=future_time)
        job = make_scheduled_job(trigger=trig, jitter=10.0)
        svc.run_job_with_guard = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

        # Patch random.uniform to always return the max jitter
        with patch("hassette.scheduler.classes.random.uniform", return_value=10.0):
            await svc.dispatch_and_log(job)

        # next_run should be the unjittered future_time
        assert job.next_run == future_time.round("second")

        # sort_index[0] should be > job.next_run.timestamp(unit="nanosecond") due to jitter
        assert job.next_run is not None
        expected_min_nanos = job.next_run.timestamp(unit="nanosecond")
        actual_sort_nanos = job.sort_index[0]
        assert actual_sort_nanos > expected_min_nanos, (
            f"sort_index[0]={actual_sort_nanos} should be > next_run nanos={expected_min_nanos}"
        )

    async def test_jitter_not_applied_when_none(self) -> None:
        """No jitter: sort_index[0] == job.next_run.timestamp(unit="nanosecond")."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)

        _trig, job = await dispatch_with_trigger(svc, next_returns=future_time, jitter=None)

        assert job.next_run is not None
        assert job.sort_index[0] == job.next_run.timestamp(unit="nanosecond")

    async def test_fire_at_defaults_to_next_run_without_jitter(self) -> None:
        """No jitter: fire_at == next_run after dispatch."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)

        _trig, job = await dispatch_with_trigger(svc, next_returns=future_time, jitter=None)

        assert job.fire_at == job.next_run

    async def test_jitter_sets_fire_at_to_jittered_time(self) -> None:
        """With jitter=60, fire_at is set to next_run + offset; next_run is unchanged."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)
        trig = make_interval_trigger(next_returns=future_time)
        job = make_scheduled_job(trigger=trig, jitter=60.0)
        svc.run_job_with_guard = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

        with patch("hassette.scheduler.classes.random.uniform", return_value=30.0):
            await svc.dispatch_and_log(job)

        expected_next_run = future_time.round("second")
        assert job.next_run == expected_next_run
        expected_fire_at = expected_next_run.add(seconds=30)
        assert job.fire_at == expected_fire_at

    async def test_pop_due_uses_fire_at_not_next_run(self) -> None:
        """pop_due_and_peek_next dequeues based on fire_at, not next_run.

        A job with fire_at > current_time must NOT be dequeued even when next_run <= current_time.

        Uses __new__ to bypass _ScheduledJobQueue.__init__ (which requires full Resource
        wiring) — this test exercises queue pop logic in isolation, not scheduler service
        integration.
        """
        queue = _ScheduledJobQueue.__new__(_ScheduledJobQueue)
        queue._lock = FairAsyncRLock()
        queue._queue = HeapQueue()
        queue.logger = MagicMock()

        # next_run is in the past, but fire_at is in the future (jitter applied)
        base_time = date_utils.now()
        future_fire = base_time.add(seconds=60)

        job = make_scheduled_job(trigger=None, jitter=60.0)
        job.set_next_run(base_time.add(seconds=-10))  # next_run in past
        job.fire_at = future_fire  # fire_at in future

        await queue.add(job)

        # Ask for due jobs at current time — job should NOT be dequeued (fire_at > now)
        current_time = date_utils.now()
        due_jobs, next_run_time = await queue.pop_due_and_peek_next(current_time)

        assert len(due_jobs) == 0, f"Job should not fire yet (fire_at={job.fire_at} > now={current_time})"
        assert next_run_time == job.fire_at


class TestRemovalCallbacks:
    async def test_removal_callback_not_called_on_none_exhaustion(self) -> None:
        """Completion (next_run_time() returns None) is not removal — no callback fires.

        The job stays registered and submit-capable; removal callbacks are reserved for
        explicit removal (Job.remove()/Scheduler.remove_job()/owner cleanup).
        """
        svc = make_scheduler_service()

        callback = MagicMock()
        svc.register_removal_callback("owner_a", callback)

        _trig, job = await dispatch_with_trigger(svc, next_returns=None, owner_id="owner_a")

        callback.assert_not_called()
        assert job.schedule_status is ScheduleStatus.COMPLETED

    async def test_removal_callback_not_called_on_trigger_error(self) -> None:
        """Completion via trigger error is not removal — no callback fires."""
        svc = make_scheduler_service()

        callback = MagicMock()
        svc.register_removal_callback("owner_b", callback)

        _trig, job = await dispatch_with_trigger(svc, next_raises=RuntimeError("oops"), owner_id="owner_b")

        callback.assert_not_called()
        assert job.schedule_status is ScheduleStatus.COMPLETED
        assert job.schedule_status_reason is ScheduleStatusReason.TRIGGER_ERROR

    async def test_removal_callback_not_called_on_reschedule(self) -> None:
        """Callback NOT called when job is successfully rescheduled."""
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)

        callback = MagicMock()
        svc.register_removal_callback("owner_c", callback)

        await dispatch_with_trigger(svc, next_returns=future_time, owner_id="owner_c")

        callback.assert_not_called()

    async def test_removal_callback_registered_and_stored(self) -> None:
        """register_removal_callback stores callback by owner_id."""
        svc = make_scheduler_service()
        callback = MagicMock()
        svc.register_removal_callback("my_owner", callback)
        assert svc._removal_callbacks.get("my_owner") is callback


class TestEnqueueThenRegisterUsesProtocol:
    async def test_enqueue_then_register_uses_protocol(self) -> None:
        """_enqueue_then_register uses trigger_db_type(); no isinstance dispatch.

        Verifies that trigger_type in the ScheduledJobRegistration equals
        trigger.trigger_db_type() for an Every trigger (which returns "interval").
        """
        svc = make_scheduler_service()

        captured_registrations = []

        async def _fake_register_job(reg):
            captured_registrations.append(reg)
            return 42  # fake db_id

        cast("MagicMock", svc._executor).register_job = _fake_register_job

        trigger = Every(hours=1)
        now = date_utils.now()
        job = Job(
            owner_id="test",
            next_run=now,
            job=lambda: None,
            trigger=trigger,
            app_key="my_app",
        )

        await svc.add_job(job)

        assert len(captured_registrations) == 1
        reg = captured_registrations[0]
        # trigger_type must come from trigger.trigger_db_type()
        assert reg.trigger_type == "interval", f"Expected 'interval', got {reg.trigger_type!r}"
        assert reg.trigger_label == "every"
        assert reg.trigger_detail == "3600s"

    async def test_add_job_manual_persists_manual_trigger_metadata(self) -> None:
        """A manual job (trigger=None) persists trigger_type='manual', label='Manual only',
        no detail. It is also added to the live registry but never enqueued onto the heap.
        """
        svc = SchedulerService.__new__(SchedulerService)
        svc.hassette = MagicMock()
        svc._removal_callbacks = {}
        svc._jobs_by_id = {}
        svc.logger = MagicMock()
        svc._wakeup_event = asyncio.Event()

        svc._job_queue = MagicMock()
        svc._job_queue.add = AsyncMock(return_value=None)
        svc._job_queue.remove_job = AsyncMock(return_value=True)

        captured_registrations = []

        async def _fake_register_job(reg):
            captured_registrations.append(reg)
            return 99  # fake db_id

        svc._executor = MagicMock()
        svc._executor.register_job = _fake_register_job

        job = make_scheduled_job(
            trigger=None,
            next_run=None,
            schedule_status=ScheduleStatus.MANUAL,
        )

        await svc.add_job(job)

        assert len(captured_registrations) == 1
        reg = captured_registrations[0]
        assert reg.trigger_type == "manual"
        assert reg.trigger_label == "Manual only"
        assert reg.trigger_detail is None

        # Added to the live registry, independent of heap membership.
        assert job.db_id is not None
        assert svc._jobs_by_id[job.db_id] is job
        # Never touches the heap — only SCHEDULED jobs are enqueued.
        svc._job_queue.add.assert_not_called()

    async def test_enqueue_then_register_no_isinstance_import(self) -> None:
        """IntervalTrigger and CronTrigger are not imported in the scheduler_service module."""
        src = inspect.getsource(hassette_svc_module)
        # The isinstance dispatch using IntervalTrigger/CronTrigger must be gone
        assert "isinstance(trigger, IntervalTrigger)" not in src, (
            "scheduler_service.py still has isinstance(trigger, IntervalTrigger) dispatch"
        )
        assert "isinstance(trigger, CronTrigger)" not in src, (
            "scheduler_service.py still has isinstance(trigger, CronTrigger) dispatch"
        )


class TestDuplicateRemovalCallback:
    def test_re_registration_overwrites_previous_callback(self) -> None:
        """Registering a second callback for the same owner_id replaces the first.

        Hot-reload cycles orphan the old Scheduler without calling on_shutdown,
        so re-registration must silently overwrite rather than raise.
        """
        svc = make_scheduler_service()
        callback1 = MagicMock()
        callback2 = MagicMock()
        svc.register_removal_callback("owner_dup", callback1)
        svc.register_removal_callback("owner_dup", callback2)  # must not raise
        assert svc._removal_callbacks["owner_dup"] is callback2

    def test_different_owner_ids_do_not_conflict(self) -> None:
        """Two different owner_ids can each register a callback without conflict."""
        svc = make_scheduler_service()
        svc.register_removal_callback("owner_a", MagicMock())
        svc.register_removal_callback("owner_b", MagicMock())  # must not raise

    def test_deregister_allows_reregistration(self) -> None:
        """deregister_removal_callback removes the entry; a subsequent register succeeds."""
        svc = make_scheduler_service()
        callback1 = MagicMock()
        callback2 = MagicMock()
        svc.register_removal_callback("owner_dup", callback1)
        svc.deregister_removal_callback("owner_dup")
        svc.register_removal_callback("owner_dup", callback2)  # must not raise
        assert svc._removal_callbacks["owner_dup"] is callback2

    def test_deregister_unknown_owner_is_noop(self) -> None:
        """deregister_removal_callback for an unknown owner_id does not raise."""
        svc = make_scheduler_service()
        svc.deregister_removal_callback("nonexistent")  # must not raise


class TestNonFutureGuard:
    async def test_non_future_guard_compares_against_now(self) -> None:
        """Non-future guard advances job when trigger returns a past time.

        The guard must compare the new next_run against now(), not against
        the previous next_run. A trigger that returns the same time as the
        previous run (B == A) would pass the old delta-from-A check since
        delta == 0, but correctly fails the now() check when B is in the past.
        """
        svc = make_scheduler_service()
        # Trigger returns a time 5s in the past
        past_time = date_utils.now().add(seconds=-5)
        _trig, job = await dispatch_with_trigger(svc, next_returns=past_time)

        # Job should be re-enqueued (not removed — trigger didn't return None)
        cast("MagicMock", svc._job_queue).remove_job.assert_not_called()
        cast("MagicMock", svc._job_queue).add.assert_called_once_with(job)

        # next_run should have been advanced past now
        assert job.next_run is not None
        assert (job.next_run - date_utils.now()).total("seconds") > 0, (
            f"Expected next_run to be future, got delta={job.next_run - date_utils.now()}"
        )
        # A warning must have been logged
        cast("MagicMock", svc.logger).warning.assert_called_once()


class TestAddJobDbFailure:
    async def test_add_job_propagates_db_failure(self) -> None:
        """When register_job raises, add_job propagates the exception.

        Under synchronous registration, DB failures propagate out of add_job()
        and fail app startup rather than degrading silently. The job is NOT
        enqueued when registration fails.
        """
        svc = make_scheduler_service()

        async def _failing_register_job(_reg):
            raise RuntimeError("DB unavailable")

        cast("MagicMock", svc._executor).register_job = _failing_register_job

        trigger = Every(hours=1)
        job = Job(
            owner_id="test",
            next_run=date_utils.now(),
            job=lambda: None,
            trigger=trigger,
            app_key="my_app",
        )

        # Must propagate the DB error
        with pytest.raises(RuntimeError, match="DB unavailable"):
            await svc.add_job(job)

        # Job must NOT be enqueued when registration fails
        cast("MagicMock", svc._job_queue).add.assert_not_called()


class TestBehindScheduleWarning:
    BEHIND_SCHEDULE_THRESHOLD_SECONDS = 60
    BASE_TIME = ZonedDateTime(2025, 6, 1, 12, 0, 0, tz="UTC")

    async def test_behind_schedule_uses_fire_at_not_next_run(self) -> None:
        """Behind-schedule warning is based on fire_at, not next_run.

        A jittered job fired at fire_at (dispatch time) should NOT trigger the
        warning. The same job fired well past fire_at SHOULD trigger the warning.
        Confirmed by patching date_utils.now() to return controlled timestamps.
        """
        svc = make_scheduler_service()
        # threshold is 60s (configured in make_scheduler_service via mock)
        svc.hassette.config.scheduler.behind_schedule_threshold_seconds = self.BEHIND_SCHEDULE_THRESHOLD_SECONDS

        # Create a job whose fire_at is the scheduled dispatch time.
        # next_run is earlier (unjittered), fire_at is later (jitter applied).
        base_time = self.BASE_TIME
        trigger = Every(hours=1)
        job = Job(
            owner_id="test_owner",
            next_run=base_time.add(seconds=-120),  # 2 minutes before fire_at
            job=lambda: None,
            trigger=trigger,
        )
        # Manually set fire_at to simulate jitter
        job.fire_at = base_time

        svc._executor = MagicMock()
        svc._executor.execute = AsyncMock(return_value=None)
        svc.task_bucket = MagicMock()
        svc.task_bucket.make_async_adapter = MagicMock(return_value=AsyncMock())

        # Case 1: run_job called exactly at fire_at — no warning expected
        with patch("hassette.core.scheduler_dispatch.date_utils.now", return_value=base_time):
            await svc.run_job(job)

        cast("MagicMock", svc.logger).warning.assert_not_called()

        # Case 2: run_job called 90s after fire_at (> 60s threshold) — warning expected
        cast("MagicMock", svc.logger).warning.reset_mock()
        late_time = base_time.add(seconds=90)
        with patch("hassette.core.scheduler_dispatch.date_utils.now", return_value=late_time):
            await svc.run_job(job)

        cast("MagicMock", svc.logger).warning.assert_called_once()

    async def test_manual_trigger_mode_skips_lag_calculation_even_with_pending_fire_at(self) -> None:
        """A manually-submitted job with a concrete (pending automatic) fire_at must not
        produce a behind-schedule warning — the lag calculation is gated on trigger_mode,
        not on whether fire_at happens to be set. Reproduces the edge case where a
        SCHEDULED one-shot with a pending occurrence is submitted manually via
        ``submit_job()`` (which never mutates schedule state, so ``job.fire_at`` stays set).
        """
        svc = make_scheduler_service()
        svc.hassette.config.scheduler.behind_schedule_threshold_seconds = self.BEHIND_SCHEDULE_THRESHOLD_SECONDS

        base_time = self.BASE_TIME
        job = Job(owner_id="test_owner", next_run=base_time, job=lambda: None)
        # Simulate a pending automatic occurrence: fire_at is set and far in the past
        # relative to "now" below, which would trip the lag warning for trigger_mode=None.
        job.fire_at = base_time

        svc._executor = MagicMock()
        svc._executor.execute = AsyncMock(return_value=None)
        svc.task_bucket = MagicMock()
        svc.task_bucket.make_async_adapter = MagicMock(return_value=AsyncMock())

        late_time = base_time.add(seconds=90)  # 90s > 60s threshold
        with patch("hassette.core.scheduler_dispatch.date_utils.now", return_value=late_time):
            await svc.run_job(job, trigger_mode="manual")

        cast("MagicMock", svc.logger).warning.assert_not_called()

        # Sanity check: the same fire_at with trigger_mode=None (automatic) DOES warn —
        # confirms the gate is on trigger_mode, not a change to the underlying calculation.
        cast("MagicMock", svc.logger).warning.reset_mock()
        with patch("hassette.core.scheduler_dispatch.date_utils.now", return_value=late_time):
            await svc.run_job(job, trigger_mode=None)

        cast("MagicMock", svc.logger).warning.assert_called_once()


class TestPersistScheduleStatus:
    """Scheduler-level assertions that persist_schedule_status()/mark_job_status() is
    invoked with the right (db_id, status, reason) and timing after every schedule-status
    transition in dispatch_and_log() and reschedule_job(). A SCHEDULED transition writes the
    job's next occurrence; every other transition clears the timing.
    """

    async def test_dispatch_scheduled_branch_persists_status_and_next_timing(self) -> None:
        svc = make_scheduler_service()
        future_time = date_utils.now().add(seconds=60)
        _trig, job = await dispatch_with_trigger(svc, next_returns=future_time, db_id=42, jitter=30.0)

        assert job.next_run == future_time.round("second")
        assert job.next_run is not None
        assert job.fire_at is not None
        assert job.next_run <= job.fire_at <= job.next_run.add(seconds=30)
        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(
            42,
            "scheduled",
            None,
            next_run=job.next_run.timestamp(),
            fire_at=job.fire_at.timestamp(),
            jitter=30.0,
        )

    async def test_dispatch_completed_branch_clears_timing(self) -> None:
        svc = make_scheduler_service()
        await dispatch_with_trigger(svc, next_returns=None, db_id=42, jitter=30.0)

        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(
            42, "completed", None, **CLEARED_TIMING
        )

    async def test_dispatch_trigger_error_branch_clears_timing(self) -> None:
        svc = make_scheduler_service()
        await dispatch_with_trigger(svc, next_raises=RuntimeError("bad trigger"), db_id=42, jitter=30.0)

        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(
            42, "completed", "trigger_error", **CLEARED_TIMING
        )

    async def test_dispatch_waiting_branch_clears_timing(self) -> None:
        svc = make_scheduler_service()
        _trig, job = await dispatch_with_trigger(svc, next_returns=WAITING, db_id=42, jitter=30.0)

        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(42, "waiting", None, **CLEARED_TIMING)
        assert job.schedule_status is ScheduleStatus.WAITING
        cast("MagicMock", svc._job_queue).remove_job.assert_called_once_with(job)

    async def test_reschedule_job_scheduled_to_waiting_clears_timing(self) -> None:
        svc = make_scheduler_service()
        svc._job_queue.remove_job = AsyncMock(return_value=True)
        job = make_scheduled_job(db_id=7, next_run=date_utils.now().add(seconds=60), jitter=5.0)

        await svc.reschedule_job(job, WAITING)

        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(7, "waiting", None, **CLEARED_TIMING)

    async def test_reschedule_job_waiting_transition_clears_timing(self) -> None:
        svc = make_scheduler_service()
        # WAITING status is never on the heap, so reschedule_job skips heap removal entirely.
        job = make_scheduled_job(db_id=7, schedule_status=ScheduleStatus.WAITING)

        await svc.reschedule_job(job, WAITING)

        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(7, "waiting", None, **CLEARED_TIMING)

    async def test_reschedule_job_scheduled_transition_persists_timing(self) -> None:
        svc = make_scheduler_service()
        # WAITING status is never on the heap, so reschedule_job skips heap removal entirely.
        job = make_scheduled_job(db_id=7, schedule_status=ScheduleStatus.WAITING)

        new_time = date_utils.now().add(seconds=120)
        await svc.reschedule_job(job, new_time)

        assert job.next_run is not None
        assert job.fire_at is not None
        cast("MagicMock", svc._executor).mark_job_status.assert_awaited_once_with(
            7,
            "scheduled",
            None,
            next_run=new_time.round("second").timestamp(),
            fire_at=job.fire_at.timestamp(),
            jitter=None,
        )
        assert job.fire_at == job.next_run


class TestPersistScheduleStatusFailure:
    """A failed schedule-status DB write must not stop the live schedule: the next occurrence
    still lands on the heap and the current due fire still runs (issue #4069).
    """

    async def test_dispatch_keeps_recurring_job_scheduled_when_persist_fails(self) -> None:
        svc = make_scheduler_service()
        cast("MagicMock", svc._executor).mark_job_status = AsyncMock(side_effect=TimeoutError("db backlog"))
        future_time = date_utils.now().add(seconds=60)

        _trig, job = await dispatch_with_trigger(svc, next_returns=future_time, db_id=42)

        assert job.schedule_status is ScheduleStatus.SCHEDULED
        assert job.next_run == future_time.round("second")
        cast("MagicMock", svc._job_queue).add.assert_called_once_with(job)
        cast("AsyncMock", svc.run_job_with_guard).assert_called_once()
        cast("MagicMock", svc.logger).exception.assert_called_once()

    async def test_reschedule_job_enqueues_when_persist_fails(self) -> None:
        svc = make_scheduler_service()
        cast("MagicMock", svc._executor).mark_job_status = AsyncMock(side_effect=TimeoutError("db backlog"))
        job = make_scheduled_job(db_id=7, schedule_status=ScheduleStatus.WAITING)
        new_time = date_utils.now().add(seconds=120)

        await svc.reschedule_job(job, new_time)

        assert job.schedule_status is ScheduleStatus.SCHEDULED
        assert job.next_run == new_time.round("second")
        cast("MagicMock", svc._job_queue).add.assert_called_once_with(job)
        cast("MagicMock", svc.logger).exception.assert_called_once()
