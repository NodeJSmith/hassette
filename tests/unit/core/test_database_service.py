"""Unit tests for DatabaseService."""

import asyncio
import contextlib
import inspect
import logging
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hassette_wire import ResourceStatus

# Underscore-prefixed names below are intentional test-only reaches into module internals.
from hassette.core.database_service import DatabaseService
from hassette.core.database_write_queue import WriteQueueItem, log_worker_exit, run_write_queue_worker
from hassette.core.pipeline_counters import PipelineCounter, PipelineCounters
from hassette.exceptions import WriteQueueUnavailableError
from hassette.testing import wait_for
from tests.support.helpers import async_noop
from tests.support.task_buckets import LATE_ARRIVAL_MESSAGE, stopped_fallback_task_factory
from tests.unit.core._fixtures_database_service import initialized_service_with_worker, join_write_queue, service

__all__ = ["initialized_service_with_worker", "service"]  # re-exposed as fixtures

TEST_WRITE_TIMEOUT_SECONDS = 0.05
"""Queue timeout for the submit() timeout tests: short enough to expire quickly, and every wait
that must outlast it is derived from it so the two can't drift."""


def test_init_sets_defaults(service: DatabaseService) -> None:
    """Constructor sets _db, _db_path, and failure counter to initial values."""
    assert service._db is None
    assert service._db_path == Path()
    assert service._consecutive_heartbeat_failures == 0


def test_config_log_level_delegates_to_config(service: DatabaseService) -> None:
    """config_log_level returns the value from hassette config."""
    service.hassette.config.logging.database_service = "DEBUG"
    assert service.config_log_level == "DEBUG"


def test_db_property_raises_when_uninitialized(service: DatabaseService) -> None:
    """Accessing db before initialization raises RuntimeError."""
    with pytest.raises(RuntimeError, match="Database connection is not initialized"):
        _ = service.db


def test_resolve_db_path_uses_config_when_set(service: DatabaseService) -> None:
    """When db_path is configured, use it directly."""
    service.hassette.config.database.path = Path("/custom/path/my.db")
    result = service.resolve_db_path()
    assert result == Path("/custom/path/my.db").resolve()


def test_resolve_db_path_defaults_to_data_dir(service: DatabaseService, tmp_path: Path) -> None:
    """When db_path is None, default to data_dir / hassette.db."""
    service.hassette.config.database.path = None
    service.hassette.config.data_dir = tmp_path
    result = service.resolve_db_path()
    assert result == tmp_path / "hassette.db"


def test_init_sets_worker_fields_to_none(service: DatabaseService) -> None:
    """Constructor sets write_queue.queue and write_queue.worker to None."""
    assert service.write_queue.queue is None
    assert service.write_queue.worker is None


async def test_worker_not_started_before_initialize(service: DatabaseService) -> None:
    """Before on_initialize, write_queue.worker is None."""
    assert service.write_queue.worker is None


async def test_worker_started_after_initialize(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """After on_initialize, write_queue.worker is a running Task."""
    task = initialized_service_with_worker.write_queue.worker
    assert task is not None
    assert isinstance(task, asyncio.Task)
    assert not task.done()


async def test_force_terminal_cancels_untracked_db_worker(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """_force_terminal() cancels write_queue.worker even though it bypasses TaskBucket.

    write_queue.worker is created outside any TaskBucket (see on_initialize()), so
    Service._force_terminal()'s TaskBucket-only cancellation never reaches it. This is
    exactly the path Hassette._shutdown_body() takes on total-shutdown timeout, which
    force-terminates children directly and never runs on_shutdown() -- without this
    override the worker (and its queue/connections) would survive that timeout.
    """
    service = initialized_service_with_worker
    task = service.write_queue.worker
    assert task is not None
    assert not task.done()

    service._force_terminal()

    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()


async def test_close_before_the_worker_first_runs_still_runs_queued_writes(
    service: DatabaseService, caplog: pytest.LogCaptureFixture
) -> None:
    """A close() in the same loop turn as start() still runs the jobs accepted before it.

    close() detaches the queue before the worker's first step, so a worker that looked the queue up
    on the WriteQueue found None, crashed, and left drain() to time out and discard the job.
    """
    completed: list[int] = []

    async def coro() -> None:
        completed.append(1)

    write_queue = service.write_queue
    # No await between start(), enqueue() and close(): the worker hasn't had a loop turn yet.
    write_queue.start(maxsize=10)
    assert write_queue.enqueue(coro())

    await write_queue.close(timeout=1.0)

    assert completed == [1]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_force_terminal_drains_write_queue(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """_force_terminal() must drain write_queue.queue: swap it to ``None`` (so a subsequent
    submit()/enqueue() call rejects instead of hanging against a worker that was just
    cancelled) and close any coroutine/cancel any future still queued (so GC doesn't warn
    about an unawaited coroutine and a caller awaiting submit() isn't left hanging forever).
    """
    service = initialized_service_with_worker
    queue = service.write_queue.queue
    assert queue is not None

    async def sentinel_coro() -> int:
        return 99

    future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    # No await between put_nowait() and _force_terminal() -- the worker task cannot get an
    # event-loop turn to consume this item before force_terminal cancels it.
    queue.put_nowait((sentinel_coro(), future))

    service._force_terminal()

    assert service.write_queue.queue is None
    assert future.cancelled()
    # detach_write_queue() recorded the teardown, so the rejection names the real cause.
    with pytest.raises(WriteQueueUnavailableError, match="after shutdown"):
        service.enqueue(sentinel_coro())


async def test_log_worker_exit_logs_unhandled_worker_crash(service: DatabaseService) -> None:
    """Regression: a crashed ``write_queue.worker`` must be logged.

    ``write_queue.worker`` bypasses TaskBucket entirely (see ``on_initialize()``), so
    ``TaskBucket.add()``'s own done callback -- the only other place a worker crash gets logged
    and forwarded to the installed exception recorders -- never runs for it. Without
    ``log_worker_exit()`` wired as its own done callback, a crash would be completely silent:
    every later ``submit()`` would sit out its full queue timeout awaiting a future no worker
    will ever resolve, with no signal anywhere pointing at why.
    """

    async def _boom() -> None:
        raise RuntimeError("worker crashed")

    task = asyncio.create_task(_boom())
    with contextlib.suppress(RuntimeError):
        await asyncio.wait([task])

    with patch.object(service, "logger") as mock_logger:
        log_worker_exit(service.write_queue, task)

    mock_logger.error.assert_called_once()
    _args, kwargs = mock_logger.error.call_args
    assert isinstance(kwargs.get("exc_info"), RuntimeError)


async def test_log_worker_exit_ignores_cancelled_worker(service: DatabaseService) -> None:
    """A cancelled ``write_queue.worker`` (the expected outcome of ``_force_terminal()`` or a clean
    ``on_shutdown()``) must not be logged as a crash -- ``task.exception()`` raises
    ``CancelledError`` for a cancelled task, which is not the unhandled-exception case this
    callback exists to surface.
    """

    async def _hang() -> None:
        await asyncio.Event().wait()

    task = asyncio.create_task(_hang())
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    with patch.object(service, "logger") as mock_logger:
        log_worker_exit(service.write_queue, task)

    mock_logger.error.assert_not_called()


async def test_submit_returns_coroutine_result(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """submit() returns the value produced by the submitted coroutine."""

    async def coro() -> int:
        return 42

    result = await initialized_service_with_worker.submit(coro())
    assert result == 42


async def test_submit_creates_no_task_in_the_stopped_fallback_bucket(
    initialized_service_with_worker: DatabaseService, caplog: pytest.LogCaptureFixture
) -> None:
    """submit() at exit, once the root's TaskBucket (the loop's fallback) has stopped, puts no task there."""

    async def coro() -> int:
        return 42

    with stopped_fallback_task_factory():
        result = await initialized_service_with_worker.submit(coro())
    assert result == 42
    assert LATE_ARRIVAL_MESSAGE not in caplog.text


async def test_submit_propagates_coroutine_exception(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """submit() re-raises the exception from a failing coroutine at the await site."""

    class SentinelError(Exception):
        pass

    async def failing_coro() -> None:
        raise SentinelError("boom")

    with pytest.raises(SentinelError, match="boom"):
        await initialized_service_with_worker.submit(failing_coro())


async def test_update_heartbeat_times_out_when_write_queue_is_full(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A full write queue blocks submit()'s put(); the timeout counts it as a heartbeat failure."""
    service = initialized_service_with_worker
    assert service._consecutive_heartbeat_failures == 0

    # Swap in a queue that is already at capacity. The running worker holds a reference to
    # the original queue, so nothing will ever make room in this one.
    full_queue: asyncio.Queue[WriteQueueItem] = asyncio.Queue(maxsize=1)
    full_queue.put_nowait((async_noop(), None))
    service.write_queue.queue = full_queue

    try:
        with patch("hassette.core.database_service._HEARTBEAT_WRITE_TIMEOUT_SECONDS", 0.05):
            await asyncio.wait_for(service.update_heartbeat(), timeout=5.0)

        assert service._consecutive_heartbeat_failures == 1
    finally:
        service.write_queue.close_remaining_items(full_queue)


async def test_timed_out_heartbeat_is_counted_once_even_if_the_write_later_fails(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """One heartbeat attempt costs one strike, even when it both times out and then raises.

    The timeout only abandons submit()'s future — the queued write keeps running under the
    worker. Counting in both places would spend two of the three allowed strikes on a single
    slow-then-failing heartbeat and restart the service a heartbeat interval early.
    """
    service = initialized_service_with_worker
    release = asyncio.Event()

    async def slow_then_failing_execute(*_args: object, **_kwargs: object) -> None:
        await release.wait()
        raise sqlite3.OperationalError("disk I/O error")

    assert service._db is not None
    assert service.write_queue.queue is not None
    service._db.execute = AsyncMock(side_effect=slow_then_failing_execute)

    with patch("hassette.core.database_service._HEARTBEAT_WRITE_TIMEOUT_SECONDS", 0.05):
        await asyncio.wait_for(service.update_heartbeat(), timeout=5.0)

    assert service._consecutive_heartbeat_failures == 1

    # Let the abandoned write run to its failure; it must not add a second strike.
    release.set()
    await asyncio.wait_for(service.write_queue.queue.join(), timeout=5.0)
    assert service._consecutive_heartbeat_failures == 1


async def test_submit_caller_is_released_when_worker_is_cancelled_mid_item(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """Cancelling the worker mid-write cancels the in-flight future instead of stranding its caller.

    on_shutdown() bounds its drain, so the worker can be cancelled while an item is still
    executing. WriteQueue.close_remaining_items() only reaches items still on the queue.
    """
    service = initialized_service_with_worker
    started = asyncio.Event()

    async def never_finishes() -> None:
        started.set()
        await asyncio.Event().wait()

    caller = asyncio.create_task(service.submit(never_finishes()))
    await asyncio.wait_for(started.wait(), timeout=1)

    assert service.write_queue.worker is not None
    service.write_queue.worker.cancel()

    done, _pending = await asyncio.wait([caller], timeout=5)
    assert caller in done, "submit() caller stayed suspended after the worker was cancelled"
    assert caller.cancelled()


class _BlockedWorker:
    """Occupies the write worker with a submitted write until ``release`` is set."""

    def __init__(self, service: DatabaseService) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.task = asyncio.create_task(service.submit(self.hold()))

    async def hold(self) -> str:
        self.started.set()
        await self.release.wait()
        return "held-write-result"


async def test_submit_withdraws_a_write_still_queued_at_timeout(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A write stuck behind a long-running one times out and never runs, so callers may retry it."""
    service = initialized_service_with_worker
    service.hassette.config.database.write_submit_timeout_seconds = TEST_WRITE_TIMEOUT_SECONDS
    blocker = _BlockedWorker(service)
    await asyncio.wait_for(blocker.started.wait(), timeout=1)
    ran: list[int] = []

    async def queued_write() -> None:
        ran.append(1)

    with pytest.raises(TimeoutError, match="withdrawn without running"):
        await asyncio.wait_for(service.submit(queued_write()), timeout=5)

    blocker.release.set()
    assert service.write_queue.queue is not None
    await asyncio.wait_for(service.write_queue.queue.join(), timeout=5)
    assert ran == [], "a write reported as timed out must not execute later"


async def test_submit_awaits_a_started_write_past_the_timeout(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A write the worker has already started may commit, so submit() waits for its real outcome."""
    service = initialized_service_with_worker
    service.hassette.config.database.write_submit_timeout_seconds = TEST_WRITE_TIMEOUT_SECONDS
    blocker = _BlockedWorker(service)
    await asyncio.wait_for(blocker.started.wait(), timeout=1)

    # Hold the write well past the queue timeout; a longer hold only makes the timeout more certain.
    await asyncio.sleep(TEST_WRITE_TIMEOUT_SECONDS * 4)
    assert not blocker.task.done()

    blocker.release.set()
    assert await asyncio.wait_for(blocker.task, timeout=5) == "held-write-result"


async def test_submit_cancelled_while_queued_skips_the_write(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A caller cancelled before its write starts withdraws the write, same as a timeout."""
    service = initialized_service_with_worker
    blocker = _BlockedWorker(service)
    await asyncio.wait_for(blocker.started.wait(), timeout=1)
    ran: list[int] = []

    async def queued_write() -> None:
        ran.append(1)

    queue = service.write_queue.queue
    assert queue is not None
    caller = asyncio.create_task(service.submit(queued_write()))
    await wait_for(lambda: queue.qsize() == 1, desc="write queued behind the blocker")
    caller.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await caller

    blocker.release.set()
    await asyncio.wait_for(queue.join(), timeout=5)
    assert ran == []


async def test_submit_queue_full_wait_is_bounded_by_timeout(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A full write queue with a stalled worker must not let submit() hang forever in queue.put().

    Regression: submit() used to start its write_submit_timeout_seconds clock only after
    queue.put() returned, so a full bounded queue (the exact situation write_queue_max and this
    timeout both exist to survive) left submit() waiting on queue capacity with no bound at all.
    """
    service = initialized_service_with_worker
    service.hassette.config.database.write_submit_timeout_seconds = TEST_WRITE_TIMEOUT_SECONDS

    # Stop the worker from draining, then swap in a tiny queue nothing will ever read from --
    # submit() re-captures self.write_queue.queue on every call, so this is all a fresh submit()
    # needs to see a full, permanently-stalled queue. (The cancelled worker's own local `queue`
    # reference still points at the original queue; that's fine, it's not reading anymore.)
    assert service.write_queue.worker is not None
    service.write_queue.worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await service.write_queue.worker

    async def sentinel_coro() -> None:
        pass

    filler = sentinel_coro()
    small_queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    small_queue.put_nowait((filler, None))
    service.write_queue.queue = small_queue

    async def never_enqueued() -> None:
        pytest.fail("write must never run — it should be rejected before it reaches the queue")

    try:
        with pytest.raises(TimeoutError, match="queue full"):
            await asyncio.wait_for(service.submit(never_enqueued()), timeout=5)

        # The rejected write was closed rather than added -- the queue is still exactly full.
        assert small_queue.qsize() == small_queue.maxsize
        assert service.write_queue.waiting_submits == 0
    finally:
        filler.close()


@pytest.mark.parametrize("restart", [False, True], ids=["torn_down", "restarted"])
async def test_submit_waiting_for_capacity_when_the_queue_is_torn_down_never_runs_its_write(
    initialized_service_with_worker: DatabaseService, restart: bool
) -> None:
    """A put() that completes onto a queue force_close() detached is rejected and its coroutine closed.

    force_close() frees the slots it empties, which wakes a submit() waiting for capacity. Its put() then lands on the
    detached queue, which no worker will ever read, even when a restart has started a new queue and worker.
    """
    service = initialized_service_with_worker
    assert service.write_queue.worker is not None
    service.write_queue.worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await service.write_queue.worker
    small_queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    small_queue.put_nowait((async_noop(), None))
    service.write_queue.queue = small_queue
    ran: list[int] = []

    async def stranded_write() -> None:
        ran.append(1)

    write = stranded_write()
    caller = asyncio.create_task(service.submit(write))
    await wait_for(lambda: service.write_queue.waiting_submits == 1, desc="submit() is waiting for capacity")

    service.write_queue.force_close()
    if restart:
        service.write_queue.start(maxsize=1)

    try:
        with pytest.raises(WriteQueueUnavailableError, match=r"submit\(\) called after shutdown"):
            await asyncio.wait_for(caller, timeout=5)
    finally:
        service.write_queue.force_close()
    assert inspect.getcoroutinestate(write) == inspect.CORO_CLOSED
    assert ran == []


async def test_enqueue_storm_cannot_starve_a_waiting_submit(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A sustained enqueue() storm against a full queue must not time out a concurrent submit().

    The worker frees a slot and wakes the waiting submit() on a later loop tick; without the
    yield rule a storm's put_nowait() runs first and takes that slot every time.
    """
    service = initialized_service_with_worker
    service.hassette.config.database.write_submit_timeout_seconds = TEST_WRITE_TIMEOUT_SECONDS
    counters = PipelineCounters()
    service.hassette.pipeline_counters = counters

    # Swap in a tiny queue with its own worker so the storm keeps it full.
    assert service.write_queue.worker is not None
    service.write_queue.worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await service.write_queue.worker
    tiny_queue: asyncio.Queue[WriteQueueItem] = asyncio.Queue(maxsize=2)
    service.write_queue.queue = tiny_queue
    service.write_queue.worker = asyncio.create_task(run_write_queue_worker(service.write_queue, tiny_queue))

    stop = asyncio.Event()

    async def storm_write() -> None:
        await asyncio.sleep(0)

    async def storm() -> None:
        while not stop.is_set():
            while service.enqueue(storm_write()):
                pass
            await asyncio.sleep(0)

    async def awaited_write() -> str:
        return "done"

    storm_task = asyncio.create_task(storm())
    try:
        await wait_for(lambda: service.write_queue.queue is not None and service.write_queue.queue.full())
        assert await service.submit(awaited_write()) == "done"
    finally:
        stop.set()
        await storm_task

    assert service.write_queue.waiting_submits == 0
    assert counters.get(PipelineCounter.DB_WRITE_QUEUE_YIELDED_TO_SUBMIT) > 0


async def test_enqueue_is_fire_and_forget(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """enqueue() returns synchronously; the coroutine completes asynchronously."""
    completed: list[int] = []

    async def coro() -> None:
        completed.append(1)

    # enqueue() must return immediately (it is synchronous)
    initialized_service_with_worker.enqueue(coro())

    # Coroutine should not have run yet (worker hasn't been awaited)
    # After draining the queue, it should have run
    await join_write_queue(initialized_service_with_worker)
    assert completed == [1]


async def test_db_max_size_mb_zero_disables_failsafe(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """_check_size_failsafe() returns immediately when db_max_size_mb is 0."""
    initialized_service_with_worker.hassette.config.database.max_size_mb = 0

    # Patch get_live_data_size_mb to prove it's never called — the early return
    # should skip the size check entirely.
    initialized_service_with_worker.get_live_data_size_mb = MagicMock(  # pyright: ignore[reportAttributeAccessIssue]
        side_effect=AssertionError("get_live_data_size_mb should not be called when disabled"),
    )
    await initialized_service_with_worker._check_size_failsafe()
    initialized_service_with_worker.get_live_data_size_mb.assert_not_called()


async def test_worker_continues_after_enqueue_error(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """Worker processes subsequent items even if an enqueued coroutine raises."""
    completed: list[int] = []

    async def failing_coro() -> None:
        raise ValueError("intentional failure")

    async def succeeding_coro() -> None:
        completed.append(1)

    initialized_service_with_worker.enqueue(failing_coro())
    initialized_service_with_worker.enqueue(succeeding_coro())

    await join_write_queue(initialized_service_with_worker)
    assert completed == [1]


async def test_close_remaining_items_closes_coroutines_and_cancels_futures(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """Remaining queue items have their coroutines closed and futures cancelled."""
    queue = initialized_service_with_worker.write_queue.queue
    assert queue is not None

    async def sentinel_coro() -> int:
        return 99

    coro1 = sentinel_coro()
    coro2 = sentinel_coro()
    future1: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    future2: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    # Bypass submit() — put items directly so the worker doesn't consume them
    worker_task = initialized_service_with_worker.write_queue.worker
    assert worker_task is not None
    worker_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker_task
    initialized_service_with_worker.write_queue.worker = None

    queue.put_nowait((coro1, future1))
    queue.put_nowait((coro2, future2))

    initialized_service_with_worker.write_queue.close_remaining_items(queue)

    assert future1.cancelled()
    assert future2.cancelled()
    assert queue.empty()


async def test_on_shutdown_closes_remaining_items_when_join_interrupted(
    service: DatabaseService,
) -> None:
    """When queue.join() is interrupted, remaining coroutines are closed in finally."""
    queue: asyncio.Queue[WriteQueueItem] = asyncio.Queue(maxsize=100)
    service.write_queue.queue = queue

    async def noop_coro() -> None:
        pass

    future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    queue.put_nowait((noop_coro(), future))
    queue.put_nowait((noop_coro(), None))

    async def stuck_worker() -> None:
        await asyncio.Event().wait()

    service.write_queue.worker = asyncio.create_task(stuck_worker())

    shutdown_task = asyncio.create_task(service.on_shutdown())
    await asyncio.sleep(0.05)
    shutdown_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await shutdown_task

    assert service.write_queue.worker is None
    assert future.cancelled()


class TestQueueUnavailableErrorMessage:
    """``submit()``/``enqueue()`` distinguish pre-init from post-teardown when the queue is gone.

    ``write_queue.queue`` is ``None`` both before ``on_initialize()`` creates it and after a
    teardown path detaches it. Resource status cannot tell the two apart — an ``on_initialize()``
    failure lands in ``FAILED``/``CRASHED`` with no teardown having run — so the message is
    driven by ``WriteQueue.detached``, the flag ``detach_write_queue()`` sets, instead.
    """

    async def test_submit_before_initialize(self, service: DatabaseService) -> None:
        assert service.write_queue.queue is None

        with pytest.raises(WriteQueueUnavailableError, match=r"submit\(\) called before on_initialize\(\)"):
            await service.submit(async_noop())

    def test_enqueue_before_initialize(self, service: DatabaseService) -> None:
        assert service.write_queue.queue is None

        with pytest.raises(WriteQueueUnavailableError, match=r"enqueue\(\) called before on_initialize\(\)"):
            service.enqueue(async_noop())

    @pytest.mark.parametrize("status", [ResourceStatus.FAILED, ResourceStatus.CRASHED])
    async def test_failed_initialization_still_reports_before_initialize(
        self, service: DatabaseService, status: ResourceStatus
    ) -> None:
        """An ``on_initialize()`` failure never created the queue, so teardown is not the cause.

        Lifecycle handling drops the service into ``FAILED``/``CRASHED`` when ``on_initialize()``
        raises (schema validation, migrations, connection setup — all of which run before the
        queue exists). Reporting that as "called after shutdown" would hide a startup failure.
        """
        service._status = status

        with pytest.raises(WriteQueueUnavailableError, match=r"submit\(\) called before on_initialize\(\)"):
            await service.submit(async_noop())
        with pytest.raises(WriteQueueUnavailableError, match=r"enqueue\(\) called before on_initialize\(\)"):
            service.enqueue(async_noop())

    async def test_after_on_shutdown_reports_after_shutdown(
        self, initialized_service_with_worker: DatabaseService
    ) -> None:
        service = initialized_service_with_worker
        await service.on_shutdown()

        assert service.write_queue.queue is None
        with pytest.raises(WriteQueueUnavailableError, match=r"submit\(\) called after shutdown"):
            await service.submit(async_noop())
        with pytest.raises(WriteQueueUnavailableError, match=r"enqueue\(\) called after shutdown"):
            service.enqueue(async_noop())

    async def test_failed_restart_reports_before_initialize_not_stale_teardown(
        self, initialized_service_with_worker: DatabaseService
    ) -> None:
        """A restart that fails before creating a queue must not report the previous teardown.

        ``on_initialize()`` clears the teardown flag up front precisely so this second failure
        is diagnosed as a startup failure rather than as a call after the first shutdown.
        """
        service = initialized_service_with_worker
        await service.on_shutdown()
        assert service.write_queue.detached is True

        with (
            patch.object(service, "run_migrations", side_effect=sqlite3.OperationalError("boom")),
            pytest.raises(sqlite3.OperationalError),
        ):
            await service.on_initialize()

        assert service.write_queue.queue is None
        with pytest.raises(WriteQueueUnavailableError, match=r"enqueue\(\) called before on_initialize\(\)"):
            service.enqueue(async_noop())


def test_write_queue_progress_count_starts_at_zero(service: DatabaseService) -> None:
    assert service.write_queue.progress_count == 0


async def test_successful_write_advances_write_progress(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """Each job that returns without raising advances the counter, whether submitted or enqueued."""
    before = initialized_service_with_worker.write_queue.progress_count

    await initialized_service_with_worker.submit(async_noop())
    initialized_service_with_worker.enqueue(async_noop())
    await join_write_queue(initialized_service_with_worker)

    assert initialized_service_with_worker.write_queue.progress_count == before + 2


async def test_failed_write_does_not_advance_write_progress(
    initialized_service_with_worker: DatabaseService,
) -> None:
    """A job that raises leaves the counter where it was, whether submitted or enqueued."""

    async def failing_coro() -> None:
        raise ValueError("intentional failure")

    before = initialized_service_with_worker.write_queue.progress_count

    with pytest.raises(ValueError, match="intentional failure"):
        await initialized_service_with_worker.submit(failing_coro())
    initialized_service_with_worker.enqueue(failing_coro())
    await join_write_queue(initialized_service_with_worker)

    assert initialized_service_with_worker.write_queue.progress_count == before
