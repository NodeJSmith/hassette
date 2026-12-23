"""Unit tests for TaskBucket.

Tests cover the snapshot-semantics and filtering guarantees of
``TaskBucket.pending_tasks()``:

- Returns an empty list for a fresh bucket with no tasks
- Returns only non-completed tasks that are currently running
- Excludes tasks that have already completed
- Excludes tasks that have been cancelled
- Returns a new list (snapshot) each call — not a reference to the internal set

Concurrency bound (``max_tasks``):
- Default is unbounded; when set, only that many spawned coroutines run at once
- Slots are released on completion, failure, and cancellation while waiting

Cross-thread spawn:
- Raises RuntimeError (not hangs) when the event loop is stopped

Cross-thread callbacks (``run_callback_sync``, ``in_loop_thread``):
- The callable runs on the loop thread and its result or exception reaches the calling thread
- A call the loop hasn't started when the timeout expires never runs
- The calling thread's registration source reaches the callable
"""

import asyncio
import threading
from concurrent.futures import Future as CfFuture
from concurrent.futures import TimeoutError as CfTimeout
from unittest.mock import Mock, patch

import pytest

from hassette.core.sync_executor import SyncExecutor
from hassette.task_bucket import TaskBucket
from hassette.utils.source_capture import capture_registration_source
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, async_noop
from tests.support.mock_hassette import make_mock_hassette


@pytest.fixture
def hassette_mock():
    """Minimal Hassette mock sufficient to construct a TaskBucket."""
    return make_mock_hassette()


@pytest.fixture
def bucket(hassette_mock) -> TaskBucket:
    """Fresh TaskBucket with no tasks tracked."""
    return TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor))


async def test_pending_tasks_returns_empty_for_fresh_bucket(bucket: TaskBucket) -> None:
    """A newly-created TaskBucket with no tasks returns an empty list."""
    assert bucket.pending_tasks() == []


async def test_pending_tasks_returns_active_tasks(bucket: TaskBucket) -> None:
    """Tasks that are currently running appear in pending_tasks()."""
    gate = asyncio.Event()

    async def _sleeper() -> None:
        await gate.wait()

    t1 = asyncio.create_task(_sleeper())
    t2 = asyncio.create_task(_sleeper())
    bucket._tasks.add(t1)
    bucket._tasks.add(t2)

    # Yield control so the tasks start executing and block on gate
    await asyncio.sleep(0)

    pending = bucket.pending_tasks()
    assert len(pending) == 2
    assert t1 in pending
    assert t2 in pending

    # Clean up
    gate.set()
    await asyncio.gather(t1, t2, return_exceptions=True)


async def test_pending_tasks_excludes_completed_tasks(bucket: TaskBucket) -> None:
    """Tasks that have completed are not included in pending_tasks()."""

    async def _done() -> None:
        await asyncio.sleep(0)

    t = asyncio.create_task(_done())
    bucket._tasks.add(t)

    # Let the task complete
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert t.done()
    assert t not in bucket.pending_tasks()


async def test_pending_tasks_excludes_cancelled_tasks(bucket: TaskBucket) -> None:
    """Tasks that have been cancelled are not included in pending_tasks()."""

    async def _long_sleep() -> None:
        await asyncio.sleep(100)

    t = asyncio.create_task(_long_sleep())
    bucket._tasks.add(t)

    # Cancel and wait for cancellation to propagate
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t

    assert t.cancelled()
    assert t not in bucket.pending_tasks()


async def test_pending_tasks_returns_snapshot_not_reference(bucket: TaskBucket) -> None:
    """pending_tasks() returns a new list each call, not the internal set.

    This is the snapshot-semantics guarantee: mutating the returned list or
    completing tasks between calls must not affect a previously-returned result.
    """
    gate = asyncio.Event()

    async def _sleeper() -> None:
        await gate.wait()

    t = asyncio.create_task(_sleeper())
    bucket._tasks.add(t)
    await asyncio.sleep(0)

    snapshot = bucket.pending_tasks()
    assert t in snapshot

    # Mark the task as done via cancellation
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t

    # The old snapshot is unchanged
    assert t in snapshot

    # But a fresh call reflects the updated state
    assert t not in bucket.pending_tasks()


class TestSpawnTaskNaming:
    """spawn() should derive a meaningful task name from the coroutine when none is given."""

    @pytest.fixture
    async def spawn_bucket(self, bucket: TaskBucket) -> TaskBucket:
        # _loop_thread_id and loop are already set by make_mock_hassette()
        return bucket

    async def test_spawn_without_name_uses_coroutine_qualname(self, spawn_bucket: TaskBucket) -> None:
        gate = asyncio.Event()

        async def my_important_task() -> None:
            await gate.wait()

        task = spawn_bucket.spawn(my_important_task())
        assert "my_important_task" in task.get_name()

        gate.set()
        await task

    async def test_spawn_with_explicit_name_preserves_it(self, spawn_bucket: TaskBucket) -> None:
        gate = asyncio.Event()

        async def some_coro() -> None:
            await gate.wait()

        task = spawn_bucket.spawn(some_coro(), name="my-custom-name")
        assert task.get_name() == "my-custom-name"

        gate.set()
        await task


class TestCrossThreadSpawnTimeout:
    """Cross-thread spawn raises RuntimeError instead of hanging when the loop is unresponsive."""

    async def test_cross_thread_spawn_timeout_raises_runtime_error(self) -> None:
        """spawn() wraps CfTimeoutError into a descriptive RuntimeError."""
        mock_h = make_mock_hassette()
        mock_h.loop_thread_id = -1  # force cross-thread path
        bucket = TaskBucket(mock_h, sync_executor=Mock(spec=SyncExecutor))

        error: Exception | None = None

        def try_spawn() -> None:
            nonlocal error
            try:
                bucket.spawn(async_noop(), name="doomed-task")
            except RuntimeError as exc:
                error = exc

        with patch.object(CfFuture, "result", side_effect=CfTimeout("timed out")):
            t = threading.Thread(target=try_spawn)
            t.start()
            t.join(timeout=5.0)

        assert not t.is_alive(), "Spawn thread should not hang"
        assert error is not None, "Expected RuntimeError from timed-out cross-thread spawn"
        assert "doomed-task" in str(error)
        assert "timed out" in str(error).lower()


class TestMaxTasks:
    """``max_tasks`` bounds concurrently running spawned work; the default stays unbounded."""

    async def test_default_is_unbounded(self, hassette_mock) -> None:
        bucket = TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor))
        gate = asyncio.Event()
        running = 0

        async def worker() -> None:
            nonlocal running
            running += 1
            await gate.wait()

        tasks = [bucket.spawn(worker()) for _ in range(50)]
        await asyncio.sleep(0)
        assert running == 50

        gate.set()
        await asyncio.gather(*tasks)

    async def test_bounded_limits_concurrently_running_work(self, hassette_mock) -> None:
        bucket = TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor), max_tasks=2)
        gate = asyncio.Event()
        running = 0

        async def worker() -> None:
            nonlocal running
            running += 1
            await gate.wait()

        tasks = [bucket.spawn(worker()) for _ in range(5)]
        await asyncio.sleep(0)

        assert running == 2
        # spawn() is synchronous: every task exists immediately, even those still waiting for a slot.
        assert not any(t.done() for t in tasks)

        gate.set()
        await asyncio.gather(*tasks)
        assert running == 5

    async def test_slot_released_when_task_completes(self, hassette_mock) -> None:
        bucket = TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor), max_tasks=1)
        first_gate = asyncio.Event()
        second_started = asyncio.Event()

        async def first() -> None:
            await first_gate.wait()

        async def second() -> None:
            second_started.set()

        t1 = bucket.spawn(first())
        t2 = bucket.spawn(second())
        await asyncio.sleep(0)
        assert not second_started.is_set()

        first_gate.set()
        await asyncio.wait_for(t2, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert t1.done()
        assert second_started.is_set()

    async def test_slot_released_when_task_fails(self, hassette_mock) -> None:
        bucket = TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor), max_tasks=1)

        async def boom() -> None:
            raise ValueError("boom")

        async def after() -> str:
            return "ran"

        t1 = bucket.spawn(boom())
        t2 = bucket.spawn(after())
        assert await asyncio.wait_for(t2, timeout=HANG_GUARD_TIMEOUT_SECONDS) == "ran"
        with pytest.raises(ValueError, match="boom"):
            await t1

    async def test_cancelling_a_waiting_task_closes_its_coroutine(self, hassette_mock) -> None:
        bucket = TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor), max_tasks=1)
        gate = asyncio.Event()
        started = False

        async def holder() -> None:
            await gate.wait()

        async def waiter() -> None:
            nonlocal started
            started = True

        waiting_coro = waiter()
        t1 = bucket.spawn(holder())
        t2 = bucket.spawn(waiting_coro)
        await asyncio.sleep(0)

        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        assert not started
        assert waiting_coro.cr_frame is None  # closed, so no "never awaited" warning

        # The holder's slot is still held; a new spawn runs only once it is released.
        t3 = bucket.spawn(async_noop())
        await asyncio.sleep(0)
        assert not t3.done()
        gate.set()
        await asyncio.wait_for(asyncio.gather(t1, t3), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    @pytest.mark.parametrize("bad", [0, -1, 1.5, True])
    def test_rejects_invalid_max_tasks(self, hassette_mock, bad: object) -> None:
        with pytest.raises(ValueError, match="max_tasks"):
            TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor), max_tasks=bad)  # pyright: ignore[reportArgumentType]


@pytest.fixture
async def loop_bucket(hassette_mock) -> TaskBucket:
    """TaskBucket whose hassette points at the running loop and this (the loop's) thread."""
    hassette_mock.loop = asyncio.get_running_loop()
    hassette_mock.loop_thread_id = threading.get_ident()
    return TaskBucket(hassette_mock, sync_executor=Mock(spec=SyncExecutor))


class TestRunCallbackSync:
    """``run_callback_sync`` runs a plain callable on the loop thread for a worker thread."""

    async def test_runs_on_the_loop_thread_and_returns_its_result(self, loop_bucket: TaskBucket) -> None:
        loop_thread = threading.get_ident()

        ran_on = await asyncio.to_thread(loop_bucket.run_callback_sync, threading.get_ident)

        assert ran_on == loop_thread

    async def test_raises_the_callables_exception_in_the_calling_thread(self, loop_bucket: TaskBucket) -> None:
        def fail() -> None:
            raise ValueError("from the loop")

        with pytest.raises(ValueError, match="from the loop"):
            await asyncio.to_thread(loop_bucket.run_callback_sync, fail)

    async def test_a_call_not_started_before_the_timeout_never_runs(self, loop_bucket: TaskBucket) -> None:
        ran: list[bool] = []
        errors: list[BaseException] = []

        def call_with_short_timeout() -> None:
            try:
                loop_bucket.run_callback_sync(lambda: ran.append(True), timeout_seconds=0.05)
            except TimeoutError as exc:
                errors.append(exc)

        caller = threading.Thread(target=call_with_short_timeout)
        caller.start()
        caller.join(timeout=5.0)  # blocks the loop, so the scheduled call can't start before the timeout
        await asyncio.sleep(0)  # now let the loop run the withdrawn call

        assert not caller.is_alive()
        assert len(errors) == 1
        assert ran == []

    async def test_the_calling_threads_registration_source_reaches_the_callable(self, loop_bucket: TaskBucket) -> None:
        def register_from_worker() -> tuple[str, str | None]:
            return loop_bucket.run_callback_sync(capture_registration_source)

        source_location, registration_source = await asyncio.to_thread(register_from_worker)

        assert source_location.startswith(__file__)
        assert registration_source is not None
        assert "run_callback_sync" in registration_source


class TestInLoopThread:
    async def test_true_on_the_loop_thread_false_elsewhere(self, loop_bucket: TaskBucket) -> None:
        assert loop_bucket.in_loop_thread()
        assert not await asyncio.to_thread(loop_bucket.in_loop_thread)
