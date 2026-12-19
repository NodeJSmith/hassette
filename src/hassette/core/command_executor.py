"""CommandExecutor service: executes handler invocations and scheduled jobs with telemetry."""

import asyncio
import contextlib
import time
import traceback
import typing
from collections.abc import Awaitable, Callable
from contextvars import Token
from dataclasses import asdict, dataclass, fields
from typing import ClassVar, Literal

import structlog.contextvars
import uuid_utils
from hassette_wire import ExecutionStatus, LogLevel, ScheduleStatus, ScheduleStatusReason

from hassette.bus.error_context import BusErrorContext
from hassette.commands import ExecuteJob, InvokeHandler
from hassette.context import CURRENT_EXECUTION_ID
from hassette.core import execution_pipeline, execution_record_builder
from hassette.core.block_io_guard import MonkeypatchEvent
from hassette.core.database_service import DatabaseService
from hassette.core.execution_pipeline import RetryableBatch
from hassette.core.execution_record import ExecutionRecord
from hassette.core.loop_watchdog import WatchdogEvent
from hassette.core.registration import ListenerRegistration, ScheduledJobRegistration
from hassette.core.sync_executor import SYNC_WORKER_HANDLE
from hassette.core.telemetry.repository import TelemetryRepository
from hassette.error_context import ErrorContext
from hassette.exceptions import DependencyError, HassetteError, WriteQueueUnavailableError
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.resources.service import Service
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.schemas.log_models import BlockingEvent
from hassette.task_bucket.task_bucket import TaskBucket, bucket_owner
from hassette.utils.execution import ExecutionResult, track_execution
from hassette.utils.warn_pacer import WarnPacer

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.config.classes import AppManifest

_TIMEOUT_WARN_SUPPRESS_SECS = 60.0
_TIMEOUT_WARN_CACHE_MAX = 1000


@dataclass(frozen=True, kw_only=True)
class ExecutionContext:
    """Correlation fields identifying one handler or job execution.

    Built at the call site (``execute_handler``/``execute_job``) and passed whole to
    ``CommandExecutor.bind_execution_context``, which binds every field as a structlog
    contextvar. A new correlation field is added here and bound there; callers that don't
    set it are unaffected. ``unbind_execution_context`` unbinds every field by name.

    An empty ``app_key`` is normalized to ``None`` on construction, so every consumer sees
    the same value.
    """

    app_key: str | None
    instance_name: str | None
    execution_kind: Literal["handler", "job"] | None = None
    listener_id: int | None = None
    job_id: int | None = None

    def __post_init__(self) -> None:
        if not self.app_key:
            object.__setattr__(self, "app_key", None)


@dataclass(frozen=True)
class ExecutionMarker:
    """Immutable snapshot of the execution currently holding the loop thread.

    Published to ``CommandExecutor.current_execution`` via a single atomic attribute
    assignment so an off-loop watchdog thread can read it without a lock. A separate OS
    thread cannot read another thread's ``ContextVar``, so the blocking-IO watchdog reads
    this plain attribute instead of ``CURRENT_EXECUTION_ID``. Frozen (immutable) so a reader
    can never observe a half-mutated marker — replacement is always a whole-object rebind.

    Single-slot semantics: the marker reflects the most recent ``bind_execution_context``
    that has not yet been unbound. While the loop thread is *frozen* by a blocking call no
    interleaving occurs, so the marker usually names the execution that froze it. But a handler
    that yields (``await``) and is then displaced by another execution leaves a stale marker:
    the loop is responsive across the ``await``, yet a later synchronous block by the *displacing*
    execution (or by framework code) makes the single slot name the wrong owner. ``task_id`` guards
    against this — a reader compares it against the task actually running on the loop during the
    freeze and refuses to attribute when they differ (see ``LoopWatchdog`` and the Tier 2 guard).

    ``started_at`` is ``time.monotonic()`` (process-wide, readable across threads) for measuring
    how long the execution has held the loop. ``task_id`` is ``id(asyncio.current_task())`` captured
    at bind — the identity of the asyncio Task that owns this execution.
    """

    app_key: str | None
    instance_name: str | None
    execution_id: str
    started_at: float
    task_id: int | None = None
    """``id()`` of the owning ``asyncio.Task``, or ``None`` if bound outside a task."""
    listener_id: int | None = None
    """Listener row id when the execution is a bus handler, else ``None``."""
    job_id: int | None = None
    """Scheduled-job row id when the execution is a job, else ``None``."""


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
            self._dropped_shutdown += left
            self.logger.error(
                "Shutdown flush ran out of time: %d records left unpersisted (total shutdown drops: %d)",
                left,
                self._dropped_shutdown,
            )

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
        """Execute a command (handler invocation or scheduled job).

        Args:
            cmd: The command to execute.
        """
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
        spawn_error_handler(self, error_handler, ctx, owner_bucket, name=spawn_name)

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

    async def register_listener(self, registration: ListenerRegistration) -> int:
        """Insert a listener registration into the listeners table.

        Args:
            registration: The listener registration data.

        Returns:
            The row ID of the inserted row.
        """
        listener_id = await self.hassette.database_service.submit(self.repository.register_listener(registration))
        return listener_id

    async def register_job(self, registration: ScheduledJobRegistration) -> int:
        """Insert a scheduled job registration into the scheduled_jobs table.

        Args:
            registration: The scheduled job registration data.

        Returns:
            The row ID of the inserted row.
        """
        job_id = await self.hassette.database_service.submit(self.repository.register_job(registration))
        return job_id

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

    async def mark_job_removed(self, db_id: int) -> None:
        """Set ``removed_at`` on the scheduled_jobs row to persist durable removal state.

        Delegates to ``TelemetryRepository.mark_job_removed`` via ``DatabaseService.submit``.

        Args:
            db_id: The ``id`` of the ``scheduled_jobs`` row to mark as removed.
        """
        await self.hassette.database_service.submit(self.repository.mark_job_removed(db_id))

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

    async def mark_listener_cancelled(self, db_id: int) -> None:
        """Set ``removed_at`` on the listeners row to persist durable removal state.

        Delegates to ``TelemetryRepository.mark_listener_cancelled`` via ``DatabaseService.submit``.

        Args:
            db_id: The ``id`` of the ``listeners`` row to mark as removed.
        """
        await self.hassette.database_service.submit(self.repository.mark_listener_cancelled(db_id))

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

        Args:
            app_key: The app key to reconcile.
            live_listener_ids: IDs of currently active listener rows.
            live_job_ids: IDs of currently active scheduled_job rows.
            instance_name: When provided, scopes reconciliation to this instance only, so
                restarting one instance does not retire sibling instances' rows. When None
                (default), reconciliation is app_key-scoped only — unchanged behavior.
        """
        await self.hassette.wait_for_ready([self.hassette.database_service])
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


def spawn_error_handler(
    executor: CommandExecutor, handler: "Callable", ctx: ErrorContext, owner_bucket: TaskBucket, *, name: str
) -> None:
    """Run ``handler`` for a failed callback as a task in its owner's bucket, unless that owner has stopped.

    Once the owner's task-cancel stage has finished (``TaskBucket.shutdown_stage_finished``), nothing would cancel
    the handler, so it is skipped with a DEBUG line. The failure it would have handled is reported either way.
    """
    if owner_bucket.shutdown_stage_finished:
        owner_bucket.logger.debug("Owner of %s has stopped, so its error handler didn't run", ctx.log_label)
        return
    # FIXME(#573): no per-listener/per-job rate-limit on error handler spawns — high-frequency
    # failures can accumulate unbounded concurrent tasks.
    owner_bucket.spawn(executor.invoke_error_handler(handler, ctx, bucket_owner(owner_bucket)), name=name)


def job_owner_bucket(cmd: ExecuteJob, *, fallback: TaskBucket) -> TaskBucket:
    """The bucket a job runs in: its owning ``Scheduler``'s, else its ``SchedulerService``'s, else ``fallback``."""
    if cmd.job._scheduler is not None:
        return cmd.job._scheduler.task_bucket
    if cmd.job._scheduler_service is not None:
        return cmd.job._scheduler_service.task_bucket
    return fallback
