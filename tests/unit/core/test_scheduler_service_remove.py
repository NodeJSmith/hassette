"""Unit tests for SchedulerService's synchronous removal paths.

Tests verify that ``remove_job``, ``remove_for_replace`` and ``remove_jobs`` take the job out of
the heap and registry, notify its scheduler, release its guard and queue the ``removed_at`` write,
all before they return.
"""

import asyncio
from typing import cast
from unittest.mock import MagicMock

import pytest
from hassette_wire import ScheduleStatus

from hassette.core.scheduler_service import SchedulerService
from hassette.scheduler.job_queue import HeapQueue, _ScheduledJobQueue
from tests.support.factories import make_scheduled_job

from .conftest import attach_mock_scheduler, make_scheduler_service


def make_heap_service() -> SchedulerService:
    """SchedulerService with a real _ScheduledJobQueue for heap-operation tests."""
    svc = make_scheduler_service()
    queue = _ScheduledJobQueue.__new__(_ScheduledJobQueue)
    queue._queue = HeapQueue()
    queue.logger = MagicMock()
    svc._job_queue = queue
    svc._executor.mark_job_removed = MagicMock()
    return svc


def removal_writes(svc: SchedulerService) -> MagicMock:
    """The ``mark_job_removed`` mock ``make_heap_service`` installs on the executor."""
    return cast("MagicMock", svc._executor.mark_job_removed)


class TestScheduledJobQueueAddRejectsMissingFireAt:
    def test_add_rejects_scheduled_job_without_fire_at(self) -> None:
        """add() refuses a SCHEDULED job whose fire_at is None, so the heap never holds one."""
        svc = make_heap_service()
        job = make_scheduled_job()
        job.fire_at = None

        with pytest.raises(ValueError, match="fire_at"):
            svc._job_queue.add(job)

        assert svc._job_queue._queue.peek() is None


class TestRemoveJobHeap:
    def test_remove_job_removes_from_heap(self) -> None:
        svc = make_heap_service()
        job = make_scheduled_job()
        svc._job_queue._queue.push(job)

        assert svc.remove_job(job) is True
        assert job not in list(svc._job_queue._queue)
        assert job._dequeued is True

    def test_remove_job_returns_false_when_not_in_heap(self) -> None:
        """Removing a job the serve loop already popped is a no-op on the heap, still marks it dequeued."""
        svc = make_heap_service()
        job = make_scheduled_job()

        assert svc.remove_job(job) is False
        assert job._dequeued is True

    def test_kick_only_when_removed_from_heap(self) -> None:
        svc = make_heap_service()
        svc.kick = MagicMock()  # pyright: ignore[reportAttributeAccessIssue]

        on_heap = make_scheduled_job()
        svc._job_queue._queue.push(on_heap)
        svc.remove_job(on_heap)
        svc.kick.assert_called_once()

        svc.kick.reset_mock()
        svc.remove_job(make_scheduled_job())
        svc.kick.assert_not_called()


class TestRemoveJobNotifiesScheduler:
    @pytest.mark.parametrize("on_heap", [True, False], ids=["on_heap", "already_popped"])
    def test_removal_callback_fires(self, on_heap: bool) -> None:
        """The owning scheduler is notified whether or not the job was still on the heap (no dict leaks)."""
        svc = make_heap_service()
        job = make_scheduled_job(owner_id="owner_a")
        if on_heap:
            svc._job_queue._queue.push(job)
        scheduler = attach_mock_scheduler(job)

        svc.remove_job(job)

        scheduler._on_job_removed.assert_called_once_with(job)


class TestRemoveJobRegistry:
    def test_removes_from_registry(self) -> None:
        svc = make_heap_service()
        job = make_scheduled_job(db_id=1)
        svc._job_queue._queue.push(job)
        svc._jobs_by_id[1] = job

        svc.remove_job(job)

        assert 1 not in svc._jobs_by_id

    def test_removes_from_registry_when_not_on_heap(self) -> None:
        svc = make_heap_service()
        job = make_scheduled_job(db_id=2, schedule_status=ScheduleStatus.MANUAL)
        svc._jobs_by_id[2] = job

        assert svc.remove_job(job) is False
        assert 2 not in svc._jobs_by_id

    def test_registry_removal_is_identity_checked(self) -> None:
        """Removing a stale Job must not unregister a different live job sharing its db_id."""
        svc = make_heap_service()
        orphan = make_scheduled_job(db_id=3, name="orphan")
        live = make_scheduled_job(db_id=3, name="live")
        svc._jobs_by_id[3] = live

        svc.remove_job(orphan)

        assert svc._jobs_by_id[3] is live


class TestRemoveJobPersistence:
    def test_queues_removed_at_at_the_call(self) -> None:
        svc = make_heap_service()
        job = make_scheduled_job(db_id=5)
        svc._jobs_by_id[5] = job

        svc.remove_job(job)

        removal_writes(svc).assert_called_once_with(5)

    def test_no_write_without_db_id(self) -> None:
        svc = make_heap_service()
        job = make_scheduled_job()
        assert job.db_id is None

        svc.remove_job(job)

        removal_writes(svc).assert_not_called()

    def test_remove_for_replace_writes_no_removed_at(self) -> None:
        """The replacement's upsert claims the same row, so the old job's removal writes nothing."""
        svc = make_heap_service()
        job = make_scheduled_job(db_id=6)
        svc._jobs_by_id[6] = job
        svc._job_queue._queue.push(job)

        svc.remove_for_replace(job)

        removal_writes(svc).assert_not_called()
        assert 6 not in svc._jobs_by_id
        assert job not in list(svc._job_queue._queue)


class TestDispatchRaceGuard:
    """A job popped into due_jobs and removed before dispatch_and_log runs must not fire (#518)."""

    @pytest.mark.parametrize(("dequeued", "expect_run"), [(True, False), (False, True)])
    async def test_dispatch_respects_dequeued(self, dequeued: bool, expect_run: bool) -> None:
        svc = make_heap_service()
        job = make_scheduled_job()
        job._dequeued = dequeued
        run_called = False

        async def spy_run_job_with_guard(_j, **_kwargs):
            nonlocal run_called
            run_called = True

        svc.run_job_with_guard = spy_run_job_with_guard  # pyright: ignore[reportAttributeAccessIssue]

        await svc.dispatch_and_log(job)
        assert run_called is expect_run

    async def test_removal_during_status_write_stops_the_handler(self) -> None:
        """A job removed while dispatch awaits its status write never starts its handler."""
        svc = make_heap_service()
        job = make_scheduled_job()
        write_started = asyncio.Event()
        release_write = asyncio.Event()
        run_called = False

        async def gated_persist(_j) -> None:
            write_started.set()
            await release_write.wait()

        async def spy_run_job_with_guard(_j, **_kwargs):
            nonlocal run_called
            run_called = True

        svc.persist_schedule_status = gated_persist  # pyright: ignore[reportAttributeAccessIssue]
        svc.run_job_with_guard = spy_run_job_with_guard  # pyright: ignore[reportAttributeAccessIssue]

        dispatch = asyncio.create_task(svc.dispatch_and_log(job))
        await asyncio.wait_for(write_started.wait(), timeout=5)
        svc.remove_job(job)
        release_write.set()
        await asyncio.wait_for(dispatch, timeout=5)

        assert run_called is False


class TestRemoveJobs:
    def test_removes_every_job_and_queues_writes(self) -> None:
        svc = make_heap_service()
        jobs = [make_scheduled_job(db_id=7), make_scheduled_job(db_id=8)]
        for job in jobs:
            assert job.db_id is not None
            svc._jobs_by_id[job.db_id] = job
            svc._job_queue.add(job)
        schedulers = [attach_mock_scheduler(job) for job in jobs]

        assert svc.remove_jobs(jobs) is None

        assert svc._jobs_by_id == {}
        assert all(job._dequeued for job in jobs)
        assert list(svc._job_queue._queue) == []
        for scheduler, job in zip(schedulers, jobs, strict=True):
            scheduler._on_job_removed.assert_called_once_with(job)
        assert [c.args for c in removal_writes(svc).call_args_list] == [(7,), (8,)]

    async def test_cancels_every_invocation_before_returning(self) -> None:
        """Every job's running invocation is cancelled by the time remove_jobs returns."""
        svc = make_heap_service()
        jobs = [make_scheduled_job(name="first", db_id=7), make_scheduled_job(name="second", db_id=8)]

        async def run_forever() -> None:
            await asyncio.Event().wait()

        invocation = asyncio.create_task(run_forever())
        jobs[1].guard.current_task = invocation

        svc.remove_jobs(jobs)
        await asyncio.gather(invocation, return_exceptions=True)

        assert invocation.cancelled()
