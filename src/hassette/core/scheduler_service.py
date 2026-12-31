import asyncio
import typing
from typing import ClassVar

from hassette_wire import LogLevel, ScheduleStatus
from whenever import ZonedDateTime

from hassette.bus import Bus
from hassette.context import use
from hassette.core.bus_service import BusService
from hassette.core.command_executor import CommandExecutor
from hassette.core.database.service import DatabaseService
from hassette.core.registration import ScheduledJobRegistration
from hassette.core.registration_ids import require_storable_key
from hassette.core.scheduler_dispatch import SchedulerDispatchMixin
from hassette.core.sync_executor_service import SyncExecutorService
from hassette.dispatch_slots import CURRENT_DISPATCH_SLOT
from hassette.exceptions import JobRemovedError, SchedulerStoppedError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_not_ready, mark_ready
from hassette.resources.service import Service
from hassette.scheduler.job_queue import _ScheduledJobQueue
from hassette.types.enums import Topic
from hassette.utils.func_utils import callable_stable_name, describe_predicate
from hassette.utils.serialization import safe_json_serialize

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.scheduler.classes import Job


class SchedulerService(SchedulerDispatchMixin, Service):
    """Service that manages scheduled jobs."""

    depends_on: ClassVar[list[type[Resource]]] = [DatabaseService, SyncExecutorService, BusService, CommandExecutor]
    """``CommandExecutor`` is a start need: jobs register through its running write loop. It stops after this service
    through the root's foundation stage."""
    required: ClassVar[bool] = True

    bus: Bus
    """Event bus for the ``APP_LOAD_COMPLETED`` listener that clears stale job timing."""

    _job_queue: "_ScheduledJobQueue"
    """Queue of scheduled jobs."""

    _sleep_task: "asyncio.Task[None] | None"
    """The task ``serve()`` is waiting on while it sleeps on the clock; ``kick()`` cancels it. ``None`` while
    ``serve()`` is awake."""

    _dispatches_started: int
    """How many due jobs ``serve()`` has spawned a dispatch for; the harness reads it to count fired jobs."""

    _executor: "CommandExecutor"
    """Command executor for running jobs and persisting registration/execution records."""

    _jobs_by_id: dict[int, "Job"]
    """Service-level live registry: the authority for live runtime existence and O(1) API
    lookup, independent of heap membership. Populated only after persistence assigns
    ``db_id`` (see ``add_job()``); mutated only through identity-checked helpers
    (``deregister_job()``) since a stale ``Job`` can share
    a ``db_id`` with a freshly re-registered live job (the upsert reuses the natural-key row).
    """

    @property
    def config_log_level(self) -> LogLevel:
        """Return the configured ``logging.scheduler_service`` log level."""
        return self.hassette.config.logging.scheduler_service

    def __init__(self, hassette: "Hassette", *, executor: "CommandExecutor", parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        self._executor = executor
        self.bus = self.add_child(Bus)
        self._job_queue = self.add_child(_ScheduledJobQueue)
        self._sleep_task = None
        self._dispatches_started = 0
        self._jobs_by_id = {}

    async def before_initialize(self) -> None:
        """Wait until the database and session are ready before the scheduler initializes."""
        await self.hassette.ready_event.wait()

    async def on_initialize(self) -> None:
        """Subscribe to ``APP_LOAD_COMPLETED`` to clear timing left on job rows not registered this session."""
        self.bus.on(
            topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED,
            handler=self.on_app_load_completed,
            name="hassette.scheduler_service.on_app_load_completed",
        )

    async def on_app_load_completed(self) -> None:
        """Clear ``next_run``/``fire_at``/``jitter`` on every job row outside the live registry.

        ``_jobs_by_id`` holds every job registered this session, framework jobs included, so the
        rows outside it belong to removed or stopped apps, or to jobs not re-registered. A job registered
        after the snapshot queues its row write behind this UPDATE, so it keeps its timing.
        """
        await self._executor.clear_stale_job_timing(list(self._jobs_by_id))

    async def serve(self) -> None:
        """Run the scheduler forever, processing jobs as they become due."""
        mark_ready(self, reason="Scheduler started")

        while True:
            if self.shutdown_event.is_set():
                mark_not_ready(self, reason="Hassette is shutting down")
                self.logger.debug("Scheduler exiting")
                return

            # Invariant: nothing here suspends between popping the heap and creating the sleep task. A due job is
            # therefore always either on the heap or a pending dispatch in this service's bucket, and a kick() can
            # only land while serve() waits on its sleep task.
            # HassetteHarness's settle check (has_due_job + pending_work) relies on this.
            if moved := self._job_queue.correct_for_clock_change():
                self.logger.info(
                    "The system clock changed or the machine slept; moved the next run of %d delay and interval job(s)",
                    len(moved),
                )
                self.task_bucket.spawn(self.persist_moved_jobs(moved), name="scheduler:persist_moved_jobs")
            due_jobs, next_run_time = self._job_queue.pop_due_and_peek_next(self.hassette.clock.now())

            for job in due_jobs:
                self.task_bucket.spawn(self.dispatch_and_log(job), name=f"scheduler:dispatch_scheduled_job:{job.name}")
            self._dispatches_started += len(due_jobs)

            await self.sleep(next_run_time)

    async def persist_moved_jobs(self, jobs: "list[Job]") -> None:
        """Store the new times of ``jobs``, which a system clock change moved, skipping any removed since."""
        for job in jobs:
            if not job._dequeued:
                await self.persist_schedule_status(job)

    @property
    def dispatches_started(self) -> int:
        """How many due jobs ``serve()`` has spawned a dispatch for since this service was built."""
        return self._dispatches_started

    def has_due_job(self, now: ZonedDateTime) -> bool:
        """Whether the heap holds a job whose fire time is at or before ``now``."""
        next_fire = self._job_queue.peek_fire_time()
        return next_fire is not None and next_fire <= now

    def next_fire_time(self) -> ZonedDateTime | None:
        """The earliest fire time on the heap, or ``None`` when it is empty."""
        return self._job_queue.peek_fire_time()

    def pending_work(self) -> list[asyncio.Task[object]]:
        """Pending tasks in this service's bucket other than ``serve()`` and its sleep.

        That is dispatches, plus manual triggers spawned here. The sleep task is
        excluded because the loop's task factory adds tasks made with ``asyncio.create_task`` to the bucket too.
        """
        return [
            task
            for task in self.task_bucket.pending_tasks()
            if task is not self._serve_task and task is not self._sleep_task
        ]

    async def sleep(self, next_run_time: ZonedDateTime | None = None) -> None:
        """Sleep on the instance clock toward ``next_run_time``, or until ``kick()`` cancels the sleep.

        Can return early (see ``Clock.sleep_until``); ``serve()`` loops and works out what is due each time.

        Args:
            next_run_time: The heap's next fire time, or ``None`` to sleep until kicked.
        """
        if next_run_time is not None:
            self.logger.debug("Next job scheduled at %s", next_run_time)
        sleep_task = asyncio.create_task(self.hassette.clock.sleep_until(next_run_time), name="scheduler:sleep")
        self._sleep_task = sleep_task
        try:
            # asyncio.wait, not await: a kick cancels sleep_task, which must wake serve() rather than cancel it.
            await asyncio.wait([sleep_task])
        except asyncio.CancelledError:
            sleep_task.cancel()
            self.logger.debug("Scheduler sleep cancelled")
            raise
        finally:
            self._sleep_task = None

        # Any cancel of the sleep task alone is a wake, whoever issued it; serve() re-reads the heap either way.
        if sleep_task.cancelled():
            self.logger.debug("Scheduler woke up due to kick")
        else:
            sleep_task.result()
            self.logger.debug("Scheduler woke up from its sleep")

    def add_job(self, job: "Job", registration: ScheduledJobRegistration) -> None:
        """Register the job synchronously: assign its db_id, add it to the live registry, then enqueue if due.

        ``registration`` is ``build_registration(job)``, built by the caller before it changed any state.

        1. Assign ``db_id`` and queue the row's upsert in issue order (``CommandExecutor.register_job``).
           The id is allocated even when the database isn't running, so every job enters the job registry.
        2. Add the job to ``_jobs_by_id`` — the service-level live registry, independent of
           heap membership.
        3. Enqueue only when ``job.schedule_status is ScheduleStatus.SCHEDULED``. A waiting,
           completed, or manual-only job is registered and addressable but never touches the
           heap — ``_ScheduledJobQueue.add()`` rejects any other status. Neither does a job
           whose owner is stopping (``enqueue_job``).
        """
        db_id = self._executor.register_job(registration)
        job.mark_registered(db_id)
        self._jobs_by_id[db_id] = job
        if job.schedule_status is ScheduleStatus.SCHEDULED:
            self.enqueue_job(job)

    def build_registration(self, job: "Job") -> ScheduledJobRegistration:
        """Build the ``ScheduledJobRegistration`` for ``job``.

        Runs user-extensible trigger and predicate descriptions (``trigger_detail()``, ``trigger_label()``,
        ``summarize()``) and checks the stored instance name, so it raises before a registration changes any state.
        Trigger type dispatch uses the TriggerProtocol methods exclusively; non-protocol triggers are rejected by
        ``Scheduler.schedule()`` before reaching this path.
        """
        source_location = job.source_location
        registration_source: str | None = job.registration_source or None
        trigger = job.trigger
        if trigger is not None:
            trigger_type: str = trigger.trigger_db_type()
            trigger_label: str = trigger.trigger_label()
            trigger_detail: str | None = trigger.trigger_detail()
        else:
            # A manual-only job registered via Scheduler.register() — no trigger at all.
            # "manual" is reserved for this path; custom triggers use trigger_db_type()'s
            # own "custom" value instead.
            trigger_type = "manual"
            trigger_label = "Manual only"
            trigger_detail = None

        predicate_description: str | None = None
        human_description: str | None = None
        if job.predicate is not None:
            predicate_description = describe_predicate(job.predicate)
            if hasattr(job.predicate, "summarize"):
                human_description = job.predicate.summarize()  # pyright: ignore[reportFunctionMemberAccess]
            else:
                human_description = callable_stable_name(job.predicate)

        registration = ScheduledJobRegistration(
            app_key=job.app_key,
            instance_name=job.instance_name,
            job_name=job.name,
            handler_method=getattr(job.job, "__qualname__", str(job.job)),
            trigger_type=trigger_type,
            trigger_label=trigger_label,
            trigger_detail=trigger_detail,
            args_json=safe_json_serialize(list(job.args)),
            kwargs_json=safe_json_serialize(job.kwargs),
            source_location=source_location,
            registration_source=registration_source,
            source_tier=job.source_tier,
            group=job.group,
            mode=job.mode,
            predicate_description=predicate_description,
            human_description=human_description,
            schedule_status=job.schedule_status,
            schedule_status_reason=job.schedule_status_reason,
            next_run=job.next_run.timestamp() if job.next_run is not None else None,
            fire_at=job.fire_at.timestamp() if job.fire_at is not None else None,
            jitter=job.jitter,
        )
        require_storable_key(registration)
        return registration

    async def get_all_jobs(self) -> list["Job"]:
        """Return all live registered jobs across all apps.

        Sourced from ``_jobs_by_id`` — the service-level live registry — not the due-time
        heap, so waiting, completed, and manual-only jobs (which never touch the heap) are
        included alongside scheduled ones. ``_jobs_by_id`` changes only on the event loop thread, so the
        snapshot needs no lock.
        """
        return list(self._jobs_by_id.values())

    async def get_live_job(self, job_id: int) -> "Job":
        """Look up a job in the live registry by its database id.

        Used by the manual-submission route handler (``POST /api/scheduler/jobs/{job_id}/trigger``)
        to find the job to submit. Only looks up and returns the job — the caller is
        responsible for calling ``submit_job()``.

        Args:
            job_id: The job's ``scheduled_jobs.id`` database row id (``Job.db_id``).

        Returns:
            The matching Job from the live registry, regardless of its ``schedule_status``.

        Raises:
            ValueError: If no job with the given job_id is currently registered — the
                registration was never made, was removed, or the owning app is not running.
        """
        job = self._jobs_by_id.get(job_id)
        if job is None:
            raise ValueError(f"Job {job_id} is not currently triggerable")
        return job

    def _remove_from_live_state(self, job: "Job") -> bool:
        """Synchronous core of the unified removal operation: registry, heap, callbacks.

        Removes ``job`` from the live registry (``_jobs_by_id``, identity-checked via
        ``deregister_job``) first, so no concurrent ``submit_job()`` call can be accepted
        once this returns. Then marks the private ``_dequeued`` flag, removes any heap
        occurrence via ``_ScheduledJobQueue.remove_job``, kicks the
        scheduler when the job was actually heap-resident, and notifies the job's owning
        ``Scheduler`` (``Job.notify_removed``) whether or not the job was on the heap
        (waiting, completed, manual, or already popped by the serve loop) — to prevent dict
        leaks in ``Scheduler._jobs_by_name``/``_jobs_by_group``.

        Every step here runs to completion with no ``await`` point, so a removal's
        no-new-submission and index-cleanup guarantees hold before it returns.

        Args:
            job: The job to remove from live state.

        Returns:
            True if the job was found and removed from the heap, False otherwise.
        """
        self.deregister_job(job)
        removed_from_heap = self._job_queue.remove_job(job)
        if removed_from_heap:
            self.kick()
        # Set _dequeued unconditionally — even when the job was already popped
        # from the heap by the serve loop. This prevents the dispatch race
        # (guard in dispatch_and_log) and makes removal idempotent.
        job._dequeued = True
        job.notify_removed()
        return removed_from_heap

    def remove_job(self, job: "Job") -> bool:
        """The unified removal operation: live state, guard release, and ``removed_at``, all at the call.

        Used by ``Scheduler.remove_job()``/``remove_group()`` and ``Job.remove()``. Removes the job from the
        registry, heap and its scheduler's indexes, then releases its ``ExecutionModeGuard`` — cancelling an active
        ``single``/``restart`` invocation, even one that is removing its own job, and dropping queued triggers so
        parked dispatch tasks unwind (a no-op for ``parallel``, whose guard tracks no invocation). Then queues the
        row's ``removed_at`` write in issue order when the job has a ``db_id``.

        Not to be confused with ``_ScheduledJobQueue.remove_job``, which only touches the heap.

        Args:
            job: The job to remove.

        Returns:
            True if the job was found and removed from the heap, False otherwise.
        """
        removed_from_heap = self._remove_from_live_state(job)
        job.guard.release(job.pending_done)
        if job.db_id is not None:
            self.mark_job_removed(job.db_id)
        return removed_from_heap

    def remove_for_replace(self, job: "Job") -> None:
        """Remove ``job`` because ``if_exists="replace"`` is registering another job under its name.

        Like ``remove_job``, except that an invocation replacing its own job keeps running (#2650,
        ``ExecutionModeGuard.release_keeping_caller``), and no ``removed_at`` is written: the replacement's upsert
        claims the same row.
        """
        self._remove_from_live_state(job)
        job.guard.release_keeping_caller(job.pending_done)

    def mark_job_removed(self, db_id: int) -> None:
        """Queue the ``removed_at`` write for a job's row; see ``CommandExecutor.mark_job_removed``.

        The name reflects the removal terminology used by the public API (``Job.remove()``,
        ``Scheduler.remove_job()``).

        Args:
            db_id: The ``id`` of the ``scheduled_jobs`` row to mark as removed.
        """
        self._executor.mark_job_removed(db_id)

    def deregister_job(self, job: "Job") -> None:
        """Identity-checked removal of ``job`` from the live registry (``_jobs_by_id``).

        No-op when ``job`` has no ``db_id`` yet, or when the registry slot for its ``db_id``
        holds a different object — a stale ``Job`` can share
        a ``db_id`` with a freshly re-registered live job (the upsert reuses the natural-key
        row), so an unconditional pop keyed on ``db_id`` alone could silently unregister the
        live job.

        Args:
            job: The job to remove from the registry.
        """
        if job.db_id is not None and self._jobs_by_id.get(job.db_id) is job:
            del self._jobs_by_id[job.db_id]

    def remove_jobs(self, jobs: "list[Job]") -> None:
        """Remove exactly the given live jobs: heap, registry, guard, and persistence.

        Used by ``Scheduler.remove_all_jobs()`` for owner cleanup — the per-app ``Scheduler``
        already holds its owned jobs in ``_jobs_by_name``, including waiting, completed, and
        manual jobs that were never on the heap, so this targets exactly those objects instead
        of scanning the full registry by owner string, which would only reach heap-resident
        jobs.

        Every job leaves live state before any guard is released, so a guard release can't let
        another of these jobs dispatch.

        Args:
            jobs: The jobs to remove.
        """
        for job in jobs:
            self._remove_from_live_state(job)
        for job in jobs:
            job.guard.release(job.pending_done)
            if job.db_id is not None:
                self.mark_job_removed(job.db_id)

    def submit_job(self, job: "Job") -> None:
        """Submit one manual invocation of ``job``. Fire-and-observe: returns immediately.

        Confirms ``job.db_id`` still maps to the same live object in ``_jobs_by_id`` — an
        identity check, not just a key lookup, for the same stale-``Job`` collision
        reason ``deregister_job()`` documents — then spawns
        ``run_job_with_guard(job, trigger_mode="manual")`` on this service's ``task_bucket``.

        Does not inspect or mutate schedule status, timing, trigger, or predicate, and does
        not preflight ``single`` mode or queue capacity: the job's existing
        ``ExecutionModeGuard`` and telemetry decide suppression, queuing, or dropping exactly
        as they do for an automatic dispatch. Manual submission never touches the job's
        automatic schedule — a pending one-shot or recurring occurrence still fires at its
        own time.

        Args:
            job: The job to submit for manual invocation.

        Raises:
            JobRemovedError: When ``job.db_id`` is ``None`` (never registered) or no longer
                maps to this same live object in the registry (the registration was removed
                — via ``Job.remove()``, ``Scheduler.remove_job()``/``remove_group()``, owner
                shutdown, or ``if_exists="replace"`` — after the caller obtained its handle).
            SchedulerStoppedError: When this service has stopped, or the job's owning app has
                started stopping (``can_start_run``), its ``on_shutdown`` hook included.
                Unlike removal, a submission is new work, so a rejected one must not
                look accepted. Not ``JobRemovedError``: the registration is still live; the
                scheduler is what can no longer run work.
        """
        if job.db_id is None or self._jobs_by_id.get(job.db_id) is not job:
            raise JobRemovedError(job.name, job.db_id)
        if self.task_bucket.shutdown_stage_finished:
            raise SchedulerStoppedError(f"The scheduler has stopped; job {job.name!r} was not submitted")
        if not self.can_start_run(job):
            raise SchedulerStoppedError(
                f"The owner of job {job.name!r} is stopping, or its scheduler isn't running; the job was not submitted"
            )

        # A bus handler may be submitting this job; the job's run must not give up that handler's slot.
        with use(CURRENT_DISPATCH_SLOT, None):
            self.task_bucket.spawn(
                self.run_job_with_guard(job, trigger_mode="manual"),
                name=f"scheduler:manual_trigger:{job.name}",
            )
