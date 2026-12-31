"""Batch drain/retry/persist pipeline for CommandExecutor's telemetry write queue.

Every function here takes ``executor: "CommandExecutor"`` as an explicit first argument and
operates on its state (``execution_queue``, ``clock``, etc.) and counts drops on ``Hassette.pipeline_counters``.
Internal calls among these functions — and from ``CommandExecutor.serve()``/``_execute()`` into them —
are plain module-level calls (e.g. ``persist_batch(executor, ...)``); there is no corresponding
``CommandExecutor.persist_batch`` method. Tests that need to observe a substitute implementation
patch the module attribute directly (e.g. ``monkeypatch.setattr(execution_pipeline,
"persist_batch", fake_persist)``).
"""

import asyncio
import contextlib
import random
import sqlite3
import time
import typing
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace

from hassette_wire import ExecutionStatus

from hassette.core.execution_record import ExecutionRecord
from hassette.events.hassette import HassetteExecutionCompletedEvent
from hassette.pipeline_counters import PipelineCounter

if typing.TYPE_CHECKING:
    from hassette.core.command_executor import CommandExecutor

_MAX_RETRY_COUNT = 3
UNOWNED_WARN_RATE_LIMIT_SECONDS = 30.0
_BATCH_DRAIN_CAP = 100
_RETRY_BACKOFF_BASE_SECONDS = 1.0


@dataclass
class RetryableBatch:
    """A batch of records that failed to persist and should be retried.

    Attributes:
        records: Unified execution records to retry.
        retry_count: Number of times this whole batch has been retried by the executor.
            Unrelated to ``ExecutionRecord.retry_count`` (a per-row schema column that is
            currently always 0); this one drives the in-memory retry/backoff loop.
        not_before: Monotonic timestamp (time.monotonic()) before which this batch
            must not be retried. Zero means eligible immediately.
    """

    records: list[ExecutionRecord] = field(default_factory=list)
    retry_count: int = 0
    not_before: float = 0.0


def should_persist_framework_record(executor: "CommandExecutor", record: ExecutionRecord) -> bool:
    """Decide whether a framework-tier execution record should be persisted.

    App-tier records bypass this check entirely. Framework-tier records are
    persisted when they are anomalous (error/slow) and sampled otherwise.
    """
    db_config = executor.hassette.config.database

    if db_config.framework_record_errors and record.status != ExecutionStatus.SUCCESS:
        return True

    if db_config.framework_record_slow_ms is not None and record.duration_ms > db_config.framework_record_slow_ms:
        return True

    if db_config.framework_record_sample_rate >= 1.0:
        return True
    if db_config.framework_record_sample_rate > 0.0:
        return random.random() < db_config.framework_record_sample_rate  # noqa: S311

    return False


def enqueue_record(executor: "CommandExecutor", record: ExecutionRecord) -> None:
    """Enqueue a record, dropping and logging if the queue is full.

    Framework-tier records are filtered before reaching the queue: only anomalous
    records (errors, slow executions) are persisted unconditionally; routine
    successes are sampled at the configured rate.

    Also logs a WARNING when the queue exceeds the configured capacity threshold
    (rate-limited), per lifecycle.command_executor_capacity_warn_threshold /
    lifecycle.command_executor_capacity_warn_rate_limit_seconds.
    """
    if record.source_tier == "framework" and not should_persist_framework_record(executor, record):
        count_drop(executor, PipelineCounter.EXECUTION_FILTER_FRAMEWORK_SAMPLED)
        return
    max_size = executor.execution_queue.maxsize
    current_size = executor.execution_queue.qsize()
    lifecycle = executor.hassette.config.lifecycle

    # Capacity warning (rate-limited)
    if max_size > 0 and current_size >= max_size * lifecycle.command_executor_capacity_warn_threshold:
        if executor.capacity_warn_pacer.allow(lifecycle.command_executor_capacity_warn_rate_limit_seconds):
            executor.logger.warning(
                "Write queue at %d/%d (%.0f%%) — high telemetry load",
                current_size,
                max_size,
                (current_size / max_size) * 100,
            )

    try:
        executor.execution_queue.put_nowait(record)
    except asyncio.QueueFull:
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW)
        executor.logger.error(
            "Write queue full (%d/%d) — dropping record (total dropped: %d)",
            current_size,
            max_size,
            total,
        )


async def drain_and_persist(
    executor: "CommandExecutor",
    first_item: ExecutionRecord | RetryableBatch | None = None,
) -> None:
    """Drain up to ``_BATCH_DRAIN_CAP`` queue items and persist them to DB.

    Separates fresh ExecutionRecord items from RetryableBatch items.
    RetryableBatch items are processed separately to preserve their retry_count.

    Note: the ``_BATCH_DRAIN_CAP`` cap applies to *queue items*, not total records.
    A single RetryableBatch counts as 1 queue item but may contain a full
    prior batch's worth of records. This is acceptable for append-only
    telemetry — a large single transaction at recovery time is benign.

    Retry batches still inside their backoff window are held back while this call waits for the
    earliest ``not_before``, the next queue item, or shutdown, whichever comes first, and then
    go back on the queue (see ``wait_out_backoff()``), so ``serve()`` does not spin re-dequeuing them.

    Args:
        executor: The owning CommandExecutor instance.
        first_item: An already-dequeued item to include as the first record.
            When provided, at most ``_BATCH_DRAIN_CAP - 1`` additional items are drained
            from the queue so that the total batch size stays at ``_BATCH_DRAIN_CAP``.
    """
    fresh_records: list[ExecutionRecord] = []
    retry_batches: list[RetryableBatch] = []

    def _classify(item: ExecutionRecord | RetryableBatch) -> None:
        if isinstance(item, RetryableBatch):
            retry_batches.append(item)
        elif isinstance(item, ExecutionRecord):
            fresh_records.append(item)
        else:
            typing.assert_never(item)

    if first_item is not None:
        _classify(first_item)

    for _ in range(_BATCH_DRAIN_CAP - 1 if first_item is not None else _BATCH_DRAIN_CAP):
        try:
            item = executor.execution_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        _classify(item)

    # Records off the queue that no persist_batch() call has finished with, deferred retries included: what a
    # raise here would lose.
    unhandled = len(fresh_records) + sum(len(batch.records) for batch in retry_batches)
    try:
        if fresh_records:
            await persist_batch(executor, fresh_records)
            unhandled -= len(fresh_records)

        # Process each RetryableBatch separately to preserve its retry_count.
        # Batches whose backoff window has not yet elapsed are held back and waited out below.
        now = time.monotonic()
        deferred: list[RetryableBatch] = []
        for batch in retry_batches:
            if batch.not_before > now:
                deferred.append(batch)
                continue
            await persist_batch(executor, batch.records, retry_count=batch.retry_count)
            unhandled -= len(batch.records)
    except asyncio.CancelledError:
        # The shutdown bound ran out mid-write. These records are off the queue, so on_shutdown() can't see them.
        # An upper bound: a write the worker had started may still commit.
        count_flush_timeout_drops(executor, unhandled)
        raise
    except Exception:  # count the loss, then let serve() log it and keep the writer loop alive
        count_drop(executor, PipelineCounter.EXECUTION_WRITE_DRAIN_FAILED, unhandled)
        raise

    if deferred:
        await wait_out_backoff(executor, deferred)


async def wait_out_backoff(executor: "CommandExecutor", deferred: list[RetryableBatch]) -> None:
    """Wait until the earliest deferred ``not_before``, the next queue item, or shutdown, then re-enqueue.

    Re-enqueueing the deferred batches straight away would make ``serve()`` dequeue them again at
    once and spin for the whole backoff window. Holding them off the queue while waiting on
    ``get()`` lets any queued or newly arriving record end the wait immediately, so a deferred
    retry never delays other telemetry. A wake-up item goes back on the queue ahead of the
    deferred batches for the next drain to pick up; on shutdown everything is re-enqueued for
    ``flush_queue()``.
    """
    delay = max(min(b.not_before for b in deferred) - time.monotonic(), 0.0)
    get_fut = asyncio.create_task(executor.execution_queue.get())
    shutdown_fut = asyncio.create_task(executor.shutdown_event.wait())
    try:
        await asyncio.wait([get_fut, shutdown_fut], timeout=delay, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for fut in (get_fut, shutdown_fut):
            fut.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await fut
        woken_by = [get_fut.result()] if not get_fut.cancelled() and get_fut.exception() is None else []
        for item in [*woken_by, *deferred]:
            try:
                executor.execution_queue.put_nowait(item)
            except asyncio.QueueFull:
                drop_count = len(item.records) if isinstance(item, RetryableBatch) else 1
                total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW, drop_count)
                executor.logger.error(
                    "Write queue full while re-enqueueing after a retry backoff wait "
                    "— dropping %d records (total overflow: %d)",
                    drop_count,
                    total,
                )


async def flush_queue(executor: "CommandExecutor") -> None:
    """Drain and persist ALL remaining items in the write queue.

    Called during shutdown to ensure no records are lost.
    Unlike drain_and_persist, there is no size limit.

    Wraps persist_batch in try/except — DB may already be closed at shutdown. Passes
    ``shutdown=True`` through to ``persist_batch()`` so a retryable failure is dropped as a
    shutdown loss instead of being re-enqueued; see ``retry_or_drop()``.
    """
    records: list[ExecutionRecord] = []

    while True:
        try:
            item = executor.execution_queue.get_nowait()
        except asyncio.QueueEmpty:
            break

        if isinstance(item, RetryableBatch):
            # retry_count and not_before intentionally bypassed — during shutdown,
            # we make a single best-effort persist regardless of backoff state.
            records.extend(item.records)
        elif isinstance(item, ExecutionRecord):
            records.append(item)
        else:
            typing.assert_never(item)

    if not records:
        return

    try:
        await persist_batch(executor, records, shutdown=True)
    except asyncio.CancelledError:
        # The flush bound ran out mid-write and the serve task was cancelled. The batch is already off the queue, so
        # on_shutdown() can't see it; count it here, where it is still in scope.
        count_flush_timeout_drops(executor, len(records))
        raise
    except Exception:  # broad: best-effort shutdown flush must not abort shutdown; count the drop and return
        drop_count = len(records)
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_SHUTDOWN, drop_count)
        executor.logger.error(
            "flush_queue: failed to persist %d records during shutdown — dropped (total shutdown: %d)",
            drop_count,
            total,
        )


async def persist_batch(
    executor: "CommandExecutor",
    records: list[ExecutionRecord],
    *,
    retry_count: int = 0,
    shutdown: bool = False,
) -> None:
    """Write a batch of unified execution records to the DB in a single transaction.

    Session injection:
    - Records with session_id=None are updated to the current session_id at drain time.
    - Records with no session available are dropped with a warning.

    Error classification:
    - sqlite3.OperationalError / TimeoutError (write queue backed up) → retry via RetryableBatch
      (up to ``_MAX_RETRY_COUNT`` retries), unless ``shutdown`` — see ``retry_or_drop()``.
    - sqlite3.IntegrityError → FK violation path (row-by-row fallback).
    - sqlite3.DataError / sqlite3.ProgrammingError → non-retryable, drop + REGRESSION log.
    - Other Exception → non-retryable, drop + ERROR log.

    Args:
        executor: The owning CommandExecutor instance.
        records: Unified execution records to insert into executions.
        retry_count: The number of times this batch has already been retried.
        shutdown: Whether this call is part of ``flush_queue()``'s shutdown drain; see
            ``retry_or_drop()``.
    """
    current_session_id = executor.hassette.try_session_id()

    if current_session_id is not None:
        records = [dataclass_replace(r, session_id=current_session_id) if r.session_id is None else r for r in records]
    else:
        # Session still not ready — drop records with None session_id
        no_session = [r for r in records if r.session_id is None]
        if no_session:
            count_drop(executor, PipelineCounter.EXECUTION_WRITE_NO_SESSION, len(no_session))
            executor.logger.warning(
                "Session not yet created at drain time — dropping %d record(s) with no session_id",
                len(no_session),
            )
        records = [r for r in records if r.session_id is not None]

    if not records:
        return

    try:
        await executor.hassette.database_service.submit(executor.repository.persist_execution_batch(records))
        await emit_completion_events(executor, records)
    except (sqlite3.OperationalError, TimeoutError) as exc:
        # Retryable. OperationalError is a transient DB error (disk I/O, locked, etc.) that
        # rolled the batch back. TimeoutError means the batch sat in a backed-up DB write queue
        # past its limit and was withdrawn; submit() guarantees it never ran, so no double insert.
        await retry_or_drop(executor, records, retry_count, exc, shutdown=shutdown)

    except sqlite3.IntegrityError:
        # FK violation — fall back to row-by-row INSERT
        await handle_fk_violation(executor, records, retry_count=retry_count, shutdown=shutdown)

    except (sqlite3.DataError, sqlite3.ProgrammingError) as exc:
        # Non-retryable schema/data mismatch — this is a regression
        drop_count = len(records)
        count_drop(executor, PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR, drop_count)
        executor.logger.error(
            "REGRESSION: Non-retryable DB error (%s) — dropping %d record(s): %s",
            type(exc).__name__,
            drop_count,
            exc,
        )

    except Exception as exc:  # broad: last-resort guard so an unknown DB error can't escape into the writer loop
        # Unknown error — drop and log at ERROR
        drop_count = len(records)
        count_drop(executor, PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR, drop_count)
        executor.logger.error(
            "Unexpected error persisting %d telemetry record(s) — dropping: %s",
            drop_count,
            exc,
        )


async def retry_or_drop(
    executor: "CommandExecutor",
    records: list[ExecutionRecord],
    retry_count: int,
    exc: Exception,
    *,
    shutdown: bool = False,
) -> None:
    """Re-enqueue a batch whose write did not commit as a ``RetryableBatch``, or drop it.

    Drops the batch when it has used up ``_MAX_RETRY_COUNT`` retries (counted as exhausted) or the
    executor's own write queue has no room for it (counted as overflow).

    ``shutdown=True`` skips the retry entirely and drops it as a shutdown loss instead:
    this call is on ``flush_queue()``'s one-shot shutdown drain, which runs exactly once and
    never reads ``execution_queue`` again afterward, so a re-enqueued batch would sit there
    forever — silently lost, and never counted.

    Args:
        executor: The owning CommandExecutor instance.
        records: Unified execution records to retry.
        retry_count: The number of times this batch has already been retried.
        exc: The retryable error that failed this attempt, for the log line.
        shutdown: Whether this call is part of the one-shot shutdown flush.
    """
    drop_count = len(records)
    if shutdown:
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_SHUTDOWN, drop_count)
        executor.logger.error(
            "%s persisting batch during shutdown flush — dropping %d record(s) (total shutdown: %d): %s",
            type(exc).__name__,
            drop_count,
            total,
            exc,
        )
        return
    if retry_count >= _MAX_RETRY_COUNT:
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED, drop_count)
        executor.logger.error(
            "Max retries (%d) exceeded for %d record(s) — dropping (total retries exhausted: %d): %s",
            _MAX_RETRY_COUNT,
            drop_count,
            total,
            exc,
        )
        return
    executor.logger.warning(
        "%s persisting batch — re-enqueueing as RetryableBatch (attempt %d/%d): %s",
        type(exc).__name__,
        retry_count + 1,
        _MAX_RETRY_COUNT,
        exc,
    )
    try:
        await asyncio.sleep(0)  # yield event loop before retry to avoid starving fresh records
        executor.execution_queue.put_nowait(
            RetryableBatch(
                records=list(records),
                retry_count=retry_count + 1,
                not_before=time.monotonic() + _RETRY_BACKOFF_BASE_SECONDS * (retry_count + 1),
            )
        )
    except asyncio.QueueFull:
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW, drop_count)
        executor.logger.error(
            "Write queue full while re-enqueueing retry batch — dropping %d records (total overflow: %d)",
            drop_count,
            total,
        )


async def handle_fk_violation(
    executor: "CommandExecutor",
    records: list[ExecutionRecord],
    *,
    retry_count: int = 0,
    shutdown: bool = False,
) -> None:
    """Handle an IntegrityError by re-inserting records with FK fallback.

    Uses a single database_service.submit() call (one queue slot, one
    transaction) to process all records row-by-row, dropping each record that
    still fails (see ``DatabaseRepository.persist_execution_batch_with_fk_fallback``).

    A queue-wait ``TimeoutError`` from ``submit()`` means the fallback write never ran, so the
    batch is retried through ``retry_or_drop()`` like any other retryable failure; its retry
    replays the normal insert and re-enters this fallback if the FK violation still holds.

    Args:
        executor: The owning CommandExecutor instance.
        records: Unified execution records to insert individually.
        retry_count: The number of times this batch has already been retried.
        shutdown: Whether this call is part of ``flush_queue()``'s one-shot shutdown drain —
            forwarded to ``retry_or_drop()`` unchanged.
    """
    try:
        dropped = await executor.hassette.database_service.submit(
            executor.repository.persist_execution_batch_with_fk_fallback(records, executor.registration_ids)
        )
        dropped_ids = {id(r) for r in dropped}
        await emit_completion_events(executor, [r for r in records if id(r) not in dropped_ids])
    except TimeoutError as exc:
        await retry_or_drop(executor, records, retry_count, exc, shutdown=shutdown)
    except Exception as exc:  # broad: the row-by-row fallback is the last resort; count the drop rather than raise
        drop_count = len(records)
        total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR, drop_count)
        executor.logger.error(
            "FK violation fallback failed entirely — dropping %d record(s) (total non-retryable: %d): %s",
            drop_count,
            total,
            exc,
        )


async def emit_completion_events(
    executor: "CommandExecutor",
    records: list[ExecutionRecord],
) -> None:
    """Emit bus topic events for persisted execution records.

    Fires ``HASSETTE_EVENT_EXECUTION_COMPLETED`` for each app-tier execution
    (both handler and job kinds). The payload's ``kind`` field distinguishes
    handler from job completions.

    Payloads include ``app_key`` sourced directly from the
    in-memory record (populated at build time from the Listener/Job object).

    Errors are suppressed so that emission failures never affect telemetry persistence.
    """
    try:
        app_records = [r for r in records if r.source_tier == "app"]
        # Regression guard: an app-tier completion should always carry an owner.
        # An empty app_key means registration misfired (e.g. an app reload racing
        # the meta lookup). Rate-limited since a sustained storm would otherwise
        # log once per drain tick.
        unowned = sum(1 for r in app_records if not r.app_key)
        if unowned:
            if executor.unowned_warn_pacer.allow(UNOWNED_WARN_RATE_LIMIT_SECONDS, now=executor.clock()):
                executor.logger.warning(
                    "Emitting %d app-tier completion event(s) with empty app_key — telemetry will be unattributed",
                    unowned,
                )
        for record in app_records:
            exec_event = HassetteExecutionCompletedEvent.from_record(
                kind=record.kind,
                status=record.status,
                duration_ms=record.duration_ms,
                listener_id=record.listener_id,
                job_id=record.job_id,
                app_key=record.app_key,
                error_type=record.error_type,
                thread_leaked=record.thread_leaked,
            )
            await executor.hassette.send_event(exec_event)
    except Exception:  # broad: completion events are best-effort; records are already persisted, so never raise
        executor.logger.debug("Failed to emit completion events — ignoring", exc_info=True)


def count_flush_timeout_drops(executor: "CommandExecutor", count: int) -> None:
    """Count ``count`` records the shutdown flush ran out of time to persist as shutdown drops, and log them."""
    total = count_drop(executor, PipelineCounter.EXECUTION_WRITE_SHUTDOWN, count)
    executor.logger.error(
        "Shutdown flush ran out of time: %d records left unpersisted (total shutdown drops: %d)",
        count,
        total,
    )


def count_drop(executor: "CommandExecutor", counter: PipelineCounter, n: int = 1) -> int:
    """Add ``n`` dropped or skipped records to ``counter`` and return its new total, for the log line."""
    executor.hassette.pipeline_counters.increment(counter, n)
    return executor.hassette.pipeline_counters.get(counter)
