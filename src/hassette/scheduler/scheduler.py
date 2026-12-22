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
from typing import Any

from hassette_wire import LogLevel, ScheduleStatus
from whenever import ZonedDateTime

from hassette.exceptions import SchedulerNameRequiredError
from hassette.execution_mode import resolve_execution_mode
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.types import TriggerProtocol
from hassette.types.types import IfExistsPolicy
from hassette.utils.func_utils import callable_name
from hassette.utils.source_capture import capture_registration_source

from .classes import Job
from .convenience import SchedulerConvenienceMixin
from .job_management import SchedulerJobManagementMixin
from .predicates import resolve_where_predicate
from .sync import SchedulerSyncFacade
from .triggers import EntityTime, _WaitingSentinel

if typing.TYPE_CHECKING:
    from hassette_wire import ExecutionMode, SourceTier

    from hassette import Hassette
    from hassette.bus import Subscription
    from hassette.di import CallableInvoker
    from hassette.types import JobCallable
    from hassette.types.types import SchedulerErrorHandlerType, SchedulerPredicate


class Scheduler(SchedulerConvenienceMixin, SchedulerJobManagementMixin, Resource):
    """Scheduler resource for managing scheduled jobs.

    Registration (``add_job`` and every method that delegates to it) is synchronous: the job is registered, and
    ``job.db_id`` set, when the call returns.
    """

    # The run_* methods are in convenience.py, and job tracking, removal and entity-time rescheduling in
    # job_management.py. Several tools list these modules by name; .claude/rules/core-services.md says which to
    # update when adding one.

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
            matching job is already registered. ``job.db_id`` is set when the call returns.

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
            entry. ``job.db_id`` is set when the call returns.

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
            The scheduled job. ``job.db_id`` is set when the call returns.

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

        predicate, predicate_invoker = resolve_where_predicate(where)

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
