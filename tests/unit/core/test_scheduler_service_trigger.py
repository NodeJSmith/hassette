"""Unit tests for trigger_mode threading through the scheduler execution pipeline.

Tests cover:
- run_job() passes trigger_mode through to the ExecuteJob command
- run_job() defaults trigger_mode to None (existing call sites unaffected)
- run_job_with_guard() threads trigger_mode through for PARALLEL mode (direct call)
- run_job_with_guard() threads trigger_mode through for non-parallel modes (invoke lambda)
- run_job_with_guard() defaults trigger_mode to None (existing call sites unaffected)
- run_job_with_guard()/run_job() thread the dispatch-local fire_at fallback through
- get_live_job() finds a job in the live registry by db_id, or raises ValueError when absent
- submit_job() spawns a manual invocation for a live registered job across all execution modes
- submit_job() raises JobRemovedError for an unregistered or stale-handle job
- submit_job() raises SchedulerStoppedError once the service has stopped
- no invocation starts, and no job is enqueued, once the job's owner starts stopping
- submit_job() bypasses the job's predicate and does not mutate its automatic schedule
"""

import asyncio
import logging
from collections.abc import Callable
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import ExecutionMode

from hassette.clock import Clock
from hassette.commands import ExecuteJob
from hassette.exceptions import JobRemovedError, SchedulerStoppedError
from hassette.scheduler.triggers import Every
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, make_stopped_task_bucket
from tests.support.web_job_helpers import make_real_job

from .conftest import attach_mock_scheduler, make_scheduler_service
from .test_scheduler_service_timeout import run_job_and_get_cmd


def _make_trigger_service():
    """Shared factory override: real-task spawn + AsyncMock adapter.

    Real-task spawn is needed because run_through_guard (SINGLE mode) spawns
    a task that calls invoke(), and run_job tests await spawned work.

    AsyncMock adapter is needed because make_real_job() uses a sync lambda
    (``lambda: None``); the shared factory's passthrough would fail on
    ``await sync_fn()``.
    """
    svc = make_scheduler_service()
    svc.task_bucket.spawn = lambda coro, **_kw: asyncio.get_running_loop().create_task(coro)
    svc.task_bucket.make_async_adapter = MagicMock(return_value=AsyncMock())
    return svc


class TestRunJobTriggerMode:
    async def test_run_job_passes_trigger_mode_to_execute_job(self) -> None:
        """run_job(trigger_mode='manual') threads through to ExecuteJob.trigger_mode."""
        svc = _make_trigger_service()
        job = make_real_job()

        cmd = await run_job_and_get_cmd(svc, job, trigger_mode="manual")

        cast("MagicMock", svc._executor).execute.assert_called_once()
        assert cmd.trigger_mode == "manual"

    async def test_run_job_defaults_trigger_mode_to_none(self) -> None:
        """run_job() called without trigger_mode produces ExecuteJob.trigger_mode=None."""
        svc = _make_trigger_service()
        job = make_real_job()

        cmd = await run_job_and_get_cmd(svc, job)

        assert cmd.trigger_mode is None


class TestRunJobWithGuardTriggerMode:
    """PARALLEL calls run_job(trigger_mode=...) directly; SINGLE captures trigger_mode in the
    invoke lambda passed to run_through_guard. Different internal paths, same observable result.
    """

    @pytest.mark.parametrize("mode", [ExecutionMode.PARALLEL, ExecutionMode.SINGLE])
    async def test_threads_trigger_mode(self, mode: ExecutionMode) -> None:
        """run_job_with_guard(trigger_mode='manual') threads through to run_job for both modes."""
        svc = _make_trigger_service()
        job = make_real_job(mode=mode)
        svc.run_job = AsyncMock()

        await svc.run_job_with_guard(job, trigger_mode="manual")

        svc.run_job.assert_called_once_with(job, trigger_mode="manual", fire_at=None)

    @pytest.mark.parametrize("mode", [ExecutionMode.PARALLEL, ExecutionMode.SINGLE])
    async def test_defaults_trigger_mode_to_none(self, mode: ExecutionMode) -> None:
        """run_job_with_guard() without trigger_mode passes None through for both modes."""
        svc = _make_trigger_service()
        job = make_real_job(mode=mode)
        svc.run_job = AsyncMock()

        await svc.run_job_with_guard(job)

        svc.run_job.assert_called_once_with(job, trigger_mode=None, fire_at=None)

    @pytest.mark.parametrize("mode", [ExecutionMode.PARALLEL, ExecutionMode.SINGLE])
    async def test_skipped_once_the_owner_stopped(self, mode: ExecutionMode) -> None:
        """Once the owning Scheduler's task-cancel stage has finished, the job doesn't run (spec 170 D10)."""
        svc = _make_trigger_service()
        job = make_real_job(mode=mode)
        scheduler = MagicMock()
        scheduler.task_bucket = make_stopped_task_bucket()
        job._scheduler = scheduler
        svc.run_job = AsyncMock()

        await svc.run_job_with_guard(job)

        svc.run_job.assert_not_called()

    @pytest.mark.parametrize(
        ("trigger_mode", "level"), [("manual", logging.WARNING), (None, logging.DEBUG)], ids=["manual", "automatic"]
    )
    async def test_owner_stopped_skip_log_level(self, trigger_mode: str | None, level: int) -> None:
        """A manual submission dropped for a stopped owner logs a WARNING; an automatic due-job skip stays DEBUG."""
        svc = _make_trigger_service()
        job = make_real_job(mode=ExecutionMode.SINGLE)
        scheduler = MagicMock()
        scheduler.task_bucket = make_stopped_task_bucket()
        job._scheduler = scheduler
        svc.run_job = AsyncMock()
        svc.logger = MagicMock()

        await svc.run_job_with_guard(job, trigger_mode=trigger_mode)

        svc.run_job.assert_not_called()
        svc.logger.log.assert_called_once()
        assert svc.logger.log.call_args.args[0] == level

    @pytest.mark.parametrize("mode", [ExecutionMode.PARALLEL, ExecutionMode.SINGLE])
    async def test_threads_fire_at(self, mode: ExecutionMode) -> None:
        """run_job_with_guard(fire_at=...) threads the dispatch-local fallback through to run_job."""
        svc = _make_trigger_service()
        job = make_real_job(mode=mode)
        svc.run_job = AsyncMock()
        local_fire_at = Clock().now()

        await svc.run_job_with_guard(job, fire_at=local_fire_at)

        svc.run_job.assert_called_once_with(job, trigger_mode=None, fire_at=local_fire_at)


class TestGetLiveJob:
    async def test_returns_job_found_in_registry(self) -> None:
        """get_live_job() returns the ScheduledJob whose db_id matches in the live registry."""
        svc = _make_trigger_service()
        job = make_real_job(db_id=42)
        svc._jobs_by_id[42] = job

        result = await svc.get_live_job(42)

        assert result is job

    async def test_raises_value_error_for_missing_db_id(self) -> None:
        """get_live_job() raises ValueError when no job in the registry matches db_id."""
        svc = _make_trigger_service()
        svc._jobs_by_id[1] = make_real_job(db_id=1)

        with pytest.raises(ValueError, match="not currently triggerable"):
            await svc.get_live_job(999)


def _track_spawned_tasks(svc) -> list[asyncio.Task]:
    """Wrap ``svc.task_bucket.spawn`` to record every task it creates, in call order.

    ``run_through_guard`` (single/restart/queued) spawns a nested task through the same
    ``task_bucket``, so ``asyncio.sleep(0)`` is not enough to observe completion — the
    outer task (``run_job_with_guard``) only finishes once its nested invocation task does.
    Awaiting the first recorded task (the one ``submit_job()`` itself spawns) waits out the
    full chain deterministically, since ``run_through_guard`` awaits its own nested task
    before returning.
    """
    spawned: list[asyncio.Task] = []
    original_spawn = svc.task_bucket.spawn

    def _tracking_spawn(coro, **kwargs):
        task = original_spawn(coro, **kwargs)
        spawned.append(task)
        return task

    svc.task_bucket.spawn = _tracking_spawn
    return spawned


class TestSubmitJob:
    """submit_job() is a synchronous fire-and-observe entry point: identity-check the
    registry, spawn run_job_with_guard(trigger_mode="manual") on task_bucket, return None.
    """

    @pytest.mark.parametrize(
        "mode", [ExecutionMode.SINGLE, ExecutionMode.QUEUED, ExecutionMode.RESTART, ExecutionMode.PARALLEL]
    )
    async def test_submit_job_spawns_manual_invocation_for_every_mode(self, mode: ExecutionMode) -> None:
        """submit_job() spawns a manual invocation that reaches the executor for each mode."""
        svc = _make_trigger_service()
        job = make_real_job(mode=mode, db_id=7)
        svc._jobs_by_id[7] = job
        spawned = _track_spawned_tasks(svc)

        result = svc.submit_job(job)

        assert result is None, "submit_job() must return None synchronously"
        await asyncio.wait_for(spawned[0], timeout=HANG_GUARD_TIMEOUT_SECONDS)

        cast("MagicMock", svc._executor).execute.assert_called_once()
        # Extracted inline rather than via run_job_and_get_cmd: the dispatch under test came from
        # submit_job()'s spawned task, already awaited above, not from a direct run_job() call.
        cmd = cast("MagicMock", svc._executor).execute.call_args[0][0]
        assert isinstance(cmd, ExecuteJob)
        assert cmd.trigger_mode == "manual", "manual submission must record trigger_mode='manual' telemetry"

    async def test_submit_job_raises_when_never_registered(self) -> None:
        """submit_job() raises JobRemovedError when the job has no db_id (never registered)."""
        svc = _make_trigger_service()
        job = make_real_job(db_id=None)

        with pytest.raises(JobRemovedError):
            svc.submit_job(job)

        cast("MagicMock", svc._executor).execute.assert_not_called()

    async def test_submit_job_raises_for_stale_handle(self) -> None:
        """submit_job() raises JobRemovedError when the registry slot holds a different object.

        Simulates a stale Job: the caller's handle still names db_id=7, but the
        registry now maps 7 to a freshly re-registered Job with a different identity — the
        same scenario ``deregister_job()``'s identity check guards against.
        """
        svc = _make_trigger_service()
        stale_job = make_real_job(db_id=7, name="stale")
        fresh_job = make_real_job(db_id=7, name="fresh")
        svc._jobs_by_id[7] = fresh_job

        with pytest.raises(JobRemovedError):
            svc.submit_job(stale_job)

        cast("MagicMock", svc._executor).execute.assert_not_called()

    async def test_submit_job_raises_once_the_scheduler_stopped(self) -> None:
        """Submission is new work, so a rejected one must not look accepted (#2250, spec 170 D10)."""
        svc = _make_trigger_service()
        job = make_real_job(db_id=7)
        svc._jobs_by_id[7] = job
        svc.task_bucket = make_stopped_task_bucket()

        with pytest.raises(SchedulerStoppedError):
            svc.submit_job(job)

        svc.task_bucket.spawn.assert_not_called()
        cast("MagicMock", svc._executor).execute.assert_not_called()

    async def test_submit_job_raises_once_the_jobs_owning_scheduler_stopped(self) -> None:
        """An app's Scheduler stops with the app while the service lives on; its jobs must not be submitted."""
        svc = _make_trigger_service()
        job = make_real_job(db_id=7)
        svc._jobs_by_id[7] = job
        job._scheduler = MagicMock()
        job._scheduler.task_bucket = make_stopped_task_bucket()

        with pytest.raises(SchedulerStoppedError):
            svc.submit_job(job)

        cast("MagicMock", svc._executor).execute.assert_not_called()

    async def test_submit_job_bypasses_predicate(self) -> None:
        """Manual submission never evaluates the job's predicate."""
        svc = _make_trigger_service()
        predicate = MagicMock(return_value=False)
        job = make_real_job(db_id=9, predicate=predicate)
        svc._jobs_by_id[9] = job
        spawned = _track_spawned_tasks(svc)

        svc.submit_job(job)
        await asyncio.wait_for(spawned[0], timeout=HANG_GUARD_TIMEOUT_SECONDS)

        predicate.assert_not_called()
        cast("MagicMock", svc._executor).execute.assert_called_once()

    async def test_submit_job_does_not_mutate_schedule(self) -> None:
        """Manual submission never changes the job's automatic schedule state."""
        svc = _make_trigger_service()
        job = make_real_job(db_id=11)
        svc._jobs_by_id[11] = job
        status_before = job.schedule_status
        next_run_before = job.next_run
        fire_at_before = job.fire_at
        spawned = _track_spawned_tasks(svc)

        svc.submit_job(job)
        await asyncio.wait_for(spawned[0], timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert job.schedule_status == status_before
        assert job.next_run == next_run_before
        assert job.fire_at == fire_at_before


def _stop_by_shutdown_task(owner: MagicMock) -> None:
    owner.shutting_down = True


def _stop_by_shutdown_event(owner: MagicMock) -> None:
    owner.shutdown_event.is_set.return_value = True


class TestOwnerStopping:
    """A stop counts from the owner's ``shutdown()`` call, before its ``Scheduler`` child begins its own shutdown."""

    @pytest.mark.parametrize("stop_owner", [_stop_by_shutdown_task, _stop_by_shutdown_event])
    async def test_either_owner_signal_blocks_new_work(self, stop_owner: Callable[[MagicMock], None]) -> None:
        svc = _make_trigger_service()
        svc.run_job = AsyncMock()
        job = make_real_job(db_id=7)
        svc._jobs_by_id[7] = job
        stop_owner(attach_mock_scheduler(job).parent)

        with pytest.raises(SchedulerStoppedError):
            svc.submit_job(job)
        await svc.dispatch_and_log(job)
        svc.enqueue_job(job)

        svc.run_job.assert_not_called()
        cast("MagicMock", svc._job_queue).add.assert_not_called()

    async def test_a_stop_during_the_status_write_drops_the_fire_and_its_next_occurrence(self) -> None:
        """Dispatch awaits the status write, so the owner can start stopping after the entry check passed.

        The next occurrence is already queued by then, as any waiting job is when its owner stops; it is dropped when
        it comes due.
        """
        svc = _make_trigger_service()
        svc.run_job = AsyncMock()
        predicate = MagicMock(return_value=True)
        job = make_real_job(db_id=7, trigger=Every(seconds=60), predicate=predicate)
        owner = attach_mock_scheduler(job).parent

        async def stop_owner_mid_write(*_args: object, **_kwargs: object) -> None:
            _stop_by_shutdown_event(owner)

        svc._executor.mark_job_status = AsyncMock(side_effect=stop_owner_mid_write)

        await svc.dispatch_and_log(job)

        await svc.dispatch_and_log(job)

        svc._executor.mark_job_status.assert_awaited_once()
        cast("MagicMock", svc._job_queue).add.assert_called_once_with(job)
        predicate.assert_not_called()
        svc.run_job.assert_not_called()
