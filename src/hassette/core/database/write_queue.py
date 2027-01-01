"""A single-writer queue that serializes the writes to one SQLite file.

``WriteQueue`` owns a FIFO of write jobs and the one worker task that runs them in order.
Each SQLite file a service writes gets its own instance: ``DatabaseService`` owns one for ``hassette.db``, and
``EntityStore`` owns one for ``hassette-state.db``, so a stall on either file never holds up the other.

Jobs run in exactly the order they were placed. Awaited writes (``submit()``) and never-drop writes
(``enqueue_never_drop()``) join the FIFO at the call even past its capacity, so no write can overtake one issued
before it. The capacity bounds only fire-and-forget ``enqueue()``, which drops a write when the FIFO is full.

The worker owns each job once it starts: a ``submit()`` caller that is cancelled mid-write doesn't cancel the write,
so a job that commits and then updates memory always does both. ``submit()`` bounds the wait for a job to start, and
``close()`` drains the queued jobs, bounded by a timeout, before stopping the worker.

The worker loop, its exit logging and its detach step are module-level functions that take the queue, the same shape
``hassette.core.execution_pipeline``'s functions take ``executor: "CommandExecutor"``.
"""

import asyncio
import typing
from collections import deque
from collections.abc import Coroutine
from typing import Any

from hassette.exceptions import WriteQueueUnavailableError
from hassette.resources.lifecycle import create_lifecycle_task
from hassette.utils.service_utils import cancel_and_drain

if typing.TYPE_CHECKING:
    import logging

    from hassette.resources.base import Resource

WriteQueueItem = tuple[Coroutine[Any, Any, Any], "asyncio.Future[Any] | None"]
"""A queued write: the job, and the future its ``submit()`` caller awaits (``None`` for an unawaited write)."""

QUEUE_DEPTH_WARNING_STEP = 100
"""A number of queued writes: ``enqueue()`` warns of a backlog when the depth after its put is a multiple of this."""


class WriteFifo:
    """The FIFO behind ``WriteQueue``: ``asyncio.Queue``'s consumer side, plus admission past capacity.

    ``asyncio.Queue`` can only refuse or wait when full. Ordered writes must join at the call even past
    ``maxsize``, so this owns its deque. One consumer (the worker) reads it.
    """

    def __init__(self, maxsize: int) -> None:
        self.maxsize = maxsize
        self.items: deque[WriteQueueItem] = deque()
        self.unfinished = 0
        self.not_empty = asyncio.Event()
        self.all_done = asyncio.Event()
        self.all_done.set()

    def qsize(self) -> int:
        """The number of items waiting, including any admitted past capacity."""
        return len(self.items)

    def full(self) -> bool:
        """Whether the FIFO holds its capacity or more; only ``enqueue()`` drops on it."""
        return len(self.items) >= self.maxsize

    def put_nowait(self, item: WriteQueueItem) -> None:
        """Append ``item`` unless the FIFO is at capacity.

        Raises:
            asyncio.QueueFull: The FIFO holds ``maxsize`` items or more.
        """
        if self.full():
            raise asyncio.QueueFull
        self.put_past_capacity(item)

    def put_past_capacity(self, item: WriteQueueItem) -> None:
        """Append ``item`` whatever the FIFO's length.

        ``enqueue_never_drop()`` uses it, so a registration write is never dropped.
        """
        self.items.append(item)
        self.unfinished += 1
        self.all_done.clear()
        self.not_empty.set()

    async def get(self) -> WriteQueueItem:
        """Wait for and pop the oldest item."""
        while not self.items:
            self.not_empty.clear()
            await self.not_empty.wait()
        return self.items.popleft()

    def get_nowait(self) -> WriteQueueItem:
        """Pop the oldest item.

        Raises:
            asyncio.QueueEmpty: The FIFO is empty.
        """
        if not self.items:
            raise asyncio.QueueEmpty
        return self.items.popleft()

    def task_done(self) -> None:
        """Mark one popped item finished; ``join()`` returns once every item put has been marked."""
        if self.unfinished <= 0:
            raise ValueError("task_done() called too many times")
        self.unfinished -= 1
        if self.unfinished == 0:
            self.all_done.set()

    async def join(self) -> None:
        """Wait until every item put has been marked done with ``task_done()``."""
        await self.all_done.wait()


class WriteQueue:
    """Serializes one SQLite file's writes through one FIFO and a single worker task.

    The queue's settings come from ``DatabaseConfig``: ``write_submit_timeout_seconds`` bounds ``submit()``'s
    wait to start, read on each call, and ``start()`` takes the capacity that bounds
    fire-and-forget ``enqueue()``.
    """

    owner: "Resource"
    """The resource whose file this queue writes. Its logger, which names it, carries the queue's log lines, and its
    ``unique_name`` names the worker task."""

    label: str
    """Names the queue's owner in ``WriteQueueUnavailableError`` messages, as in ``"DatabaseService.submit()"``."""

    queue: "WriteFifo | None"
    """Pending jobs. ``None`` before ``start()`` and after a teardown detaches it."""

    worker: "asyncio.Task[None] | None"
    """The task that runs the queued jobs in order."""

    detached: bool
    """Whether a teardown has taken ``queue`` away; see ``detach_write_queue()``."""

    executing_future: "asyncio.Future[Any] | None"
    """Future of the ``submit()`` job the worker is running, if any. Lets ``submit()`` tell a job still waiting in the
    queue (safe to withdraw on timeout) from one already running (whose outcome must be awaited, since it may
    commit)."""

    progress_count: int
    """Monotonic count of completed write work: jobs that returned without raising, plus any batch the owner records
    through ``record_progress()``. Never reset, so a reader compares two readings to tell a busy worker from a stuck
    one."""

    def __init__(self, owner: "Resource", label: str) -> None:
        self.owner = owner
        self.label = label
        self.queue = None
        self.worker = None
        self.detached = False
        self.executing_future = None
        self.progress_count = 0

    @property
    def logger(self) -> "logging.Logger":
        """The owner's logger, read on each use so a logger swapped onto the owner applies here too."""
        return self.owner.logger

    @property
    def is_open(self) -> bool:
        """Whether jobs are accepted: the queue was started and no teardown has detached it."""
        return self.queue is not None

    def start(self, maxsize: int) -> None:
        """Create the queue and start its worker.

        The worker bypasses the loop's task factory, so no ``TaskBucket`` tracks it. A bare
        ``asyncio.create_task()`` would join the bucket named in the starting hook's context, and that bucket's
        task-cancel stage could kill the worker before the owner drains the queue. The owner stops it instead,
        through ``close()`` or ``force_close()``.
        """
        queue = WriteFifo(maxsize)
        self.queue = queue
        self.worker = create_lifecycle_task(
            run_write_queue_worker(self, queue), name=f"write_worker:{self.owner.unique_name}"
        )
        self.worker.add_done_callback(lambda task: report_worker_exit(self, task))

    def record_progress(self) -> None:
        """Count one unit of write work the owner finished outside a queued job, such as a committed batch."""
        self.progress_count += 1

    async def close(self, timeout: float) -> None:
        """Stop accepting jobs, wait up to ``timeout`` for the queued ones, then stop the worker.

        Jobs still queued after the timeout are closed without running, with one ERROR naming the queue and how many
        it abandoned, and their ``submit()`` callers see their futures cancelled.
        """
        queue = detach_write_queue(self)
        try:
            if self.worker is not None and queue is not None:
                await self.drain(queue, timeout)
        finally:
            if self.worker is not None:
                await cancel_and_drain(self.worker)
                self.worker = None
            self.close_remaining_items(queue)

    def force_close(self) -> None:
        """Synchronously cancel the worker and close every queued job, for force-terminal paths that can't await."""
        if self.worker is not None and not self.worker.done():
            self.worker.cancel()
        self.close_remaining_items(detach_write_queue(self))

    async def drain(self, queue: "WriteFifo", timeout: float) -> None:
        """Wait for already-queued jobs to finish, bounded by ``timeout``.

        A dead worker (nobody left to call task_done()) or a wedged one (stuck mid-write) never lets
        ``queue.join()`` complete on its own. Left unbounded it would use up the owner's shutdown budget and leave
        its connections unclosed.

        Args:
            queue: The queue to drain. Already detached, so no new items can arrive while this waits.
            timeout: The drain's bound.
        """
        try:
            async with asyncio.timeout(timeout):
                await queue.join()
        except TimeoutError:
            # qsize() excludes the item the worker already dequeued, which the caller's cancel()
            # abandons too — so it is a floor, not the total.
            self.logger.error(
                "%s write queue did not drain within %.2fs — abandoning %d queued write(s) "
                "plus any write already in flight",
                self.label,
                timeout,
                queue.qsize(),
                extra={"queue": self.label, "abandoned_writes": queue.qsize()},
            )

    def close_remaining_items(self, queue: "WriteFifo | None") -> None:
        """Close any jobs left on ``queue`` without running them, and cancel their futures.

        Called during shutdown to prevent unawaited-coroutine warnings from GC.
        """
        if queue is None:
            return
        closed = 0
        while True:
            try:
                coro, future = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            coro.close()
            if future is not None and not future.done():
                future.cancel()
            queue.task_done()
            closed += 1
        if closed:
            self.logger.debug("Closed %d remaining coroutine(s) from write queue during shutdown", closed)

    async def submit(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """Submit a coroutine for serialized execution and await its result.

        The coroutine joins the FIFO at the call, past its capacity if need be, so it runs after every write issued
        before it and before every write issued after it. The caller is suspended until the coroutine completes.

        ``DatabaseConfig.write_submit_timeout_seconds`` bounds the wait for the worker to start the job. If it expires
        first, the job is withdrawn and ``TimeoutError`` is raised, so the caller may safely retry it. Once the worker
        has started the job it is awaited to completion, because it may commit; a caller that must also bound a wedged
        in-progress job (see ``DatabaseService.update_heartbeat()``) wraps this call in its own timeout.

        Args:
            coro: The coroutine to execute.

        Returns:
            The return value of the coroutine.

        Raises:
            WriteQueueUnavailableError: The queue isn't started, or a teardown detached it.
            TimeoutError: The job never started before the timeout expired.
            Exception: Whatever exception the coroutine raises.
        """
        queue = self.queue
        if queue is None:
            coro.close()
            raise build_queue_unavailable_error(self, "submit")
        timeout = self.owner.hassette.config.database.write_submit_timeout_seconds
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        queue.put_past_capacity((coro, future))
        try:
            # asyncio.wait, unlike wait_for, never cancels the future on timeout, so a write that
            # has already started is left running for the await below.
            await asyncio.wait((future,), timeout=timeout)
        except asyncio.CancelledError:
            future.cancel()
            raise
        timed_out = not future.done()
        # Race-free only because run_write_queue_worker() sets executing_future with no await
        # between dequeuing an item and starting it: a future that is not executing_future here
        # has definitely not started, and cancelling it makes the worker skip it.
        not_started = future is not self.executing_future
        if timed_out and not_started:
            future.cancel()
            raise TimeoutError(f"{self.label} write still queued after {timeout}s — withdrawn without running")
        return await future

    def enqueue_never_drop(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Place a coroutine on the FIFO at the call, past its capacity if need be, without awaiting it.

        For writes whose loss would corrupt the file's meaning, such as a registration row its executions point
        at. The write keeps its place in issue order. An exception it raises goes to ``hassette.report_failure``.
        It is lost only if ``close()`` abandons it at shutdown.

        Raises:
            WriteQueueUnavailableError: The queue isn't started, or a teardown detached it.
        """
        if self.queue is None:
            coro.close()
            raise build_queue_unavailable_error(self, "enqueue_never_drop")
        self.queue.put_past_capacity((coro, None))

    def enqueue(self, coro: Coroutine[Any, Any, Any]) -> bool:
        """Submit a coroutine for fire-and-forget execution.

        Returns immediately. The coroutine is placed on the queue and run by the single worker. An exception it
        raises goes to ``hassette.report_failure``; the worker continues with later jobs. When the FIFO already
        holds its capacity (including writes admitted past it), the job is dropped.

        Args:
            coro: The coroutine to execute.

        Returns:
            True if enqueued successfully, False if dropped due to a full queue.

        Raises:
            WriteQueueUnavailableError: The queue isn't started, or a teardown detached it.
        """
        if self.queue is None:
            coro.close()
            raise build_queue_unavailable_error(self, "enqueue")
        try:
            self.queue.put_nowait((coro, None))
        except asyncio.QueueFull:
            coro.close()
            self.logger.error("DB write queue full (%d items) — dropping fire-and-forget task", self.queue.qsize())
            return False
        qsize = self.queue.qsize()
        if qsize % QUEUE_DEPTH_WARNING_STEP == 0:
            self.logger.warning("DB write queue depth at %d items — potential backlog", qsize)
        return True


async def run_write_queue_worker(write_queue: WriteQueue, queue: "WriteFifo") -> None:
    """Run the jobs on ``queue`` one at a time, in order.

    ``queue`` is passed in rather than read from ``write_queue.queue``: a ``close()`` before the worker's first step
    detaches that attribute, and the worker must still drain the jobs accepted before it.

    Each item is a (coroutine, future) pair. If future is not None, the coroutine's result (or exception) is
    delivered through it. If future is None, any exception is logged and the worker continues.

    The loop runs until cancelled by ``WriteQueue.close()`` or ``force_close()``.
    """
    while True:
        coro, future = await queue.get()
        if future is not None and future.cancelled():
            # The submit() caller timed out or was cancelled while this write was still
            # queued; it has already reported the write as not done, so it must not run.
            write_queue.logger.debug("Skipping withdrawn DB write %s", coro.__qualname__)
            coro.close()
            queue.task_done()
            continue
        write_queue.executing_future = future
        try:
            result = await coro
            write_queue.progress_count += 1
            if future is not None and not future.done():
                future.set_result(result)
        except asyncio.CancelledError:
            # close() bounds its drain, so the worker can be cancelled with an item still
            # executing. close_remaining_items() only reaches items still on the queue, so
            # without this the submit() caller awaiting this future would stay suspended forever.
            if future is not None and not future.done():
                future.cancel()
            raise
        except Exception as exc:  # broad on purpose: runs caller-supplied coroutines, whose errors belong to the caller
            if future is not None and not future.done():
                future.set_exception(exc)
            else:
                write_queue.owner.hassette.report_failure(
                    write_queue.owner, exc, note="raised by an enqueued DB write nobody awaits"
                )
        finally:
            write_queue.executing_future = None
            queue.task_done()


def report_worker_exit(write_queue: WriteQueue, task: "asyncio.Task[None]") -> None:
    """Report an unhandled exception from ``write_queue.worker`` through the failure channel.

    The worker bypasses TaskBucket entirely (see ``WriteQueue.start()``) and the write queue holds it, so the
    loop exception handler never sees its failure. Without this callback, a worker crash (e.g. a ``ValueError``
    from ``queue.task_done()``) would go unreported, and every later ``submit()`` would sit out its full queue
    timeout awaiting a future no worker will ever resolve.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        owner = write_queue.owner
        owner.hassette.report_failure(owner, exc, note=f"the DB write worker for {owner.unique_name} exited")


def detach_write_queue(write_queue: WriteQueue) -> "WriteFifo | None":
    """Take the queue away so ``submit()``/``enqueue()``/``enqueue_never_drop()`` start rejecting, and return it.

    Both teardown paths (``close()``, ``force_close()``) go through here so the detach and the ``detached`` flag
    that records it can never drift apart — see ``build_queue_unavailable_error()`` for what that flag buys. The
    flag is only raised when there was a queue to take, so tearing down a queue that was never started still
    reports the pre-start cause.
    """
    queue, write_queue.queue = write_queue.queue, None
    if queue is not None:
        write_queue.detached = True
    return queue


def build_queue_unavailable_error(write_queue: WriteQueue, method: str) -> WriteQueueUnavailableError:
    """Build the rejection raised when ``write_queue.queue`` is gone.

    The queue is ``None`` both before ``start()`` creates it and after a teardown detaches it, so the message comes
    from ``detached`` -- the flag ``detach_write_queue()`` sets -- rather than from the owner's status. Status
    cannot answer this: an ``on_initialize()`` failure before the queue is created leaves the owner in
    ``FAILED``/``CRASHED`` with no teardown having run, which would otherwise be reported as a post-shutdown call.
    """
    if write_queue.detached:
        return WriteQueueUnavailableError(f"{write_queue.label}.{method}() called after shutdown")
    return WriteQueueUnavailableError(f"{write_queue.label}.{method}() called before on_initialize()")
