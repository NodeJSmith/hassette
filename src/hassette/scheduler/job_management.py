"""Job tracking, removal and entity-time methods of :class:`~hassette.scheduler.scheduler.Scheduler`."""

import typing

from hassette_wire import ScheduleStatus

from hassette.events import RawStateChangeEvent
from hassette.types.types import IfExistsPolicy

from .classes import Job
from .triggers import WAITING, EntityTime, _WaitingSentinel

if typing.TYPE_CHECKING:
    from whenever import ZonedDateTime

    from hassette import Hassette
    from hassette.bus import Subscription
    from hassette.events import HassStateDict
    from hassette.task_bucket import TaskBucket


class SchedulerJobManagementMixin:
    """Removing, listing and entity-time rescheduling on :class:`~hassette.scheduler.scheduler.Scheduler`."""

    # Provided by Resource / Scheduler; declared here for type narrowing within the mixin.
    hassette: "Hassette"
    task_bucket: "TaskBucket"
    _jobs_by_name: dict[str, Job]
    _jobs_by_group: dict[str, set[Job]]
    _entity_time_subs: "dict[str, Subscription]"

    if typing.TYPE_CHECKING:

        @property
        def owner_id(self) -> str:
            """Type-checking stub for :attr:`Resource.owner_id`, the owning resource's unique name."""
            ...

        def add_job(self, job: Job, *, if_exists: IfExistsPolicy = "error") -> Job:
            """Type-checking stub for :meth:`Scheduler.add_job`, which registers a built job."""
            ...

    def _on_job_removed(self, job: "Job") -> None:
        """Removal handler ``Job.notify_removed`` calls when SchedulerService removes one of this scheduler's jobs.

        Keeps _jobs_by_group and _jobs_by_name in sync when SchedulerService removes a
        one-shot job after it fires or when a job is dequeued via remove_job. Also cancels
        the entity-watch subscription of an ``EntityTime`` job so it does not outlive the job.

        Fires on every removal path, including this scheduler's own shutdown and after it. It writes
        nothing (``SchedulerService`` persists ``removed_at``), and ``remove_all_jobs`` clears the
        indexes before removing, so a call on those paths finds nothing to prune.

        Identity-checked: a stale ``Job`` can share a name with a freshly re-registered live job
        (the upsert reuses the natural-key row), so an unconditional pop keyed on name alone could
        silently unregister the live job.
        """
        if self._jobs_by_name.get(job.name) is job:
            del self._jobs_by_name[job.name]
        sub = self._entity_time_subs.pop(job.name, None)
        if sub is not None:
            sub.cancel()
        if job.group is not None:
            group_set = self._jobs_by_group.get(job.group)
            if group_set is not None:
                group_set.discard(job)
                if not group_set:
                    del self._jobs_by_group[job.group]

    def remove_job(self, job: "Job") -> None:
        """Remove an individual job's registration via the unified removal operation.

        Idempotent: a second removal of the same job is a silent no-op. Raises
        ``ValueError`` if the job belongs to a different scheduler instance. Delegates to
        ``SchedulerService.remove_job()``, which removes registry membership, any heap occurrence and this
        scheduler's name/group indexes, releases the job's guard, and queues its ``removed_at`` write.

        Must NOT call ``job.remove()`` internally — that delegates back here and
        would cause infinite recursion.

        Safe from any thread: called off the loop (a sync job removing itself), it runs on the loop thread and waits
        there, since releasing the job's guard cancels tasks and resolves futures.

        Args:
            job: The job to remove.

        Raises:
            ValueError: If the job belongs to a different scheduler instance.
        """
        if not self.task_bucket.in_loop_thread():
            self.task_bucket.run_callback_sync(lambda: self.remove_job(job), capture_source=False)
            return
        if job._dequeued:
            return  # idempotent — already removed
        if job._scheduler is not self:
            raise ValueError(
                f"remove_job() called with a job belonging to a different scheduler "
                f"(job owner: {job._scheduler}, this scheduler: {self})"
            )
        self.hassette.scheduler_service.remove_job(job)

    def remove_all_jobs(self) -> None:
        """Remove all jobs for the owner of this scheduler.

        Passes this scheduler's own ``_jobs_by_name`` values to
        ``SchedulerService.remove_jobs()`` rather than scanning the full registry by owner
        string, which would only find heap-resident jobs and miss waiting, completed, and
        manual jobs that never have a heap entry. Safe from any thread, as ``remove_job``.
        """
        if not self.task_bucket.in_loop_thread():
            self.task_bucket.run_callback_sync(self.remove_all_jobs, capture_source=False)
            return
        jobs = list(self._jobs_by_name.values())
        self._jobs_by_name.clear()
        self._jobs_by_group.clear()
        for sub in self._entity_time_subs.values():
            sub.cancel()
        self._entity_time_subs.clear()
        self.hassette.scheduler_service.remove_jobs(jobs)

    def remove_group(self, group: str) -> None:
        """Remove all jobs in the given group.

        Delegates to ``remove_job`` per-member, which handles the DB write,
        dequeue, and ``_dequeued`` flag. Dict cleanup (``_jobs_by_group`` and
        ``_jobs_by_name``) is handled by the ``_on_job_removed`` callback
        fired by ``scheduler_service.remove_job``. No-op if the group does
        not exist. Safe from any thread, as ``remove_job``; the whole group goes in one
        step, so no member can start a run while the others are being removed.

        Args:
            group: The group name to remove.
        """
        if not self.task_bucket.in_loop_thread():
            self.task_bucket.run_callback_sync(lambda: self.remove_group(group), capture_source=False)
            return
        jobs = list(self._jobs_by_group.get(group, set()))
        for job in jobs:
            self.remove_job(job)

    def list_jobs(self, group: str | None = None) -> list["Job"]:
        """Return all or group-filtered jobs.

        Args:
            group: If provided, return only jobs in this group.
                If ``None`` (default), return all jobs.

        Returns:
            List of Job instances.
        """
        if group is None:
            return list(self._jobs_by_name.values())
        return list(self._jobs_by_group.get(group, set()))

    def get_job_db_ids(self) -> list[int]:
        """Return the DB IDs of all registered jobs.

        Used by post-ready reconciliation in ``AppLifecycleService.initialize_instances()``
        to build the ``live_job_ids`` set. Registration is synchronous, so every job
        has a ``db_id`` by the time ``on_initialize`` completes. The ``db_id is not None`` filter narrows the type.

        Returns:
            List of integer DB row IDs for registered jobs.
        """
        return [job.db_id for job in self._jobs_by_name.values() if job.db_id is not None]

    def _add_job_and_watch_entity(self, job: "Job", trigger: EntityTime, *, if_exists: IfExistsPolicy) -> "Job":
        """Register an entity-driven job and the state-change listener that keeps it current.

        The listener lives on the framework bus; ``_entity_time_subs`` ties its lifetime to the job. Both register
        in one synchronous step, so no state change can land between the job's first time and the listener.
        """
        registered = self.add_job(job, if_exists=if_exists)
        if registered is not job:
            # "skip": the existing job's listener runs.
            return registered

        async def on_entity_change(event: RawStateChangeEvent) -> None:
            await self._reschedule_entity_time_job(job, trigger, event.payload.data.new_state)

        watch_name = f"scheduler.entity_time.{self.owner_id}.{job.name}"
        try:
            # With attribute=, watch the attribute: it can change while the main state doesn't.
            if trigger.attribute is not None:
                sub = self.hassette.bus.on_attribute_change(
                    trigger.entity_id, trigger.attribute, handler=on_entity_change, name=watch_name, if_exists="replace"
                )
            else:
                sub = self.hassette.bus.on_state_change(
                    trigger.entity_id, handler=on_entity_change, name=watch_name, if_exists="replace"
                )
        except Exception:
            self.remove_job(job)
            raise
        self._entity_time_subs[job.name] = sub
        return registered

    async def _reschedule_entity_time_job(
        self, job: "Job", trigger: EntityTime, new_state: "HassStateDict | None"
    ) -> None:
        """Move an entity-driven job to the time the entity's new state reports, replacing any pending run."""
        next_run = trigger.resolve_from_state(new_state, self.hassette.clock.now())
        await self._move_entity_time_job(job, WAITING if next_run is None else next_run)

    async def _move_entity_time_job(self, job: "Job", next_run: "ZonedDateTime | _WaitingSentinel") -> None:
        """Move ``job`` to ``next_run``, or park it as ``WAITING`` with its watcher kept; a no-op if unchanged."""
        # isinstance (not `is WAITING`) so pyright narrows next_run to ZonedDateTime in the elif.
        if isinstance(next_run, _WaitingSentinel):
            if job.schedule_status is not ScheduleStatus.WAITING:
                await self.hassette.scheduler_service.reschedule_job(job, next_run)
        elif next_run != job.next_run:
            await self.hassette.scheduler_service.reschedule_job(job, next_run)
