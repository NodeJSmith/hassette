"""Scheduler for running tasks at specific times or intervals with flexible triggers.

The Scheduler provides intuitive methods for scheduling one-time and recurring tasks using
trigger objects, simple time delays, cron expressions, or daily wall-clock times. Jobs are
automatically cleaned up when the app shuts down, and support both async and sync callables.

Scheduling methods (``add_job``, ``schedule``, ``run_in``, ``run_every``, ``run_daily``, etc.)
are plain calls that return the ``Job``. The job is registered, and ``job.db_id`` set, when the
call returns.

Examples:
    One-time delayed execution::

        # Run in 30 seconds
        self.scheduler.run_in(self.cleanup_task, 30, name="cleanup_task")

        # Run once at 7:00 AM today (or tomorrow if 07:00 has already passed)
        self.scheduler.run_once(self.morning_routine, at="07:00", name="morning_routine")

    Recurring execution::

        # Every 5 minutes
        self.scheduler.run_every(self.check_sensors, minutes=5, name="check_sensors")

        # Every hour
        self.scheduler.run_hourly(self.log_status, name="log_status")

        # Every day at 6:30 AM (wall-clock anchored, DST-safe)
        self.scheduler.run_daily(self.morning_routine, at="06:30", name="morning_routine")

    Cron-style scheduling::

        # Weekdays at 9 AM
        self.scheduler.run_cron(self.workday_routine, "0 9 * * 1-5", name="workday_routine")

    Job groups::

        # Schedule multiple jobs in a named group for bulk cancellation
        self.scheduler.run_daily(self.open_blinds, at="08:00", name="open_blinds", group="morning")
        self.scheduler.run_daily(self.play_music, at="08:05", name="play_music", group="morning")

        # Remove all jobs in the group
        self.scheduler.remove_group("morning")

    Using the primary entry point directly::

        from hassette.scheduler import Every, Daily, Cron

        job = self.scheduler.schedule(self.my_func, Every(hours=1), name="my_func")
        job = self.scheduler.schedule(
            self.my_func, Daily(at="07:00"), name="my_func_daily", group="morning"
        )
        job = self.scheduler.schedule(self.my_func, Cron("0 9 * * 1-5"), name="my_func_cron")

    Scheduling from an entity's time::

        from hassette.scheduler import EntityTime

        # Fires when the phone alarm goes off, and moves whenever the alarm changes
        job = self.scheduler.schedule(
            self.start_the_day, EntityTime("sensor.phone_next_alarm"), name="phone_alarm"
        )

    Job management::

        # Named job for easier management
        job = self.scheduler.run_daily(self.backup_data, at="02:00", name="daily_backup")

        # Remove a specific job
        job.remove()
"""

import typing
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from hassette_wire import LogLevel, ScheduleStatus
from whenever import ZonedDateTime

from hassette.di import CallableInvoker, TypeMatcher, build_injection_plan
from hassette.events import RawStateChangeEvent
from hassette.exceptions import SchedulerNameRequiredError
from hassette.execution_mode import resolve_execution_mode
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.types import TriggerProtocol
from hassette.types.types import IfExistsPolicy
from hassette.utils.func_utils import callable_name, callable_stable_name, is_async_callable
from hassette.utils.source_capture import capture_registration_source
from hassette.utils.type_utils import get_typed_signature

from .classes import Job
from .sync import SchedulerSyncFacade
from .triggers import WAITING, After, Cron, Daily, EntityTime, Every, Once, _WaitingSentinel

if typing.TYPE_CHECKING:
    from hassette_wire import ExecutionMode, SourceTier

    from hassette import Hassette
    from hassette.bus import Subscription
    from hassette.events import HassStateDict
    from hassette.types import JobCallable
    from hassette.types.types import SchedulerErrorHandlerType, SchedulerPredicate


_SCHEDULER_MATCHERS = (TypeMatcher(Job),)


class Scheduler(Resource):
    """Scheduler resource for managing scheduled jobs.

    Registration (``add_job`` and every method that delegates to it) is synchronous: the job is registered, and
    ``job.db_id`` set, when the call returns.
    """

    sync: SchedulerSyncFacade
    """Synchronous facade for scheduling jobs from sync code (e.g. ``AppSync`` hooks)."""

    _jobs_by_name: dict[str, "Job"]
    """Tracks jobs by name for uniqueness validation within this scheduler instance."""

    _jobs_by_group: dict[str, set["Job"]]
    """Tracks jobs by group for bulk cancellation.

    Uses ``set`` for O(1) membership test and discard. ``Job.__hash__``
    is object identity.
    """

    _error_handler: "SchedulerErrorHandlerType | None"
    """App-level error handler for this scheduler's jobs, resolved at dispatch time."""

    _entity_time_subs: dict[str, "Subscription"]
    """State-change subscriptions that reschedule ``EntityTime`` jobs, keyed by job name.

    One subscription per entity-driven job, cancelled by ``_on_job_removed`` when the job goes
    away so a hot-reload does not leave the listener behind.
    """

    def __init__(self, hassette: "Hassette", *, parent: Resource | None = None) -> None:
        super().__init__(hassette, parent=parent)
        if self.parent is None:
            raise RuntimeError("Scheduler requires a parent Resource for telemetry identity (app_key/source_tier)")
        self._jobs_by_name = {}
        self._jobs_by_group = {}
        self._error_handler = None
        self._entity_time_subs = {}
        self.sync = self.add_child(SchedulerSyncFacade, scheduler=self)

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

    async def on_initialize(self) -> None:
        """Mark the scheduler ready, keeping what the owner's hooks registered: they run before this child's init."""
        mark_ready(self, reason="Scheduler initialized")

    async def on_shutdown(self) -> None:
        """Clear the error handler, then remove all jobs (which clears what their removal callbacks would prune)."""
        self._error_handler = None
        self.remove_all_jobs()

    def on_error(self, handler: "SchedulerErrorHandlerType") -> None:
        """Register an app-level error handler for this scheduler.

        The handler is called when any job on this scheduler raises an exception (including ``TimeoutError``)
        and the job does not have its own per-registration error handler.

        This is an app-level fallback — it is resolved at dispatch time, not at job registration time.
        A later call to ``on_error()`` replaces any previously registered handler.

        Note: error handlers are spawned as fire-and-forget tasks. Handlers spawned near
        app shutdown may be cancelled before they complete. Do not rely on error handlers
        for delivery-critical alerting during system teardown.

        Args:
            handler: A sync or async callable that accepts a
                :class:`~hassette.scheduler.error_context.SchedulerErrorContext`.
        """
        self._error_handler = handler

    @property
    def config_log_level(self) -> LogLevel:
        """Return the log level from the config for this resource."""
        return self.hassette.config.logging.scheduler_service

    def add_job(self, job: "Job", *, if_exists: IfExistsPolicy = "error") -> "Job":
        """Add a job to the scheduler.

        The job is registered, and ``job.db_id`` set, when the call returns. Its telemetry row is written in the
        background.

        Args:
            job: The job to add.
            if_exists: Behavior when a job with the same name already exists.
                ``"error"`` (default) raises ``ValueError``.
                ``"skip"`` returns the existing job if it matches; raises
                ``ValueError`` if the name matches but the configuration differs.
                ``"replace"`` removes the existing job (recording it as removed
                in telemetry) and registers the new job in its place.

        Returns:
            The added job, or the existing job when ``if_exists="skip"`` and a
            matching job is already registered. ``job.db_id`` is set when the call returns, or ``None`` when the
            database write queue is unavailable.

        Raises:
            TypeError: If job is not a Job.
            SchedulerNameRequiredError: If ``job.name`` is empty.
            ValueError: If a job with the same name already exists and either
                ``if_exists="error"`` or the existing job's configuration differs.
        """
        if not isinstance(job, Job):
            raise TypeError(f"Expected Job, got {type(job).__name__}")
        if not job.name:
            raise SchedulerNameRequiredError(callable_name(job.job), str(job.trigger))
        # Captured in the public def, where the user's frame is the caller; _add_job backfills
        # job.source_location / registration_source for telemetry when empty.
        source_location, registration_source = capture_registration_source()
        return self._add_job(
            job,
            if_exists=if_exists,
            source_location=source_location,
            registration_source=registration_source or "",
        )

    def _add_job(
        self,
        job: "Job",
        *,
        if_exists: IfExistsPolicy = "error",
        source_location: str = "",
        registration_source: str = "",
    ) -> "Job":
        """Body of add_job: build the registration, resolve a name collision, then register.

        Everything that can raise runs before this scheduler or the service changes any state: the registration
        record is built (user-extensible trigger and predicate descriptions included) and the collision checked
        first, so a raise leaves nothing reserved and the name can be registered again.

        source_location and registration_source are captured in the public def (user
        frame is live there) and threaded here for telemetry backfill.
        """
        self.task_bucket.require_loop_thread("Scheduler registration", "self.scheduler.sync")
        # Empty string is the "not set" sentinel (Job fields default to "").
        if not job.source_location:
            job.source_location = source_location
            job.registration_source = registration_source
        registration = self.hassette.scheduler_service.build_registration(job)
        existing = self._jobs_by_name.get(job.name)
        if existing is not None:
            if if_exists == "skip":
                changed_fields = existing.diff_fields(job)
                if not changed_fields:
                    return existing
                raise ValueError(
                    f"A job named '{job.name}' already exists but its configuration has changed "
                    f"(changed fields: {', '.join(changed_fields)})"
                )
            if if_exists == "error":
                raise ValueError(
                    f"A job named '{job.name}' already exists in scheduler for '{self.owner_id}'. "
                    "Job names must be unique per scheduler instance."
                )
            self.logger.debug("Replacing existing job '%s' (removing old, registering new)", job.name)
            # No removed_at for the old job: the new registration's upsert claims the same row. A job replacing
            # itself from its own callback keeps running.
            self.hassette.scheduler_service.remove_for_replace(existing)

        self._jobs_by_name[job.name] = job
        job._scheduler = self
        job._scheduler_service = self.hassette.scheduler_service
        if job.group is not None:
            self._jobs_by_group.setdefault(job.group, set()).add(job)

        job.set_app_error_handler_resolver(lambda: self._error_handler)
        self.hassette.scheduler_service.add_job(job, registration)
        return job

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
        not exist.

        Args:
            group: The group name to remove.
        """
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
        to build the ``live_job_ids`` set. With synchronous registration, all jobs
        have a ``db_id`` set by the time ``on_initialize`` completes. The
        ``db_id is not None`` guard is kept as a defensive filter.

        Returns:
            List of integer DB row IDs for registered jobs.
        """
        return [job.db_id for job in self._jobs_by_name.values() if job.db_id is not None]

    def _resolve_registration_context(
        self, *, mode: "ExecutionMode | str | None"
    ) -> "tuple[str, SourceTier, str | None, ExecutionMode]":
        """Resolve the owner-derived fields shared by ``schedule()`` and ``register()``.

        Returns:
            A ``(app_key, source_tier, instance_name, resolved_mode)`` tuple.
        """
        if (parent := self.parent) is None:
            raise RuntimeError("Scheduler requires a parent Resource for telemetry identity (app_key/source_tier)")
        app_key = parent.app_key
        source_tier = parent.source_tier
        if source_tier not in ("app", "framework"):
            raise ValueError(f"Invalid source_tier={source_tier!r} on {parent.class_name}")

        resolved_mode = resolve_execution_mode(mode, source_tier)

        # Resolve instance_name once at registration so the executor hot path reads it off the
        # command instead of traversing app_handler per execution.
        instance_name = parent.instance_name

        return app_key, source_tier, instance_name, resolved_mode

    # dup-ignore-start: _build_job, register, schedule, and convenience methods share param signatures by design
    def _build_job(
        self,
        func: "JobCallable",
        trigger: "TriggerProtocol | None",
        *,
        name: str,
        group: str | None,
        jitter: float | None,
        timeout: float | None,
        timeout_disabled: bool,
        mode: "ExecutionMode | str | None",
        on_error: "SchedulerErrorHandlerType | None",
        args: tuple[Any, ...] | None,
        kwargs: Mapping[str, Any] | None,
        predicate: "SchedulerPredicate | None",
        predicate_invoker: "CallableInvoker | None",
        schedule_status: ScheduleStatus,
        next_run: ZonedDateTime | None,
    ) -> Job:
        """Construct a ``Job`` from the owner-derived context plus per-call fields.

        Shared by ``schedule()`` (a real trigger, initial timing already resolved by the
        caller) and ``register()`` (no trigger, always ``MANUAL``/``next_run=None``) so the
        two entry points cannot drift on policy resolution or field wiring.
        """
        app_key, source_tier, instance_name, resolved_mode = self._resolve_registration_context(mode=mode)
        return Job(
            owner_id=self.owner_id,
            next_run=next_run,
            schedule_status=schedule_status,
            job=func,
            trigger=trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            args=tuple(args) if args else (),
            kwargs=dict(kwargs) if kwargs else {},
            error_handler=on_error,
            app_key=app_key,
            instance_name=instance_name,
            source_tier=source_tier,
            mode=resolved_mode,
            predicate=predicate,
            predicate_invoker=predicate_invoker,
        )

    def register(
        self,
        func: "JobCallable",
        *,
        name: str,
        group: str | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
    ) -> "Job":
        """Register a manual-only job: no trigger, no automatic schedule, no heap entry.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Unlike ``schedule()`` and its convenience wrappers, a manual-only job never fires on
        its own — it exists only to be invoked via ``job.submit()`` (or the equivalent API/CLI/UI
        submission path). It is still a fully live registration: it appears in job listings,
        participates in ``if_exists``/group/removal handling exactly like a scheduled job, and
        persists truthful non-time-trigger metadata (``trigger_type="manual"``).

        Args:
            func: The function to run when submitted.
            name: Required stable name for the job. Used for uniqueness validation within
                this scheduler instance and for logging/telemetry.
            group: Optional group name for bulk management (see ``remove_group``).
            timeout: Per-job timeout in seconds. ``None`` uses the global default.
                A positive ``float`` overrides the default.
            timeout_disabled: When ``True``, timeout enforcement is disabled for this
                job regardless of the global default.
            mode: Overlap behavior when a submission arrives while a prior invocation is still
                running. See ``schedule()`` for the four values, tier-aware default, and string
                coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.

        Returns:
            The registered job, with ``schedule_status == ScheduleStatus.MANUAL`` and no heap
            entry. ``job.db_id`` is set when the call returns, or ``None`` when the database write queue is unavailable.

        Raises:
            SchedulerNameRequiredError: If ``name`` is empty.
        """
        if not name:
            raise SchedulerNameRequiredError(callable_name(func), "manual")

        job = self._build_job(
            func,
            None,
            name=name,
            group=group,
            jitter=None,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            args=args,
            kwargs=kwargs,
            predicate=None,
            predicate_invoker=None,
            schedule_status=ScheduleStatus.MANUAL,
            next_run=None,
        )
        return self.add_job(job, if_exists=if_exists)

    def schedule(
        self,
        func: "JobCallable",
        trigger: "TriggerProtocol",
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job using a trigger object.

        The job is registered, and ``job.db_id`` set, when the call returns.

        This is the primary entry point for scheduling. All convenience methods
        (``run_in``, ``run_every``, ``run_daily``, etc.) delegate here.

        Args:
            func: The function to run.
            trigger: A trigger object implementing ``TriggerProtocol``. Determines
                both the first run time and subsequent recurrences. An
                :class:`~hassette.scheduler.triggers.EntityTime` trigger additionally
                gets a state-change listener registered for its entity, so the job
                moves whenever the entity's time changes.
            name: Required stable name for the job. Used for uniqueness validation
                within this scheduler instance and for logging/telemetry.
            group: Optional group name for bulk management (see ``remove_group``).
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                A fresh offset is rolled whenever the job's next run is set.
                See the ``fire_at`` field on ``Job``.
            timeout: Per-job timeout in seconds. ``None`` uses the global default.
                A positive ``float`` overrides the default.
            timeout_disabled: When ``True``, timeout enforcement is disabled for this
                job regardless of the global default.
            mode: Overlap behavior when a prior invocation is still running as the next
                occurrence becomes due. One of ``"single"`` (skip the re-fire), ``"restart"``
                (cancel the running invocation and start fresh), ``"queued"`` (serialize
                re-fires in arrival order, up to the cap), or ``"parallel"`` (run concurrently).
                A raw string is coerced to ``ExecutionMode``; an invalid string raises
                ``ValueError`` naming the valid values. Omitted (``None``) resolves
                tier-aware: ``"single"`` for app-tier jobs, ``"parallel"`` for framework-tier
                jobs. Accepted on one-shot schedules (``run_in``/``run_once``) for API
                uniformity, but has no overlap effect since one-shots never re-fire.
            on_error: Optional per-job error handler. When set, this handler is
                invoked if the job raises an exception (including ``TimeoutError``,
                but excluding ``CancelledError``). Overrides the app-level handler
                set via ``on_error()``.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) evaluated at dispatch
                time, before the handler runs. Predicate signatures are inspected via
                the shared DI layer (``hassette.di``): a parameter annotated as
                ``Job`` receives the job instance at dispatch time; unannotated
                predicates are called with zero arguments. A sequence is collapsed into
                a single combinator that ANDs all members — each member keeps the
                single-predicate contract. Predicates must be synchronous; async
                callables raise ``TypeError``. When the predicate returns ``False``,
                the handler does not run and a ``'skipped'`` execution is recorded.
                When the predicate raises, the handler does not run, an ``'error'``
                execution is recorded, and the job's ``on_error`` handler is invoked.

        Returns:
            The scheduled job. ``job.db_id`` is set when the call returns, or ``None`` when the database write queue is
            unavailable.

        Raises:
            TypeError: If ``trigger`` does not implement ``TriggerProtocol``, or if
                ``where`` is (or contains) an async callable.
            SchedulerNameRequiredError: If ``name`` is empty.
            DependencyInjectionError: If a predicate's signature has ``*args`` or
                positional-only parameters.
        """
        if not name:
            raise SchedulerNameRequiredError(callable_name(func), str(trigger))

        if jitter is not None and jitter < 0:
            raise ValueError("jitter must be non-negative")

        if not isinstance(trigger, TriggerProtocol):
            raise TypeError(
                f"trigger must implement TriggerProtocol; got {type(trigger).__name__}. "
                "Use hassette.scheduler.triggers (After, Once, Every, Daily, Cron, EntityTime)"
            )

        predicate, predicate_invoker = _normalize_where(where)

        if isinstance(trigger, EntityTime):
            # Bind before first_run_time — an unbound EntityTime resolves to WAITING.
            # read_entity_state returns None for an entity the state cache doesn't hold.
            trigger.bind_state_reader(self.hassette.bus_service.read_entity_state)

        run_at = trigger.first_run_time(self.hassette.clock.now())

        # EntityTime (the only trigger whose first_run_time() can return WAITING) has no
        # occurrence right now — construct the job as waiting instead of assigning a timestamp.
        #
        # isinstance (not `is WAITING`) so pyright narrows run_at to ZonedDateTime in the else
        # branch — identity comparison against a plain-object singleton does not narrow.
        if isinstance(run_at, _WaitingSentinel):
            initial_next_run = None
            initial_status = ScheduleStatus.WAITING
        else:
            initial_next_run = run_at
            initial_status = ScheduleStatus.SCHEDULED

        job = self._build_job(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            args=args,
            kwargs=kwargs,
            predicate=predicate,
            predicate_invoker=predicate_invoker,
            schedule_status=initial_status,
            next_run=initial_next_run,
        )
        # source_location/registration_source are NOT passed here; _add_job backfills them.
        if isinstance(trigger, EntityTime):
            return self._add_job_and_watch_entity(job, trigger, if_exists=if_exists)
        return self.add_job(job, if_exists=if_exists)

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

    def run_in(
        self,
        func: "JobCallable",
        delay: float = 0,
        *,
        minutes: float = 0,
        hours: float = 0,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run after a fixed delay (one-shot).

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            delay: Delay component in seconds. ``run_in(func, 30)`` waits 30 seconds.
            minutes: Delay component in minutes. Components add up: ``minutes=1, delay=30`` waits 90 seconds.
            hours: Delay component in hours. A total under 1 second raises ``ValueError`` (whole-second resolution).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time. See ``schedule()``.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap mode. Accepted for API uniformity; no effect on one-shot jobs. See ``schedule()``.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists. See :meth:`add_job`.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution. See ``schedule()``.

        Returns:
            The scheduled job.
        """
        trigger = After(seconds=delay, minutes=minutes, hours=hours)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_once(
        self,
        func: "JobCallable",
        at: str | ZonedDateTime,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        if_past: Literal["tomorrow", "error"] = "tomorrow",
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run once at a specific wall-clock time (one-shot).

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            at: Target time. A ``"HH:MM"`` string (today in the configured
                timezone — falls back to the process timezone when unset —
                or tomorrow if already past) or a ``ZonedDateTime``.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            if_past: Behaviour when the target time is in the past at construction
                time. ``"tomorrow"`` (default) defers by one day. ``"error"`` raises
                ``ValueError``. For ``ZonedDateTime`` inputs, ``if_past`` has no
                effect — the job always fires immediately if the instant is in the past.
            mode: Overlap mode. Accepted for API uniformity; has no overlap effect for
                one-shot jobs since they never re-fire. See ``schedule()`` for the four
                values, tier-aware default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Once(at=at, if_past=if_past)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_every(
        self,
        func: "JobCallable",
        hours: float = 0,
        minutes: float = 0,
        seconds: float = 0,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run at a fixed interval.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            hours: Interval hours component.
            minutes: Interval minutes component.
            seconds: Interval seconds component. The total must be a whole number of seconds, at least 1.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Every(hours=hours, minutes=minutes, seconds=seconds)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_minutely(
        self,
        func: "JobCallable",
        minutes: int = 1,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run every N minutes.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            minutes: The minute interval (must be >= 1).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        if minutes < 1:
            raise ValueError("Minute interval must be at least 1")
        trigger = Every(minutes=minutes)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_hourly(
        self,
        func: "JobCallable",
        hours: int = 1,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run every N hours.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Args:
            func: The function to run.
            hours: The hour interval (must be >= 1).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        if hours < 1:
            raise ValueError("Hour interval must be at least 1")
        trigger = Every(hours=hours)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_daily(
        self,
        func: "JobCallable",
        at: str = "00:00",
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job to run once per day at a fixed wall-clock time.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Uses a cron-based trigger internally to ensure DST-correct, wall-clock-aligned
        scheduling. This avoids the 24-hour drift bug of interval-based daily scheduling.

        Args:
            func: The function to run.
            at: Target wall-clock time in ``"HH:MM"`` format (default ``"00:00"``).
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.
        """
        trigger = Daily(at=at)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    def run_cron(
        self,
        func: "JobCallable",
        expression: str,
        *,
        name: str,
        group: str | None = None,
        jitter: float | None = None,
        timeout: float | None = None,
        timeout_disabled: bool = False,
        mode: "ExecutionMode | str | None" = None,
        on_error: "SchedulerErrorHandlerType | None" = None,
        if_exists: IfExistsPolicy = "error",
        args: tuple[Any, ...] | None = None,
        kwargs: Mapping[str, Any] | None = None,
        where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None" = None,
    ) -> "Job":
        """Schedule a job using a cron expression.

        The job is registered, and ``job.db_id`` set, when the call returns.

        Accepts both 5-field (standard Unix cron: ``minute hour dom month dow``)
        and 6-field expressions (seconds appended as a 6th field per croniter
        convention: ``minute hour dom month dow second``).

        Args:
            func: The function to run.
            expression: A valid 5- or 6-field cron expression.
            name: Required stable name for the job.
            group: Optional group name.
            jitter: Optional seconds of random offset added to each occurrence's dispatch time.
                See ``schedule()`` for details.
            timeout: Per-job timeout in seconds. See ``schedule()`` for details.
            timeout_disabled: Disable timeout enforcement. See ``schedule()`` for details.
            mode: Overlap behavior when a prior invocation is still running as the next
                tick becomes due. See ``schedule()`` for the four values, tier-aware
                default, and string coercion rules.
            on_error: Optional per-job error handler. See ``schedule()`` for details.
            if_exists: Behavior when a job with the same name already exists.
                See :meth:`add_job` for details.
            args: Positional arguments to pass to the callable when it executes.
            kwargs: Keyword arguments to pass to the callable when it executes.
            where: Optional predicate (or sequence of predicates) gating execution.
                See ``schedule()`` for details.

        Returns:
            The scheduled job.

        Raises:
            ValueError: If the cron expression is syntactically invalid.
        """
        trigger = Cron(expression)
        return self.schedule(
            func,
            trigger,
            name=name,
            group=group,
            jitter=jitter,
            timeout=timeout,
            timeout_disabled=timeout_disabled,
            mode=mode,
            on_error=on_error,
            if_exists=if_exists,
            args=args,
            kwargs=kwargs,
            where=where,
        )

    # dup-ignore-end


def _build_predicate_invoker(predicate: "SchedulerPredicate") -> CallableInvoker:
    """Build a ``CallableInvoker`` for a single predicate using the shared DI layer.

    A callable whose signature cannot be inspected (some builtins, C callables) falls
    back to an empty invoker and is dispatched with zero arguments.

    Raises:
        TypeError: If the predicate is async, or an annotation on it cannot be resolved.
        DependencyInjectionError: If the signature has ``*args`` or positional-only
            parameters.
    """
    if is_async_callable(predicate):
        raise TypeError(f"Scheduler predicates must be synchronous; got async callable {predicate!r}")

    try:
        sig = get_typed_signature(predicate)
    except ValueError:
        return CallableInvoker(())

    plan = build_injection_plan(sig, _SCHEDULER_MATCHERS)
    return CallableInvoker(plan)


@dataclass(frozen=True)
class _AllPredicates:
    """Combinator that ANDs a sequence of predicates, the scheduler's analog of the bus's ``AllOf``.

    Each member carries its own pre-built DI invoker, so sequence members have the same
    contract as a single ``where=`` predicate: a ``Job``-annotated parameter
    receives the job, and unannotated members are called with zero arguments. Frozen so
    two instances built from the same predicate functions compare equal — ``if_exists=``
    collision detection relies on this (see ``Job.matches``).
    """

    predicates: tuple[tuple["SchedulerPredicate", CallableInvoker], ...]

    def __call__(self, job: Job) -> bool:
        available: dict[type, Any] = {Job: job}
        return all(pred(**invoker.invoke(available)) for pred, invoker in self.predicates)

    def summarize(self) -> str:
        """Human-readable description for telemetry, mirroring ``AllOf.summarize`` on the bus."""
        return " and ".join(callable_stable_name(pred) for pred, _ in self.predicates)


def _normalize_where(
    where: "SchedulerPredicate | Sequence[SchedulerPredicate] | None",
) -> tuple["SchedulerPredicate | None", CallableInvoker | None]:
    """Normalize a ``where=`` clause into a stored predicate and its DI invoker.

    Returns a ``(predicate, invoker)`` tuple:

    - ``where=None`` -> ``(None, None)``.
    - A single callable is stored directly. Its signature is inspected once via the
      shared DI layer to build a ``CallableInvoker`` that resolves kwargs at dispatch
      time. A parameter annotated as ``Job`` receives the job; unannotated
      predicates are called with zero arguments.
    - A sequence of predicates collapses into an ``_AllPredicates`` combinator that ANDs
      the results. Each member must be synchronous and keeps the single-predicate
      contract (a ``Job``-annotated member receives the job). The returned
      invoker injects the job into the combinator itself.
    """
    if where is None:
        return None, None

    if callable(where):
        return where, _build_predicate_invoker(where)

    pairs = tuple((pred, _build_predicate_invoker(pred)) for pred in where)
    combined = _AllPredicates(pairs)
    return combined, _build_predicate_invoker(combined)
