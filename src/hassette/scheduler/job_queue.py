import heapq
import typing
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from hassette_wire import LogLevel, ScheduleStatus
from whenever import ZonedDateTime

from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.scheduler.triggers import counts_elapsed_time

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.scheduler.classes import Job

T = TypeVar("T")

__all__ = ["HeapQueue", "ScheduledJobQueue"]

CLOCK_STEP_SECONDS = 1.0
"""How far the wall clock must move against elapsed time to count as a system clock change.

The scheduler works in whole seconds, and the two readings always differ slightly: they aren't taken at the same
instant, and NTP speeds the wall clock up or slows it down to correct small errors."""


class ScheduledJobQueue(Resource):
    """Encapsulates the scheduler heap.

    Every method is synchronous and runs on the event loop, so no two can interleave and the heap needs no lock.
    """

    _queue: "HeapQueue[Job]"
    """The heap queue of scheduled jobs."""

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        self._queue = HeapQueue()

    async def on_initialize(self) -> None:
        """Mark the queue ready; it has nothing to set up."""
        mark_ready(self, reason="Queue ready")

    @property
    def config_log_level(self) -> LogLevel:
        """Log level from ``logging.scheduler_service``."""
        return self.hassette.config.logging.scheduler_service

    def add(self, job: "Job") -> None:
        """Add a job to the queue.

        The due-time heap must contain only jobs with a concrete automatic occurrence —
        rejects any job that is not ``SCHEDULED`` or lacks a concrete ``next_run`` or
        ``fire_at`` before ever touching the heap, so a waiting/completed/manual job can never corrupt heap
        comparisons with a missing timestamp.

        The ``_dequeued`` flag is re-checked here, with the push, to guard against a removal
        landing at any await point after the entry-level check in ``dispatch_and_log``.

        Raises:
            ValueError: If ``job.schedule_status`` is not ``SCHEDULED``, or ``job.next_run``
                or ``job.fire_at`` is ``None``.
        """
        if job.schedule_status is not ScheduleStatus.SCHEDULED or job.next_run is None or job.fire_at is None:
            raise ValueError(
                f"Cannot enqueue job {job.name!r}: only SCHEDULED jobs with a concrete "
                f"next_run and fire_at may enter the heap (schedule_status={job.schedule_status!r}, "
                f"next_run={job.next_run!r}, fire_at={job.fire_at!r})"
            )

        if job._dequeued:
            self.logger.debug("Job %s was dequeued during re-enqueue window; skipping push", job)
            return
        job._elapsed_due = None
        if counts_elapsed_time(job.trigger):
            clock = self.hassette.clock
            job._elapsed_due = clock.monotonic() + (job.fire_at - clock.now())
        self._queue.push(job)

        if job.fire_at != job.next_run:
            self.logger.debug(
                "Queued job %s for next_run=%s (fire_at=%s, jitter=%ss)",
                job,
                job.next_run,
                job.fire_at,
                job.jitter,
            )
        else:
            self.logger.debug("Queued job %s for %s", job, job.next_run)

    def correct_for_clock_change(self) -> list["Job"]:
        """Move every queued job that counts elapsed time to the clock time its wait now ends at.

        A system clock change leaves such a job's ``fire_at`` wrong by the size of the change. Each job is compared
        with its own ``_elapsed_due``, so one added after the change, whose times are already right, stays put.
        Moves are whole seconds, the scheduler's resolution, and a job less than ``CLOCK_STEP_SECONDS`` out is left
        alone.

        Returns:
            The jobs that moved. Empty when the clock hasn't changed.
        """
        now, elapsed = self.hassette.clock.now(), self.hassette.clock.monotonic()
        moved: list[Job] = []
        for job in self._queue:
            if job._elapsed_due is None or job.fire_at is None:
                continue
            due = now + (job._elapsed_due - elapsed)
            shift = (due - job.fire_at).total("seconds")
            if abs(shift) >= CLOCK_STEP_SECONDS:
                job._move_by(round(shift))
                moved.append(job)
        if moved:
            self._queue.restore_order()
        return moved

    def pop_due_and_peek_next(self, reference_time: ZonedDateTime) -> tuple[list["Job"], ZonedDateTime | None]:
        """Pop all due jobs and return the next run time."""
        due_jobs: list[Job] = []

        current_time = reference_time
        while (candidate := self._queue.peek()) is not None:
            # Heap invariant, enforced by add(): every enqueued job has a concrete fire_at.
            if candidate.fire_at is None:
                raise RuntimeError(f"Enqueued job {candidate!r} has no fire_at; add() must reject such jobs")
            if candidate.fire_at > current_time:
                break

            due_jobs.append(self._queue.pop())
            current_time = self.hassette.clock.now()

        upcoming = self._queue.peek()
        next_run = upcoming.fire_at if upcoming else None

        if due_jobs:
            self.logger.debug("Dequeued %d due jobs", len(due_jobs))

        return due_jobs, next_run

    def peek_fire_time(self) -> ZonedDateTime | None:
        """Return the earliest ``fire_at`` on the heap, or ``None`` when it is empty."""
        upcoming = self._queue.peek()
        return upcoming.fire_at if upcoming else None

    def remove_job(self, job: "Job") -> bool:
        """Remove a specific job from the heap if it is there.

        Not to be confused with ``SchedulerService.remove_job``, which performs the full
        registry+heap+guard+persistence removal operation.

        Returns:
            True if the job was found and removed, False otherwise.
        """
        removed = self._queue.remove_item(job)
        if removed:
            self.logger.debug("Removed job: %s", job)
        else:
            self.logger.debug("Job not found in queue, cannot remove: %s", job)
        return removed

    def get_all(self) -> list["Job"]:
        """Return a snapshot of all queued jobs (non-destructive)."""
        return list(self._queue)


@dataclass
class HeapQueue(Generic[T]):
    _queue: list[T] = field(default_factory=list)

    def __iter__(self) -> Iterator[T]:
        """Iterate over all items in the queue (unordered)."""
        return iter(self._queue)

    def push(self, item: T) -> None:
        """Push an item onto the queue."""
        heapq.heappush(self._queue, item)  # pyright: ignore[reportArgumentType]

    def pop(self) -> T:
        """Pop the next item from the queue."""
        return heapq.heappop(self._queue)  # pyright: ignore[reportArgumentType]

    def peek(self) -> T | None:
        """Peek at the next item without removing it.

        Returns:
            T | None: The next item in the queue, or None if the queue is empty
        """
        return self._queue[0] if self._queue else None

    def restore_order(self) -> None:
        """Rebuild the heap after items' ordering keys changed in place."""
        heapq.heapify(self._queue)  # pyright: ignore[reportArgumentType]

    def remove_item(self, item: T) -> bool:
        """Remove a specific item from the queue if present, by identity.

        Identity-based, not ``in``/``__eq__``: ``Job.__eq__`` compares ``sort_index``, and removal
        must target this exact object, which may be a waiting/completed/manual job that was never
        on the heap.
        """
        for index, candidate in enumerate(self._queue):
            if candidate is item:
                del self._queue[index]
                self.restore_order()
                return True
        return False
