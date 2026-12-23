"""Integration tests for TaskBucket.

Tests that create a task with plain ``asyncio.create_task`` do it inside ``use_task_bucket``: the loop's task
factory admits only a task whose context names a bucket.
"""

import asyncio
import concurrent.futures
import contextlib
from unittest.mock import patch

import pytest

from hassette import context as ctx
from hassette.task_bucket import TaskBucket
from hassette.testing._harness import collect_unretrieved_task_failures
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS


async def sleeper():
    try:
        await asyncio.sleep(10)  # long sleep; will be cancelled
    except asyncio.CancelledError:
        # simulate well-behaved cleanup
        await asyncio.sleep(0)
        raise


async def test_cancel_all_cancels_cooperative_tasks(bucket: TaskBucket):
    """cancel_all cooperatively stops tracked tasks."""
    with ctx.use_task_bucket(bucket):
        cooperative_task = asyncio.create_task(sleeper(), name="cooperative")
    await asyncio.sleep(0)  # let it start

    assert len(bucket) >= 1, f"bucket should track at least one task, tracks {len(bucket)}"

    await bucket.cancel_all()

    loop = asyncio.get_running_loop()
    current_time = loop.time()
    cancellation_deadline = current_time + bucket.config_cancel_timeout + 0.5
    while not cooperative_task.done() and current_time < cancellation_deadline:
        await asyncio.sleep(0.01)
        current_time = loop.time()

    assert cooperative_task.done(), f"task should be done after cancel_all, is {cooperative_task._state}"
    assert cooperative_task.cancelled(), "task should be cancelled after cancel_all"


async def boom(event: asyncio.Event):
    await asyncio.sleep(0)
    event.set()
    raise RuntimeError("boom")


async def test_unretrieved_crash_reaches_the_failure_sink(bucket: TaskBucket):
    """A crashed task nobody awaited is reported through the harness's loop exception handler (spec 170 D4)."""
    task_started = asyncio.Event()
    reported: list[BaseException] = []
    hassette = bucket.hassette
    hassette.failure_sink = lambda _owner, exc: reported.append(exc)

    try:
        with ctx.use_task_bucket(bucket):
            crashing_task = asyncio.create_task(boom(task_started), name="exploder")
        await task_started.wait()
        await asyncio.wait([crashing_task])
        del crashing_task

        await collect_unretrieved_task_failures()

        assert [str(exc) for exc in reported] == ["boom"]
    finally:
        hassette.failure_sink = None


async def stubborn(event: asyncio.Event):
    loop = asyncio.get_running_loop()
    end = loop.time() + 1  # longer than bucket timeout
    while loop.time() < end:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(0.01)
    event.set()


async def test_stubborn_task_survives_cancel_all(bucket: TaskBucket):
    """Tasks that ignore cancellation finish on their own terms after cancel_all."""
    stubborn_task_finished = asyncio.Event()
    with ctx.use_task_bucket(bucket):
        stubborn_task_handle = asyncio.create_task(stubborn(stubborn_task_finished), name="stubborn")

    assert len(bucket) >= 1, f"bucket should track at least one task, tracks {len(bucket)}"

    await asyncio.sleep(0)

    await bucket.cancel_all()
    await stubborn_task_finished.wait()
    await asyncio.sleep(0)

    assert stubborn_task_handle.done()
    assert not stubborn_task_handle.cancelled()


async def test_factory_tracks_create_task_in_a_bucket_context(bucket: TaskBucket):
    """The task factory admits a plain asyncio.create_task made where a bucket is current."""
    rogue_task_started = asyncio.Event()

    async def rogue():
        bucket.post_to_loop(rogue_task_started.set)
        await asyncio.sleep(10)

    with ctx.use_task_bucket(bucket):
        rogue_task_handle = asyncio.create_task(rogue(), name="rogue")
    await asyncio.sleep(0)
    await rogue_task_started.wait()
    assert len(bucket) >= 1, f"bucket should track at least one task, tracks {len(bucket)}"

    await bucket.cancel_all()
    assert rogue_task_handle.done(), f"task should be done after cancel_all, is {rogue_task_handle._state}"
    assert rogue_task_handle.cancelled(), "task should be cancelled after cancel_all"


async def test_post_to_loop_passes_keyword_arguments_to_callable(bucket: TaskBucket) -> None:
    """post_to_loop forwards keyword arguments to the callable instead of to call_soon_threadsafe."""
    received: asyncio.Future[tuple[int, str]] = asyncio.get_running_loop().create_future()

    def record(x: int, *, context: str) -> None:
        received.set_result((x, context))

    await asyncio.to_thread(bucket.post_to_loop, record, 1, context="mine")

    assert await asyncio.wait_for(received, timeout=HANG_GUARD_TIMEOUT_SECONDS) == (1, "mine")


async def test_run_sync_raises_inside_loop(bucket: TaskBucket) -> None:
    """run_sync rejects being invoked inside the running event loop."""

    async def sample_coroutine():
        return 42

    with pytest.raises(RuntimeError):
        bucket.run_sync(sample_coroutine())


async def test_run_sync_drives_coroutine_from_worker_thread(bucket: TaskBucket) -> None:
    """run_sync bridges a coroutine from a worker thread onto the running loop and returns its result.

    This is the path every sync facade (api/bus/scheduler/entity) depends on: a sync caller
    off the loop thread drives an async method to completion via run_coroutine_threadsafe.
    Calling through asyncio.to_thread is what makes the run_sync loop-guard pass instead of raise.
    """

    async def add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    result = await asyncio.to_thread(bucket.run_sync, add(2, 3))
    assert result == 5


async def test_pending_task_names_returns_sorted_deterministic_snapshot(bucket: TaskBucket):
    """pending_task_names() is a synchronous, sorted snapshot of pending task names."""
    gate = asyncio.Event()

    async def sleeper():
        await gate.wait()

    task_b = bucket.spawn(sleeper(), name="evidence-task-b")
    task_a = bucket.spawn(sleeper(), name="evidence-task-a")

    names = bucket.pending_task_names()
    assert "evidence-task-a" in names
    assert "evidence-task-b" in names
    assert names == tuple(sorted(names)), "names must come back in deterministic sorted order"

    gate.set()
    await asyncio.gather(task_a, task_b)

    assert "evidence-task-a" not in bucket.pending_task_names()
    assert "evidence-task-b" not in bucket.pending_task_names()


async def test_cancel_all_returns_names_still_pending(bucket: TaskBucket):
    """cancel_all() returns the deterministic names of tasks still pending after its bounded wait."""
    stubborn_finished = asyncio.Event()
    with ctx.use_task_bucket(bucket):
        stubborn_task = asyncio.create_task(stubborn(stubborn_finished), name="stubborn-evidence")

    await asyncio.sleep(0)

    pending_names = await bucket.cancel_all(timeout=0.5)

    assert pending_names == ("stubborn-evidence",)

    await stubborn_finished.wait()
    await asyncio.sleep(0)
    assert stubborn_task.done()


async def test_run_sync_timeout_zero_fails_immediately(bucket: TaskBucket) -> None:
    """timeout_seconds=0 fails immediately instead of falling back to the config default.

    Guards the ``if timeout_seconds is NOT_PROVIDED`` semantics: an explicit 0 is a real value,
    not the sentinel, so it must not be replaced by the (non-zero) configured default.
    """

    async def never_returns() -> None:
        await asyncio.sleep(100)

    with pytest.raises(concurrent.futures.TimeoutError):
        await asyncio.to_thread(bucket.run_sync, never_returns(), timeout_seconds=0)


async def test_run_sync_timeout_none_blocks_past_config_default(bucket: TaskBucket) -> None:
    """timeout_seconds=None blocks past the configured default instead of being capped by it.

    Guards `run_sync`'s `NOT_PROVIDED`-sentinel default: an explicit `None` is `run_sync`'s own
    genuine "block forever" (matching `concurrent.futures.Future.result(timeout=None)`), not the
    "use the config default" meaning `None` had before the sentinel flip. If `None` were still
    treated as "unspecified," this coroutine would be timed out well before it completes. The
    config default is patched down to a fraction of the coroutine's real delay so the assertion
    is meaningful without a slow test.
    """
    release = asyncio.Event()

    async def waits_past_default() -> int:
        await asyncio.wait_for(release.wait(), timeout=5)
        return 1

    async def set_release_soon() -> None:
        await asyncio.sleep(0.2)
        release.set()

    asyncio.create_task(set_release_soon(), name="release-soon")  # noqa: RUF006

    with patch.object(bucket.hassette.config.lifecycle, "run_sync_timeout_seconds", 0.05):
        result = await asyncio.to_thread(bucket.run_sync, waits_past_default(), timeout_seconds=None)
    assert result == 1


async def test_run_sync_omitted_timeout_uses_config_default(bucket: TaskBucket) -> None:
    """Omitting timeout_seconds (the NOT_PROVIDED default) times out at the configured value.

    The mirror of `test_run_sync_timeout_none_blocks_past_config_default`: proves the sentinel
    default still reaches the config-default branch, not `None`'s new "block forever" meaning.
    """

    async def never_returns() -> None:
        await asyncio.sleep(100)

    with (
        patch.object(bucket.hassette.config.lifecycle, "run_sync_timeout_seconds", 0.05),
        pytest.raises(concurrent.futures.TimeoutError),
    ):
        await asyncio.to_thread(bucket.run_sync, never_returns())
