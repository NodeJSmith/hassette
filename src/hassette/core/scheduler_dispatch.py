import asyncio
import logging
import time
import traceback
import typing

import uuid_utils
from hassette_wire import ExecutionMode, ScheduleStatus, ScheduleStatusReason
from whenever import ZonedDateTime

from hassette.commands import ExecuteJob
from hassette.core.execution_record_builder import build_predicate_error_record, build_skipped_job_record
from hassette.execution_mode import (
    describe_stall_threshold,
    resolve_effective_timeout,
    run_parallel,
    run_through_guard,
)
from hassette.scheduler.classes import Job
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.scheduler.triggers import _WaitingSentinel
from hassette.task_bucket.task_bucket import bucket_owner
from hassette.types.enums import GuardOutcome

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.command_executor import CommandExecutor
    from hassette.scheduler.job_queue import _ScheduledJobQueue
    from hassette.task_bucket.task_bucket import TaskBucket


class SchedulerDispatchMixin:
    """Dispatch pipeline for ``SchedulerService``: get a job onto the heap and run it when due."""

    hassette: "Hassette"
    logger: logging.Logger
    task_bucket: "TaskBucket"
    _executor: "CommandExecutor"
    _job_queue: "_ScheduledJobQueue"
    _sleep_task: "asyncio.Task[None] | None"

    def kick(self) -> None:
        """Wake the scheduler loop so it re-checks the heap for due jobs immediately.

        Cancels ``serve()``'s sleep task. With no sleep task, ``serve()`` is awake and re-reads the heap before
        it sleeps again, so there is nothing to wake. That holds only while ``serve()`` never suspends between
        popping the heap and creating its sleep task: the invariant stated in ``SchedulerService.serve``, which
        an ``await`` added there would break, losing kicks silently.
        """
        if self._sleep_task is not None:
            self._sleep_task.cancel()

    def enqueue_job(self, job: "Job") -> None:
        """Push a job onto the queue and wake the scheduler. No-op once the job's owner is stopping."""
        if self.owner_stopping(job):
            self.logger.debug("Owner of job %s is stopping or has stopped, so it wasn't enqueued", job)
            return
        self._job_queue.add(job)
        self.kick()

    async def reschedule_job(self, job: "Job", result: "ZonedDateTime | _WaitingSentinel") -> None:
        """Move a registered EntityTime job to a new concrete time, or to/from WAITING.

        Unlike ``remove_job``/``remove_jobs``, no removal callbacks fire and the job keeps
        its ``db_id`` — it stays a registered job that either moves to a different slot on
        the heap, activates onto the heap from ``WAITING``, or leaves the heap for
        ``WAITING``. Used by ``Scheduler`` when an entity-driven trigger's source entity
        changes.

        Only attempts heap removal when ``job.schedule_status is ScheduleStatus.SCHEDULED``
        — a job in any other status (most commonly ``WAITING``) is never on the heap, and a
        job that has never been ``SCHEDULED`` has no ``sort_index`` at all (the dataclass
        field is ``init=False`` with no default, only assigned by ``set_next_run``), so an
        unconditional heap-removal attempt would raise ``AttributeError`` comparing it.

        A ``SCHEDULED`` job not found on the heap is being dispatched for its own due fire
        right now — the transition is stored as pending so ``dispatch_and_log`` can apply it
        after that fire completes, instead of enqueuing the same job twice. (Or its owner is
        stopping and ``enqueue_job`` declined it; the stored transition is then never applied,
        since the owner's teardown removes the job.) A ``SCHEDULED``
        job found on the heap, or a job in any other status, applies the transition
        immediately since there is no in-flight dispatch to race. Every transition applied
        here is persisted via ``persist_schedule_status`` immediately after
        ``transition_to()``, same as ``dispatch_and_log`` — a pending transition (stored for
        ``dispatch_and_log`` to apply later) is not persisted here since no transition has
        happened yet; ``dispatch_and_log`` persists it when it applies the stored result.

        Args:
            job: The job to move.
            result: The new logical fire time, or ``WAITING`` when the entity has no usable
                time right now.
        """
        if job._dequeued:
            return

        if job.schedule_status is ScheduleStatus.SCHEDULED:
            removed_from_heap = self._job_queue.remove_job(job)
            if not removed_from_heap:
                job._pending_entity_time_transition = result
                self.logger.debug("Job %s mid-dispatch; stored pending transition to %s", job, result)
                return

        if isinstance(result, _WaitingSentinel):
            job.transition_to(ScheduleStatus.WAITING)
            await self.persist_schedule_status(job)
            self.logger.debug("Job %s moved to waiting (entity has no usable time)", job)
            return

        job.transition_to(ScheduleStatus.SCHEDULED, next_run=result)
        await self.persist_schedule_status(job)
        self.enqueue_job(job)
        self.logger.debug("Rescheduled job %s to %s", job, job.next_run)

    async def persist_schedule_status(self, job: "Job") -> None:
        """Persist ``job``'s current schedule status, reason, and timing to the DB.

        Called after every ``Job.transition_to()`` call in ``dispatch_and_log`` and
        ``reschedule_job``, and when a system clock change moves a queued job, so a degraded
        (DB-only) response still reflects the job's true status and next occurrence when live
        enrichment is unavailable. A ``SCHEDULED`` job
        writes its ``next_run``, ``fire_at`` (already jittered by ``Job.set_next_run``), and
        ``jitter``; every other status writes ``None`` for all three, clearing the row's
        timing. No-op for a job with no ``db_id`` yet — an unregistered or
        degraded-registration job has no row to update.

        Best-effort: a failed write (DB backlog timeout, closed write queue, SQL error) is
        logged and swallowed. The in-memory schedule decides whether the job fires; the row is
        telemetry for the degraded view, so a stale row is preferable to a job that never
        re-enqueues or a skipped due fire.

        Args:
            job: The job whose current schedule status should be persisted.
        """
        if job.db_id is None:
            return
        next_run = fire_at = jitter = None
        if job.schedule_status is ScheduleStatus.SCHEDULED and job.next_run is not None and job.fire_at is not None:
            next_run = job.next_run.timestamp()
            fire_at = job.fire_at.timestamp()
            jitter = job.jitter
        try:
            await self._executor.mark_job_status(
                job.db_id,
                job.schedule_status,
                job.schedule_status_reason,
                next_run=next_run,
                fire_at=fire_at,
                jitter=jitter,
            )
        except Exception:
            self.logger.exception("Failed to persist schedule status for job %s; the live schedule continues", job)

    async def dispatch_and_log(self, job: "Job") -> None:
        """Dispatch a job and log its execution.

        Ordering: skip-if-dequeued-or-owner-stopping → compute next schedule status → (enqueue OR
        persist the new status) → predicate check → run-through-guard.

        The current due fire runs once popped, regardless of what the trigger produces, unless the
        job is removed or its owner starts stopping before the handler starts. Computing the next
        occurrence happens first so a recurring job's next tick is on the heap before the current
        run completes, enabling overlap. A trigger that returns ``None``, returns ``WAITING``, or
        raises never removes the job's live registration — those outcomes only change
        ``schedule_status`` (to ``COMPLETED`` or ``WAITING``). The job stays addressable
        and submit-capable via ``_jobs_by_id`` until explicit removal (``Job.remove()``/``Scheduler.remove_job()``).

        Args:
            job: The job to dispatch.
        """
        if job._dequeued:
            self.logger.debug("Job %s was dequeued (cancelled between heap-pop and dispatch), skipping", job)
            return
        if self.owner_stopping(job):
            self.log_owner_stopping_skip(job)
            return

        self.logger.debug("Dispatching job: %s", job)

        # Dispatch-local timing: the due occurrence's fire_at, captured before any transition
        # below can clear job.next_run/fire_at (COMPLETED and WAITING both wipe them). run_job()
        # falls back to this value for its lag calculation when the job's own fire_at has
        # already been cleared by the time it runs.
        dispatch_fire_at = job.fire_at

        # Step 1: Compute the next schedule status and either enqueue the next occurrence or
        # persist the new (non-heap) status. The trigger's result never cancels the current fire.
        if job.trigger is not None:
            # Only a SCHEDULED job (concrete next_run) is ever popped for dispatch — the
            # due-time heap enforces this. Checked rather than silently skipped so a future
            # caller violating that invariant fails loudly instead of dispatching bad state.
            if job.next_run is None:
                raise RuntimeError("dispatch_and_log requires a job with a concrete next_run")
            try:
                if job._pending_entity_time_transition is not None:
                    next_run = job._pending_entity_time_transition
                    job._pending_entity_time_transition = None
                else:
                    next_run = job.trigger.next_run_time(job.next_run, self.hassette.clock.now())
            except Exception as exc:
                note = (
                    f"raised by trigger {job.trigger!r} of job {job.name!r} (db_id={job.db_id}); "
                    "this fire runs, then the job completes"
                )
                self.hassette.report_failure(bucket_owner(self.job_bucket(job)), exc, note=note)
                job.transition_to(ScheduleStatus.COMPLETED, reason=ScheduleStatusReason.TRIGGER_ERROR)
                await self.persist_schedule_status(job)
            else:
                if isinstance(next_run, _WaitingSentinel):
                    # EntityTime's source has no usable time right now, mid-recurrence (the
                    # third WAITING leg — registration-time and reconciliation-time waiting
                    # are handled elsewhere). The job stays registered and watched, off the heap.
                    job.transition_to(ScheduleStatus.WAITING)
                    await self.persist_schedule_status(job)
                    self.logger.debug("Job %s has no usable next occurrence right now — waiting", job)
                elif next_run is not None:
                    curr_next_run = job.next_run
                    job.transition_to(ScheduleStatus.SCHEDULED, next_run=next_run)
                    delta_to_now = (job.next_run - self.hassette.clock.now()).total("seconds")
                    if delta_to_now <= 0:
                        self.logger.warning(
                            "Trigger produced non-future next_run (%.3fs in the past), advancing by 1s",
                            -delta_to_now,
                        )
                        job.transition_to(ScheduleStatus.SCHEDULED, next_run=self.hassette.clock.now().add(seconds=1))
                    self.logger.debug(
                        "Rescheduling repeating job %s from %s to %s",
                        job,
                        curr_next_run,
                        job.next_run,
                    )
                    # Enqueue next occurrence BEFORE running — enables overlap.
                    # Before the status write too: the heap corrects a queued job when the system clock
                    # changes, and the write can wait on a busy database.
                    self.enqueue_job(job)
                    await self.persist_schedule_status(job)
                    if job._pending_entity_time_transition is not None:
                        pending_transition = job._pending_entity_time_transition
                        job._pending_entity_time_transition = None
                        await self.reschedule_job(job, pending_transition)
                else:
                    # next_run_time() returned None — trigger exhausted normally. The job
                    # remains live and submit-capable; it just leaves the heap.
                    job.transition_to(ScheduleStatus.COMPLETED)
                    await self.persist_schedule_status(job)
        else:
            # No trigger, yet reached the heap — should never happen (manual-only jobs never
            # enqueue), but complete defensively rather than leaving stale SCHEDULED timing.
            job.transition_to(ScheduleStatus.COMPLETED)
            await self.persist_schedule_status(job)

        # A job that just transitioned away from SCHEDULED (COMPLETED via the trigger-raised,
        # trigger-exhausted, or no-trigger branch above, or WAITING via the mid-recurrence
        # branch) must not remain on the due-time heap. One check here — rather than a
        # removal call inlined at each of those four transition sites — because the condition
        # they all share is simply "did this dispatch leave the job off SCHEDULED", which is
        # cheaper and less error-prone to ask once than to repeat at each call site. The
        # recurring/re-enqueue branch is excluded because it leaves the job SCHEDULED with a
        # freshly pushed heap entry that must stay. `job.trigger is not None` excludes the
        # no-trigger branch for a different reason: a trigger-less job never reaches the heap
        # in the first place (manual-only jobs never call enqueue_job), so there is nothing to
        # remove — the check would be harmless either way, but this makes that explicit.
        #
        # Normally this call is a no-op: the serve loop already popped this job from the heap
        # before spawning dispatch_and_log. It only does real work when dispatch_and_log was
        # invoked directly on a job that is still heap-resident, as several tests in
        # tests/integration/test_scheduler.py do deliberately, to force a future occurrence to
        # fire early — e.g. run_in(delay=10) followed by an immediate
        # `await scheduler_service.dispatch_and_log(job)`. Without this cleanup, that job's
        # original heap entry survives with its next_run/fire_at wiped to None by the
        # COMPLETED/WAITING transition, corrupting the heap's sort order and crashing
        # pop_due_and_peek_next's `assert candidate.fire_at is not None` — see the
        # test_scheduler.py random-ordering flake in
        # design/specs/090-registered-manual-jobs/known-issues.md for the full incident.
        if job.trigger is not None and job.schedule_status is not ScheduleStatus.SCHEDULED:
            self._job_queue.remove_job(job)

        # The status writes above awaited, so the owner may have started stopping since the entry check; the
        # job's predicate must not read state the owner's shutdown hooks are tearing down.
        if self.owner_stopping(job):
            self.log_owner_stopping_skip(job)
            return

        # Step 2: Evaluate the job's predicate (if any) before running the handler.
        # This must come after step 1 (next occurrence computed/enqueued/status persisted) so
        # a skipped recurring job still continues its schedule, and before step 3
        # (guard/execution) so a skip never invokes the handler.
        if job.predicate is not None:
            predicate_start = time.time()
            try:
                kwargs = job.predicate_invoker.invoke({Job: job}) if job.predicate_invoker else {}
                should_run = job.predicate(**kwargs)
            except Exception as exc:
                # Recorded before the note is added, so the telemetry row's message is the predicate's own.
                try:
                    self._record_predicate_failure(job, exc, predicate_start)
                except Exception as record_exc:
                    self.hassette.report_failure(bucket_owner(self.task_bucket), record_exc)
                self.hassette.report_failure(
                    bucket_owner(self.job_bucket(job)),
                    exc,
                    note=f"raised by the predicate of job {job.name!r}; the job did not run",
                )
                return

            if not should_run:
                self.logger.debug("Predicate returned False for job %s — skipping", job)
                self._record_skipped(job)
                return

        # Step 3: Run the current due fire through the mode guard. dispatch_fire_at is a
        # fallback used only when the job's own fire_at was cleared above (COMPLETED/WAITING);
        # a still-SCHEDULED (recurring) job's own (already-updated) fire_at takes priority in
        # run_job(), matching existing behavior.
        # The status writes above awaited, so a removal may have landed since the entry check;
        # a job removed before its handler starts must not start it (a parallel job has no guard
        # to stop it).
        if job._dequeued:
            self.logger.debug("Job %s was removed during dispatch, before its handler started; skipping", job)
            return

        try:
            await self.run_job_with_guard(job, fire_at=dispatch_fire_at)
        except asyncio.CancelledError:
            self.logger.debug("Dispatch cancelled for job %s", job)
            raise

    def _record_skipped(self, job: "Job") -> None:
        """Build and enqueue a 'skipped' ExecutionRecord for a job whose predicate returned False.

        Bypasses ``CommandExecutor._execute()``/``track_execution()`` entirely — a skip has no
        meaningful invocation to time.

        Args:
            job: The job whose predicate returned False.
        """
        record = build_skipped_job_record(job, session_id=self.hassette.try_session_id())
        self._executor.enqueue_record(record)

    def _record_predicate_failure(self, job: "Job", exc: Exception, start_ts: float) -> None:
        """Record a raising predicate as a failed execution and route it to error handlers.

        The handler never ran, so this bypasses ``CommandExecutor._execute()`` the same way
        ``_record_skipped`` does — but the outcome is an ``'error'`` record (with the real
        predicate-evaluation duration) so a broken predicate is visible in telemetry instead
        of vanishing into the task bucket's unhandled-exception log. The per-job ``on_error``
        handler (or the app-level fallback) is invoked with the same ``SchedulerErrorContext``
        a raising handler would produce.

        Args:
            job: The job whose predicate raised.
            exc: The exception the predicate raised.
            start_ts: Unix timestamp when predicate evaluation began.
        """
        session_id = self.hassette.try_session_id()

        traceback_str = "".join(traceback.format_exception(exc))
        execution_id = str(uuid_utils.uuid7())
        record = build_predicate_error_record(
            kind="job",
            listener_id=None,
            job_id=job.db_id,
            app_key=job.app_key,
            source_tier=job.source_tier,
            session_id=session_id,
            start_ts=start_ts,
            exc=exc,
            error_traceback=traceback_str,
            execution_id=execution_id,
        )
        self._executor.enqueue_record(record)

        app_level_error_handler = job.resolve_app_error_handler()
        error_handler = job.error_handler or app_level_error_handler
        if error_handler is not None:
            ctx = SchedulerErrorContext(
                exception=exc,
                traceback=traceback_str,
                execution_id=execution_id,
                job_name=job.name,
                job_group=job.group,
                args=job.args,
                kwargs=dict(job.kwargs),
            )
            self._executor.spawn_error_handler(
                error_handler, ctx, self.job_bucket(job), name="scheduler:predicate_error_handler"
            )

    def job_bucket(self, job: "Job") -> "TaskBucket":
        """The bucket ``job`` runs in: its owning ``Scheduler``'s, or this service's for a job with none."""
        return job._scheduler.task_bucket if job._scheduler is not None else self.task_bucket

    def owner_stopping(self, job: "Job") -> bool:
        """Whether the shutdown of ``job``'s owner has started, so the job must not be scheduled again.

        The owner is the resource whose ``Scheduler`` holds the job, usually an app. Its shutdown hooks run before
        that ``Scheduler`` begins its own shutdown, so only the owner's state says a stop has started. Both of its
        signals are needed. ``shutting_down`` covers the start of a stop, before ``shutdown_event`` is set, when a
        cancelled ``on_initialize`` may still be unwinding. ``shutdown_event`` stays set after the stop ends, until
        the owner is initialized again.
        """
        owner = job._scheduler.parent if job._scheduler is not None else None
        return owner is not None and (owner.shutting_down or owner.shutdown_event.is_set())

    def can_start_run(self, job: "Job") -> bool:
        """Whether an invocation of ``job`` may start: its owner isn't stopping, and its bucket still runs tasks.

        The bucket check also covers a ``Scheduler`` that stopped without its owner's shutdown. It doesn't belong in
        ``owner_stopping``: a restarted owner's ``on_initialize`` registers jobs before its ``Scheduler`` child
        restarts and clears that flag, and those jobs must be enqueued. Until then they can't start or be submitted.
        """
        return not self.job_bucket(job).shutdown_stage_finished and not self.owner_stopping(job)

    def log_owner_stopping_skip(self, job: "Job", trigger_mode: str | None = None) -> None:
        """Log an invocation dropped because ``can_start_run`` or ``owner_stopping`` ruled it out.

        A manual submission was explicitly requested, so its drop is a WARNING; automatic due-job skips stay at
        DEBUG (spec 170 D10).
        """
        level = logging.WARNING if trigger_mode == "manual" else logging.DEBUG
        self.logger.log(
            level, "Owner of job %s is stopping, or its scheduler isn't running, so the invocation didn't run", job
        )

    async def run_job_with_guard(
        self, job: "Job", trigger_mode: str | None = None, fire_at: ZonedDateTime | None = None
    ) -> None:
        """Route one job invocation through the job's execution-mode guard.

        Every invocation runs in the owning ``Scheduler``'s task bucket, as bus invocations run in
        their ``Bus``'s: the owner's teardown cancels it and reports it as pending if it won't end,
        even when the owner's job-removal hook was cut short. Once the owner starts stopping
        (``can_start_run``), the invocation is skipped: when it arrives, when a guard is about to start it, and
        when its task takes its first step. An invocation already running is left to the owner's teardown.

        - ``parallel``: runs ``run_job`` as a task and waits for it — concurrency comes from
          ``serve()`` spawning a fresh dispatch task per due-pop. No stall watch, no guard state. A
          job with no owning ``Scheduler`` runs inline.
        - ``single``/``restart``/``queued``: delegates to ``run_through_guard``, which bridges
          completion via a per-invocation future and arms the stall watchdog. A job with no owning
          ``Scheduler`` runs in this service's bucket.

        Args:
            job: The job to invoke.
            trigger_mode: How this execution was triggered (e.g., "manual" for a
                run-now request). None for regular scheduled fires.
            fire_at: Dispatch-local due time, forwarded to ``run_job`` for its lag
                calculation. See ``run_job``'s docstring for precedence against
                ``job.fire_at``.
        """
        if job.mode is ExecutionMode.PARALLEL and job._scheduler is None:
            await self.run_job(job, trigger_mode=trigger_mode, fire_at=fire_at)
            return
        bucket = self.job_bucket(job)
        if not self.can_start_run(job):
            self.log_owner_stopping_skip(job, trigger_mode)
            return

        started = False

        async def invoke() -> None:
            """Run the job, unless its owner started stopping between this task's spawn and its first step."""
            nonlocal started
            if not self.can_start_run(job):
                return
            started = True
            await self.run_job(job, trigger_mode=trigger_mode, fire_at=fire_at)

        outcome: GuardOutcome | None = None
        if job.mode is ExecutionMode.PARALLEL:
            await run_parallel(
                spawn=lambda coro, *, name: bucket.spawn(coro, name=name),
                invoke=invoke,
                spawn_name=f"scheduler:parallel_invocation:{job.name}",
            )
        else:
            outcome = await run_through_guard(
                guard=job.guard,
                spawn=lambda coro, *, name: bucket.spawn(coro, name=name),
                pending_done=job.pending_done,
                invoke=invoke,
                warn=lambda secs, timeout: self.warn_stalled_job(job, secs, timeout),
                spawn_name=f"scheduler:mode_invocation:{job.name}",
                resolve_timeout=lambda: self.effective_job_timeout(job),
                owner_running=lambda: self.can_start_run(job),
            )
        # Log an invocation the owner's stop dropped after it was admitted. ``started`` decides, not the
        # outcome: a queued one still reports QUEUED_ACCEPTED when the owner's teardown removes the job and
        # releases its guard. SUPPRESSED and DROPPED are the job's mode at work, not the stop.
        dropped_by_mode = outcome in (GuardOutcome.SUPPRESSED, GuardOutcome.DROPPED)
        if not started and not dropped_by_mode and not self.can_start_run(job):
            self.log_owner_stopping_skip(job, trigger_mode)

    def effective_job_timeout(self, job: "Job") -> float | None:
        """Return the timeout enforced for one invocation of ``job``, or ``None`` if it has none."""
        return resolve_effective_timeout(
            job.timeout, job.timeout_disabled, lambda: self.hassette.config.scheduler.job_timeout_seconds
        )

    def warn_stalled_job(self, job: "Job", threshold: float, effective_timeout: float | None) -> None:
        """Emit the stall WARNING: a non-parallel job is still holding its guard.

        Called by the stall watchdog after ``threshold`` seconds. Named after the job
        and its mode so the operator can identify the stuck invocation.

        Args:
            job: The job whose invocation is stalled.
            threshold: The threshold the watchdog armed at, in seconds.
            effective_timeout: The timeout the threshold was derived from, or ``None`` if it has none.
        """
        self.logger.warning(
            "Job '%s' has held its %s execution-mode guard for over %s and is still running",
            job.name,
            job.mode.value,
            describe_stall_threshold(threshold, effective_timeout),
        )

    async def run_job(self, job: "Job", trigger_mode: str | None = None, fire_at: ZonedDateTime | None = None) -> None:
        """Run a scheduled job by delegating to the CommandExecutor.

        All jobs go through ``ExecuteJob`` regardless of whether ``db_id`` is set.
        When ``db_id`` is ``None`` (job not yet registered), ``ExecuteJob`` is created
        with ``job_db_id=None`` and the ``CommandExecutor`` records an orphan execution row.

        Args:
            job: The job to run.
            trigger_mode: How this execution was triggered (e.g., "manual" for a
                run-now request). None for regular scheduled fires.
            fire_at: Dispatch-local fallback due time for the schedule-lag calculation.
                ``job.fire_at`` takes priority when set — a still-``SCHEDULED`` (recurring)
                job's own (already-updated) ``fire_at`` reflects existing behavior. This
                parameter only matters when ``job.fire_at`` has been cleared (a completing
                dispatch transitions the job to ``COMPLETED``/``WAITING`` before this runs),
                supplying the timing of the occurrence actually being dispatched. The lag
                calculation itself is gated on ``trigger_mode`` rather than on either timing
                value being set — a manually-submitted job (``trigger_mode="manual"``) may
                still have a concrete ``job.fire_at`` from a pending automatic occurrence
                (submission never mutates automatic schedule state), and attributing that
                unrelated schedule timing to the manual invocation would be a spurious
                "behind schedule" warning.
        """
        effective_fire_at = job.fire_at if job.fire_at is not None else fire_at
        if trigger_mode != "manual" and effective_fire_at is not None:
            lag = (self.hassette.clock.now() - effective_fire_at).total("seconds")
            if lag > self.hassette.config.scheduler.behind_schedule_threshold_seconds:
                self.logger.warning("Job %s is behind schedule by %.2fs", job, lag)

        async_fn = self.task_bucket.make_async_adapter(job.job)

        async def _bound_callable() -> None:
            await async_fn(*job.args, **job.kwargs)

        # Resolve the app-level error handler at dispatch time via the closure set by
        # Scheduler.add_job(). This avoids coupling the dispatch path to Scheduler internals.
        app_level_error_handler = job.resolve_app_error_handler()

        cmd = ExecuteJob(
            job=job,
            callable=_bound_callable,
            job_db_id=job.db_id,
            source_tier=job.source_tier,
            effective_timeout=self.effective_job_timeout(job),
            app_level_error_handler=app_level_error_handler,
            trigger_mode=trigger_mode,
        )
        await self._executor.execute(cmd)
