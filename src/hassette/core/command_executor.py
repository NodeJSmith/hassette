"""CommandExecutor service: executes handler invocations and scheduled jobs with telemetry."""

import asyncio
import contextlib
import time
import traceback
import typing
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import Token
from dataclasses import asdict, fields
from typing import ClassVar

import structlog.contextvars
import uuid_utils
from hassette_wire import ExecutionStatus, LogLevel, ScheduleStatus, ScheduleStatusReason

from hassette.bus.error_context import BusErrorContext
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.context import CURRENT_EXECUTION_ID, use
from hassette.core import execution_pipeline, execution_record_builder
from hassette.core.block_io_guard import MonkeypatchEvent
from hassette.core.database.service import DatabaseService
from hassette.core.database.telemetry.repository import TelemetryRepository
from hassette.core.database.write_queue import build_queue_unavailable_error
from hassette.core.execution_context import ExecutionContext, ExecutionMarker
from hassette.core.execution_pipeline import RetryableBatch, count_flush_timeout_drops
from hassette.core.execution_record import ExecutionRecord
from hassette.core.hook_runs import HOOK_RUN
from hassette.core.loop_watchdog import WatchdogEvent
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.registration_ids import RegistrationIds
from hassette.core.sync_executor import SYNC_WORKER_HANDLE
from hassette.error_context import ErrorContext
from hassette.exceptions import DependencyError, HassetteError, WriteQueueUnavailableError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.schemas.log_models import BlockingEvent
from hassette.task_bucket.task_bucket import TaskBucket, bucket_owner
from hassette.utils.execution import ExecutionResult, track_execution
from hassette.utils.func_utils import callable_short_name
from hassette.utils.warn_pacer import WarnPacer

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.config.classes import AppManifest

_TIMEOUT_WARN_SUPPRESS_SECS = 60.0
_TIMEOUT_WARN_CACHE_MAX = 1000


class CommandExecutor(Service):
    """Executes handler invocations and scheduled jobs, persisting execution records to SQLite.

    Lifecycle:
        depends_on: DatabaseService (auto-waited before lifecycle hooks).
        serve(): drains the write queue in batches until shutdown, then flushes remaining records.

    Records are queued immediately after each execution and persisted in batches by serve().
    On shutdown, ``before_shutdown()`` lets serve() see the shutdown and run flush_queue() before the base class
    cancels it; records still queued when the flush's bound runs out are counted as shutdown drops.
    """

    depends_on: ClassVar[list[type[Resource]]] = [DatabaseService]
    required: ClassVar[bool] = True
    shutdown_hook_timeout_applies: ClassVar[bool] = False
    """A foundation service: the root's foundation stage bounds its shutdown, so its final flush runs after every
    submitter has stopped."""

    registration_ids: RegistrationIds
    """Ids of listener and job rows, known before their rows are written (loaded in ``on_initialize``)."""

    _write_queue: asyncio.Queue[ExecutionRecord | RetryableBatch]
    """Bounded queue of execution records pending DB persistence."""

    _dropped_overflow: int
    """Count of records dropped because the write queue was full."""

    _dropped_exhausted: int
    """Count of records dropped because retry_count exceeded the maximum."""

    _dropped_shutdown: int
    """Count of records dropped during shutdown flush (DB unavailable)."""

    _dropped_filtered: int
    """Count of framework-tier records filtered before reaching the write queue."""

    _error_handler_failures: int
    """Count of user-registered error handler invocations that raised an exception or timed out."""

    capacity_warn_pacer: WarnPacer
    """Paces the write-queue capacity WARNING, at most one per ``command_executor_capacity_warn_rate_limit_seconds``."""

    unowned_warn_pacer: WarnPacer
    """Paces the empty-app_key completion WARNING, on ``_clock``."""

    _timeout_warn_timestamps: dict[int, float]
    """Per-entity timeout warning rate limiter.

    Maps in-memory ID (listener_id or job_id) to the monotonic timestamp of the
    last timeout WARNING. Entries older than 60s are lazily evicted during
    rate-limit checks.
    """

    _clock: Callable[[], float]
    """Clock used by the unowned-warning rate limiter in ``emit_completion_events``.

    Defaults to ``time.monotonic``. Tests inject a ``ControlledClock`` here instead of
    patching the module-level ``time.monotonic`` — that global patch is visible to every
    caller in the process, including asyncio's own scheduling, and racing the event loop's
    clock reads against a mocked one produces intermittent test failures (#1773).

    This class's other rate limiters (``log_timeout_rate_limited``, the capacity warning in
    ``enqueue_record``, the retry backoff in ``persist_batch``) still call ``time.monotonic()``
    directly — deliberately not routed through this clock, since no test patches the global
    clock for those paths.
    """

    def __init__(self, hassette: "Hassette", *, parent: "Resource | None" = None) -> None:
        super().__init__(hassette, parent=parent)
        self._write_queue = asyncio.Queue(maxsize=hassette.config.database.telemetry_write_queue_max)
        self.registration_ids = RegistrationIds(hassette.pipeline_counters)
        self._dropped_overflow = 0
        self._dropped_exhausted = 0
        self._dropped_shutdown = 0
        self._dropped_filtered = 0
        self._error_handler_failures = 0
        self.capacity_warn_pacer = WarnPacer()
        self.unowned_warn_pacer = WarnPacer()
        self._timeout_warn_timestamps = {}
        self._clock = time.monotonic
        self.current_execution: ExecutionMarker | None = None
        """Thread-visible marker of the execution currently on the loop thread, or None when idle.

        Read by the off-loop blocking-IO watchdog (Tier 1) to attribute a loop freeze to the app
        that caused it. Published via atomic attribute assignment in ``bind_execution_context`` and
        cleared in ``unbind_execution_context``.
        """

    @property
    def repository(self) -> TelemetryRepository:
        """Repository for all telemetry SQL writes, built on each access from the root's current database service.

        Each access returns a new object, so a test double replaces the property rather than patching one result.
        """
        return TelemetryRepository(self.hassette.database_service)

    @property
    def config_log_level(self) -> LogLevel:
        """Log level for this service, read from ``logging.command_executor`` in the config."""
        return self.hassette.config.logging.command_executor

    async def on_initialize(self) -> None:
        """Load the stored registration ids, so registrations know their row ids before their rows are written."""
        # read_db is open here because Hassette starts DatabaseService in its own wave before any later wave,
        # this executor's included (see Hassette's startup waves in core.py).
        await self.registration_ids.load(self.hassette.database_service.read_db)

    async def serve(self) -> None:
        """Drain the write queue in batches until shutdown, then flush remaining records.

        Uses asyncio.wait() with a timeout equal to max_flush_interval_seconds so that records
        never sit in the queue longer than that interval, even if the batch size
        threshold is not reached.  When the timeout fires (done is empty), whatever
        is currently in the queue is drained immediately.
        """
        mark_ready(self, reason="CommandExecutor started")
        flush_interval = self.hassette.config.database.max_flush_interval_seconds

        while True:
            get_fut = asyncio.create_task(self._write_queue.get())
            shutdown_fut = asyncio.create_task(self.shutdown_event.wait())

            done, pending = await asyncio.wait(
                [get_fut, shutdown_fut],
                timeout=flush_interval,
                return_when=asyncio.FIRST_COMPLETED,
            )

            # Cancel the pending futures to avoid task leaks
            for fut in pending:
                fut.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await fut

            if self.shutdown_event.is_set():
                # get_fut dequeued an item before shutdown was detected — re-enqueue so flush_queue() picks it up
                if get_fut in done and not get_fut.cancelled() and get_fut.exception() is None:
                    result = get_fut.result()
                    try:
                        self._write_queue.put_nowait(result)
                    except asyncio.QueueFull:
                        self._dropped_overflow += 1
                        self.logger.error(
                            "Write queue full during shutdown — dropping 1 record (total dropped: %d)",
                            self._dropped_overflow,
                        )
                await execution_pipeline.flush_queue(self)
                return

            if get_fut in done and not get_fut.cancelled() and get_fut.exception() is None:
                # An item arrived — drain the full queue in one batch
                try:
                    await execution_pipeline.drain_and_persist(self, first_item=get_fut.result())
                except Exception:  # broad: a persist failure must not kill the writer loop; drop the batch, keep going
                    self.logger.exception(
                        "drain_and_persist failed — records from this batch are dropped (already dequeued)"
                    )
            elif not done:
                # Timeout — timer fired; drain whatever accumulated without a triggering item
                if not self._write_queue.empty():
                    try:
                        await execution_pipeline.drain_and_persist(self)
                    except Exception:  # broad: same as above — log, drop the batch, keep the writer loop alive
                        self.logger.exception(
                            "drain_and_persist failed (timer flush) — records from this batch may be dropped"
                        )

    async def before_shutdown(self) -> None:
        """Wait for serve() to notice the shutdown and flush the queue, so the base class's cancel finds it done.

        ``Service`` cancels the serve task right after this hook. Without the wait, that cancel lands before serve()
        gets a loop turn to see ``shutdown_event``, and the final flush never runs. ``asyncio.wait`` doesn't cancel
        the serve task if this hook's own bound runs out; the base class's cancel does that.
        """
        if self._serve_task is not None and not self._serve_task.done():
            await asyncio.wait([self._serve_task])

    async def on_shutdown(self) -> None:
        """Count the records the flush didn't reach (its bound ran out) as shutdown drops, and log them."""
        left = 0
        while True:
            try:
                item = self._write_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            left += len(item.records) if isinstance(item, RetryableBatch) else 1
        if left:
            count_flush_timeout_drops(self, left)

    def get_drop_counters(self) -> tuple[int, int, int]:
        """Return (dropped_overflow, dropped_exhausted, dropped_shutdown) counters.

        Returns:
            A tuple of counters where:
            - overflow_count: records dropped because the write queue was full.
            - exhausted_count: records dropped because max retries were exceeded.
            - shutdown_count: records dropped during shutdown flush.
        """
        return (self._dropped_overflow, self._dropped_exhausted, self._dropped_shutdown)

    def get_filtered_count(self) -> int:
        """Return the count of framework-tier records filtered before reaching the write queue."""
        return self._dropped_filtered

    def get_error_handler_failures(self) -> int:
        """Return the count of user error handler invocations that raised or timed out.

        Incremented each time a user-registered error handler (bus or scheduler)
        raises an exception or times out during invocation.

        Returns:
            The cumulative error handler failure count for this session.
        """
        return self._error_handler_failures

    async def execute(self, cmd: InvokeHandler | ExecuteJob) -> None:
        """Execute a command (handler invocation or scheduled job)."""
        # A handler or job is never a lifecycle hook, but one that a hook set off inherits the hook's context.
        with use(HOOK_RUN, None):
            match cmd:
                case InvokeHandler():
                    await self.execute_handler(cmd)
                case ExecuteJob():
                    await self.execute_job(cmd)

    async def _execute(
        self,
        fn: Callable[[], Awaitable[None]],
        cmd: InvokeHandler | ExecuteJob,
        execution_id: str,
    ) -> ExecutionResult:
        """Core execution wrapper: time the call, capture errors, queue the record.

        Wraps ``track_execution()`` with a tier-aware exception contract:

        - ``CancelledError``   — record queued with status='cancelled', then re-raised.
        - deadline expired     — ``cmd.effective_timeout`` elapsed: record queued with
                                 status='timed_out', then swallowed. Warning logged by
                                 ``log_timeout_rate_limited``; not re-raised. A ``TimeoutError``
                                 raised by ``fn`` itself takes the ``Exception`` path below.
        - ``DependencyError``  — app tier: no traceback; framework tier: traceback included.
        - ``HassetteError``    — app tier: no traceback; framework tier: traceback included.
        - ``Exception``        — record queued with status='error', traceback included.
        - success              — record queued with status='success'.

        ``result`` is initialized before the ``async with`` block so that a
        ``CancelledError`` raised before ``track_execution()`` yields still has a
        safe default to queue.

        Args:
            fn: The async callable to execute (a zero-argument coroutine factory).
            cmd: The originating command, used to build the record in callers.
            execution_id: The UUIDv7 string generated by the calling method
                (execute_handler or execute_job) for this execution.

        Returns:
            The populated ``ExecutionResult``.
        """
        execution_start_ts = time.time()
        result = ExecutionResult(execution_id=execution_id, status=ExecutionStatus.CANCELLED)
        match cmd.source_tier:
            case "app":
                known: tuple[type[Exception], ...] = (DependencyError, HassetteError)
            case "framework":
                known = ()
            case _:
                raise AssertionError(f"Unexpected source_tier: {cmd.source_tier!r}")

        def enqueue_result_record() -> None:
            self.enqueue_record(
                execution_record_builder.build_execution_record(
                    cmd, result, execution_start_ts, execution_id, session_id=self.hassette.try_session_id()
                )
            )

        try:
            async with track_execution(known_errors=known, timeout=cmd.effective_timeout) as result:
                result.execution_id = execution_id
                await fn()
        except asyncio.CancelledError:
            enqueue_result_record()
            raise
        except Exception:  # noqa: S110 — intentional: ExecutionResult is populated and error logged upstream
            pass
        # result is available for both success and error paths
        if result.is_timed_out:
            # Check whether the sync worker thread is still running the submitted fn.
            # The handle was set by run_in_thread on this same asyncio task (same context),
            # so SYNC_WORKER_HANDLE.get() returns the same SyncWorkerHandle the worker mutates.
            # Three non-leak cases: (a) handle.thread is None — async handler or not-started
            # timeout; (b) handle.active is False — fn finished just before the timeout check,
            # but the pool thread is still alive (pool threads persist between jobs); (c) the
            # thread is no longer alive. Only an active, live thread is a genuine leak.
            handle = SYNC_WORKER_HANDLE.get()
            if handle is not None and handle.active and handle.thread is not None and handle.thread.is_alive():
                result.thread_leaked = True
                self.logger.warning(
                    "Sync worker thread still alive after timeout (%.1fms elapsed, thread=%s) — "
                    "worker will run to completion on the dedicated executor",
                    result.duration_ms,
                    handle.thread.name,
                )
            self.log_timeout_rate_limited(cmd, result)
        # Clear the handle unconditionally so a future invocation that reuses this asyncio
        # context cannot read a stale worker reference and report a false thread_leaked.
        SYNC_WORKER_HANDLE.set(None)
        enqueue_result_record()
        return result

    def log_timeout_rate_limited(self, cmd: InvokeHandler | ExecuteJob, result: ExecutionResult) -> None:
        """Log a timeout WARNING, rate-limited per entity (60s suppression window).

        Uses the in-memory ID (``listener_id`` for handlers, object identity for jobs)
        to key the suppression window. Lazily evicts stale entries (>60s old)
        during each check.
        """
        now = time.monotonic()

        match cmd:
            case InvokeHandler():
                entity_id = cmd.listener.listener_id
                label = f"listener_id={cmd.listener.listener_id}, topic={cmd.topic}"
            case ExecuteJob():
                entity_id = id(cmd.job)
                label = f"job_db_id={cmd.job_db_id}, name={cmd.job.name}"

        # Lazy eviction of stale entries, then cap to bound memory under sustained unavailability
        stale_ids = [k for k, ts in self._timeout_warn_timestamps.items() if now - ts > _TIMEOUT_WARN_SUPPRESS_SECS]
        for k in stale_ids:
            del self._timeout_warn_timestamps[k]
        if len(self._timeout_warn_timestamps) > _TIMEOUT_WARN_CACHE_MAX:
            self._timeout_warn_timestamps.clear()

        last_ts = self._timeout_warn_timestamps.get(entity_id)
        if last_ts is not None and now - last_ts < _TIMEOUT_WARN_SUPPRESS_SECS:
            return  # suppressed
        self._timeout_warn_timestamps[entity_id] = now

        self.logger.warning(
            "Execution timed out after %.1fms (%s, timeout=%.1fs)",
            result.duration_ms,
            label,
            cmd.effective_timeout,
        )

    def enqueue_record(self, record: ExecutionRecord) -> None:
        """Enqueue a record, dropping and logging if the queue is full. Delegates to execution_pipeline."""
        execution_pipeline.enqueue_record(self, record)

    def bind_execution_context(self, context: ExecutionContext) -> tuple[str, Token[str | None]]:
        """Set CURRENT_EXECUTION_ID and bind structlog context vars for the duration of an execution."""
        execution_id = str(uuid_utils.uuid7())
        token = CURRENT_EXECUTION_ID.set(execution_id)
        structlog.contextvars.bind_contextvars(**asdict(context))
        # Capture the owning task identity so a cross-thread reader can confirm this marker
        # names the task actually frozen on the loop, not a displaced one. This runs inside an
        # execute_handler/execute_job task in production; guard the no-running-loop case so a
        # direct synchronous call (tests) does not raise.
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None
        # Publish the thread-visible marker last, as a single atomic assignment, so the off-loop
        # watchdog reads a fully-formed snapshot of the execution now holding the loop thread.
        self.current_execution = ExecutionMarker(
            app_key=context.app_key,
            instance_name=context.instance_name,
            execution_id=execution_id,
            started_at=time.monotonic(),
            task_id=id(current_task) if current_task is not None else None,
            listener_id=context.listener_id,
            job_id=context.job_id,
        )
        return execution_id, token

    def unbind_execution_context(self, token: Token[str | None]) -> None:
        """Clear the execution marker and reset the ContextVar/structlog binding on exit.

        Paired with ``bind_execution_context``. Clearing the marker first (to ``None`` = idle) is
        deliberate: the off-loop watchdog reads only ``current_execution``, so a clear-first order
        means it can never attribute a stale execution once this returns. ``CURRENT_EXECUTION_ID``
        is thread-local, so its reset order relative to the marker is invisible to other threads.
        """
        self.current_execution = None
        CURRENT_EXECUTION_ID.reset(token)
        structlog.contextvars.unbind_contextvars(*(field.name for field in fields(ExecutionContext)))

    async def execute_handler(self, cmd: InvokeHandler) -> None:
        """Execute a listener handler invocation and queue the result record."""
        execution_id, token = self.bind_execution_context(
            ExecutionContext(
                app_key=cmd.listener.identity.app_key,
                instance_name=cmd.listener.identity.instance_name,
                execution_kind="handler",
                listener_id=cmd.listener_id,
            )
        )
        try:
            result = await self._execute(lambda: cmd.listener.invoker.invoke(cmd.event), cmd, execution_id)
            self.handle_failed_result(
                result,
                cmd.listener.invoker.task_bucket,
                note=f"in handler {cmd.listener!r} (topic={cmd.topic}, exec={execution_id})",
                error_handler=cmd.listener.invoker.error_handler or cmd.app_level_error_handler,
                build_ctx=lambda exc, tb: BusErrorContext(
                    exception=exc,
                    traceback=tb,
                    execution_id=execution_id,
                    topic=cmd.topic,
                    listener_name=repr(cmd.listener),
                    event=cmd.event,
                ),
                spawn_name="executor:bus_error_handler",
            )
        finally:
            self.unbind_execution_context(token)

    async def execute_job(self, cmd: ExecuteJob) -> None:
        """Execute a scheduled job and queue the result record."""
        execution_id, token = self.bind_execution_context(
            ExecutionContext(
                app_key=cmd.job.app_key,
                instance_name=cmd.job.instance_name,
                execution_kind="job",
                job_id=cmd.job_db_id,
            )
        )
        try:
            result = await self._execute(cmd.callable, cmd, execution_id)
            self.handle_failed_result(
                result,
                job_owner_bucket(cmd, fallback=self.task_bucket),
                note=f"in job {cmd.job.name!r} (job_db_id={cmd.job_db_id}, exec={execution_id})",
                error_handler=cmd.job.error_handler or cmd.app_level_error_handler,
                build_ctx=lambda exc, tb: SchedulerErrorContext(
                    exception=exc,
                    traceback=tb,
                    execution_id=execution_id,
                    job_name=cmd.job.name,
                    job_group=cmd.job.group,
                    args=cmd.job.args,
                    kwargs=dict(cmd.job.kwargs),
                ),
                spawn_name="executor:scheduler_error_handler",
            )
        finally:
            self.unbind_execution_context(token)

    def handle_failed_result(
        self,
        result: ExecutionResult,
        owner_bucket: TaskBucket,
        *,
        note: str,
        error_handler: "Callable | None",
        build_ctx: Callable[[BaseException, str], ErrorContext],
        spawn_name: str,
    ) -> None:
        """Report a failed listener or job run with its owner, then spawn its error handler.

        Only an error is reported (``_execute`` already logs a timeout, rate-limited); both run the error handler.
        ``build_ctx`` gets the exception and its formatted traceback, and is only called when a handler exists.
        """
        exc = result.exc
        if exc is None or not (result.is_error or result.is_timed_out):
            return
        if result.is_error:
            self.hassette.report_failure(bucket_owner(owner_bucket), exc, note=note)
        if error_handler is None:
            return
        ctx = build_ctx(exc, "".join(traceback.format_exception(exc)))
        self.spawn_error_handler(error_handler, ctx, owner_bucket, name=spawn_name)

    def spawn_error_handler(
        self, handler: "Callable", ctx: ErrorContext, owner_bucket: TaskBucket, *, name: str
    ) -> asyncio.Task[None] | None:
        """Run ``handler`` for a failed callback as a task named ``<name>:<handler>`` in its owner's bucket.

        Returns the task, or ``None`` when the owner has stopped: once its task-cancel stage has finished
        (``TaskBucket.shutdown_stage_finished``), nothing would cancel the handler, so it is skipped with a DEBUG
        line. The failure it would have handled is reported either way.
        """
        if owner_bucket.shutdown_stage_finished:
            owner_bucket.logger.debug("Owner of %s has stopped, so its error handler didn't run", ctx.log_label)
            return None
        # FIXME(#573): no per-listener/per-job rate-limit on error handler spawns — high-frequency
        # failures can accumulate unbounded concurrent tasks.
        coro = self.invoke_error_handler(handler, ctx, bucket_owner(owner_bucket))
        return owner_bucket.spawn(coro, name=f"{name}:{callable_short_name(handler)}")

    async def invoke_error_handler(
        self,
        handler: "Callable",
        ctx: ErrorContext,
        owner: Resource,
    ) -> None:
        """Invoke a user-registered error handler; its own failure or timeout is reported with ``owner``.

        Spawned in the failed callback's owner's bucket (the app's ``Bus`` or ``Scheduler``), so the error
        handler is cancelled when its app stops and its failures name the app.

        Note: CURRENT_EXECUTION_ID is set to the parent execution's ID via inherited
        context snapshot. This is intentional for error correlation but is not reset
        here — sub-tasks spawned by user error handler code will inherit the same ID.
        """
        async_handler = self.task_bucket.make_async_adapter(handler)
        timeout = self.hassette.config.lifecycle.error_handler_timeout_seconds
        label = ctx.log_label
        try:
            async with asyncio.timeout(timeout):
                await async_handler(ctx)
        except Exception as exc:  # broad: user error-handler code can raise anything; count and report
            self._error_handler_failures += 1
            if isinstance(exc, TimeoutError) and timeout is not None:
                note = f"error handler timed out after {timeout:.1f}s ({label})"
            else:
                note = f"raised by an error handler ({label})"
            self.hassette.report_failure(owner, exc, note=note)

    def register_listener(self, registration: ListenerRegistration) -> int:
        """Return the listeners row id for ``registration`` and queue its upsert, without waiting for the write.

        The id is always allocated, so a registered listener never has a ``None`` id. The write keeps its place in
        issue order and is never dropped (``DatabaseService.enqueue_never_drop``). A write that fails on the worker
        is reported once, naming the listener; the listener keeps its id.

        With no write queue (not started, or torn down) the id is still allocated and only the row write is skipped;
        each skipped write is reported.
        """
        row_id = self.registration_ids.row_id_for_listener(registration)
        what = f"listener {registration.name!r} of {registration.app_key}"
        if self.write_queue_open_or_report(what):
            self.queue_row_write(
                lambda: self.repository.register_listener(registration, row_id), f"{what} (id={row_id})"
            )
        return row_id

    def register_job(self, registration: ScheduledJobRegistration) -> int:
        """Return the scheduled_jobs row id for ``registration`` and queue its upsert; see ``register_listener``."""
        row_id = self.registration_ids.row_id_for_job(registration)
        what = f"job {registration.job_name!r} of {registration.app_key}"
        if self.write_queue_open_or_report(what):
            self.queue_row_write(lambda: self.repository.register_job(registration, row_id), f"{what} (id={row_id})")
        return row_id

    def mark_listener_cancelled(self, db_id: int) -> None:
        """Queue setting ``removed_at`` on the listeners row, in issue order; see ``register_listener``.

        With no write queue the removal still stands in memory; each skipped write is reported.
        """
        if self.write_queue_open_or_report(f"removal of listener id={db_id}"):
            self.queue_row_write(
                lambda: self.repository.mark_listener_cancelled(db_id), f"removal of listener id={db_id}"
            )

    def mark_job_removed(self, db_id: int) -> None:
        """Queue setting ``removed_at`` on the scheduled_jobs row, in issue order; see ``mark_listener_cancelled``."""
        if self.write_queue_open_or_report(f"removal of job id={db_id}"):
            self.queue_row_write(lambda: self.repository.mark_job_removed(db_id), f"removal of job id={db_id}")

    def write_queue_open_or_report(self, what: str) -> bool:
        """Whether ``hassette.db``'s write queue takes writes; when it doesn't, report the skipped row write.

        Not a pure check: a closed queue reports a failure as a side effect, once per skipped write
        (``report_failure`` doesn't deduplicate).
        """
        write_queue = self.hassette.database_service.write_queue
        if write_queue.is_open:
            return True
        self.hassette.report_failure(
            self,
            build_queue_unavailable_error(write_queue, "enqueue_never_drop"),
            note=f"the row write for {what} had no write queue; it was skipped",
        )
        return False

    def queue_row_write(self, make_write: "Callable[[], Coroutine[typing.Any, typing.Any, None]]", what: str) -> None:
        """Queue a registration-row write that is never dropped, reporting a failure with ``what`` in the note.

        The write's coroutine is created only when the worker runs it, so a write abandoned at shutdown leaves no
        never-awaited coroutine behind. The failure is reported here, rather than by the queue's worker, so the
        note names the listener or job.
        """

        async def write_or_report() -> None:
            try:
                await make_write()
            except Exception as exc:  # broad: any write failure is reported once and the registration stands
                self.hassette.report_failure(self, exc, note=f"the row write for {what} failed")

        self.hassette.database_service.enqueue_never_drop(write_or_report())

    async def upsert_app_manifest(self, manifest: "AppManifest") -> int:
        """Upsert an app manifest into the app_manifests table.

        Delegates to ``TelemetryRepository.upsert_app_manifest`` via ``DatabaseService.submit``.
        Callers are expected to isolate failures per-manifest (see
        ``AppLifecycleService.persist_manifests``) — this method does not swallow errors itself.

        Args:
            manifest: The app manifest to persist.

        Returns:
            The row ID of the inserted (or matched) row.
        """
        manifest_id = await self.hassette.database_service.submit(self.repository.upsert_app_manifest(manifest))
        return manifest_id

    async def mark_job_status(
        self,
        db_id: int,
        status: ScheduleStatus,
        reason: ScheduleStatusReason | None,
        *,
        next_run: float | None,
        fire_at: float | None,
        jitter: float | None,
    ) -> None:
        """Persist a schedule-status transition and the job's timing for a scheduled_jobs row.

        Delegates to ``TelemetryRepository.mark_job_status`` via ``DatabaseService.submit``.

        Args:
            db_id: The ``id`` of the ``scheduled_jobs`` row to update.
            status: The new ``schedule_status`` value.
            reason: The new ``schedule_status_reason`` value, or ``None``.
            next_run: Unjittered next fire time (epoch seconds), or ``None`` to clear it.
            fire_at: Actual dispatch time after jitter (epoch seconds), or ``None`` to clear it.
            jitter: Configured jitter upper bound (seconds), or ``None`` to clear it.
        """
        await self.hassette.database_service.submit(
            self.repository.mark_job_status(db_id, status, reason, next_run=next_run, fire_at=fire_at, jitter=jitter)
        )

    async def clear_stale_job_timing(self, live_job_ids: list[int]) -> None:
        """Clear the timing columns of every scheduled_jobs row not registered this session.

        Delegates to ``TelemetryRepository.clear_stale_job_timing`` via ``DatabaseService.submit``.

        Args:
            live_job_ids: ``id`` of every job registered this session. Empty clears every row.
        """
        await self.hassette.database_service.submit(self.repository.clear_stale_job_timing(live_job_ids))

    async def reconcile_registrations(
        self,
        app_key: str,
        live_listener_ids: list[int],
        live_job_ids: list[int],
        *,
        instance_name: str | None = None,
    ) -> None:
        """Reconcile listener and job registrations for an app after initialization.

        Retires every non-live listener, and deletes or retires non-live jobs by whether they
        have execution history. Delegates to ``TelemetryRepository.reconcile_registrations``
        via ``DatabaseService.submit``.

        Callers must wait for the database before collecting the live IDs. Nothing here may yield to the event
        loop before ``submit()`` queues the write: a registration made in between would be missing from the
        live IDs, and its row would be retired or deleted.

        Args:
            app_key: The app key to reconcile.
            live_listener_ids: IDs of currently active listener rows.
            live_job_ids: IDs of currently active scheduled_job rows.
            instance_name: When provided, scopes reconciliation to this instance only, so
                restarting one instance does not retire sibling instances' rows. When None
                (default), reconciliation is app_key-scoped only — unchanged behavior.
        """
        await self.hassette.database_service.submit(
            self.repository.reconcile_registrations(
                app_key,
                live_listener_ids,
                live_job_ids,
                instance_name=instance_name,
            )
        )

    def record_blocking_event(self, event: WatchdogEvent | MonkeypatchEvent) -> None:
        """Persist a blocking event row. Must be called on the loop thread.

        Tier 1 (watchdog): the daemon thread marshals via ``loop.call_soon_threadsafe``
        so this method always runs on the loop thread regardless of which tier detected
        the event. Tier 2 (monkeypatch) calls this directly from the wrapper, which
        already executes on the loop thread.

        Enqueues the DB write fire-and-forget via ``database_service.enqueue()``, which
        returns immediately and drops on a full write queue rather than accumulating
        suspended tasks under a detection storm.

        Args:
            event: A ``WatchdogEvent`` (tier='watchdog') or ``MonkeypatchEvent``
                (tier='monkeypatch') describing the detected blocking call.
        """
        session_id = self.hassette.try_session_id()

        if isinstance(event, WatchdogEvent):
            # Tier 1 has no call-site location; the captured stack is the closest equivalent.
            primitive = None
            source_location = event.stack_text
            stall_duration_ms = event.stall_duration_ms
        else:
            # Tier 2 fires before the call runs, so there is no stall to measure.
            primitive = event.primitive
            source_location = event.source_location
            stall_duration_ms = None

        blocking_event = BlockingEvent(
            session_id=session_id,
            app_key=event.app_key,
            instance_name=event.instance_name,
            execution_id=event.execution_id,
            tier=event.tier,
            primitive=primitive,
            source_location=source_location,
            stall_duration_ms=stall_duration_ms,
            detected_ts=event.detected_at,
            source_tier="app" if event.app_key is not None else "framework",
            reason=event.reason,
            frames=list(event.frames) or None,
        )

        # Fire-and-forget telemetry: enqueue() drops on a full write queue (and logs the
        # drop) rather than suspending an unbounded number of spawned tasks under a Tier 2
        # detection storm. Blocking-event rows are diagnostic, not a completion contract.
        #
        # enqueue() raises WriteQueueUnavailableError if the database service queue isn't live
        # yet (before on_initialize) or after shutdown. The Tier 2 monkeypatch guard can fire in exactly
        # those windows — and it runs inside the wrapped primitive (e.g. socket.send), where a
        # raised exception would crash the caller. The detection path is observational, so a
        # not-yet-ready queue drops the row instead of propagating.
        try:
            self.hassette.database_service.enqueue(self.repository.insert_blocking_event(blocking_event))
        except WriteQueueUnavailableError:
            self.logger.debug("Database service not ready — dropping blocking-event row")


def job_owner_bucket(cmd: ExecuteJob, *, fallback: TaskBucket) -> TaskBucket:
    """The bucket a job runs in: its owning ``Scheduler``'s, else its ``SchedulerService``'s, else ``fallback``."""
    if cmd.job._scheduler is not None:
        return cmd.job._scheduler.task_bucket
    if cmd.job._scheduler_service is not None:
        return cmd.job._scheduler_service.task_bucket
    return fallback
