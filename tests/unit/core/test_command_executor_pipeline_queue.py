"""Unit tests for CommandExecutor write-pipeline bounded queue and retry/backoff behavior.

Companion files: ``test_command_executor_pipeline_persist.py`` covers ``build_record`` and
flush/persist behavior; ``test_command_executor_pipeline_serve.py`` covers the ``serve()`` loop,
blocking-event handling, and completion-event warnings. Together these three files replace the
former ``test_command_executor_pipeline.py``.

Tests cover:
- Bounded queue with overflow handling
- RetryableBatch expansion in drain
- Error classification in persist_batch
- FK violation row-by-row fallback
- RetryableBatch.not_before backoff deferral (#656)
"""

import sqlite3
import time
from collections.abc import Callable, Coroutine
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.core import execution_pipeline
from hassette.core.command_executor import CommandExecutor
from hassette.core.execution_pipeline import _MAX_RETRY_COUNT, RetryableBatch
from hassette.core.execution_record import ExecutionRecord
from hassette.pipeline_counters import ExecutionDropTotals, PipelineCounter, execution_drop_totals
from tests.support.factories import make_execution_record

from .conftest import init_executor, make_invocation

pytestmark = pytest.mark.usefixtures("patch_command_executor_repository")


def make_job_record(
    job_id: int | None = 1,
    session_id: int = 1,
    source_tier: str = "app",
) -> ExecutionRecord:
    return make_execution_record(
        kind="job",
        listener_id=None,
        job_id=job_id,
        session_id=session_id,
        source_tier=source_tier,  # pyright: ignore[reportArgumentType]
        execution_start_ts=time.time(),
        duration_ms=1.0,
        execution_id=None,
    )


async def direct_submit(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run a queued database_service.submit() coroutine inline, bypassing the real submit
    queue — the persist_batch() tests below all need this same bypass, differing only in what
    they mock persist_execution_batch to do.
    """
    return await coro


def assert_requeued_as_retryable_batch(
    executor: CommandExecutor, expected_record: ExecutionRecord, expected_retry_count: int = 1
) -> RetryableBatch:
    """Assert the executor's write queue holds exactly one RetryableBatch matching the given
    record and retry count, and return it for any further (e.g. backoff-timing) assertions.
    """
    queued = executor.execution_queue.get_nowait()
    assert isinstance(queued, RetryableBatch)
    assert queued.retry_count == expected_retry_count
    assert expected_record in queued.records
    return queued


def raising_persist(exc: BaseException) -> Callable[[list[ExecutionRecord]], Coroutine[Any, Any, None]]:
    """Build an async persist_execution_batch stand-in that always raises ``exc``.

    Several persist_batch() error-classification tests below differ only in which exception
    type/message they simulate.
    """

    async def _persist(_recs: list[ExecutionRecord]) -> None:
        raise exc

    return _persist


def wire_raising_persist(executor: CommandExecutor, exc: BaseException) -> None:
    """Wire ``executor`` to raise ``exc`` from persist_execution_batch and bypass the submit queue.

    Consolidates the `persist_execution_batch = raising_persist(exc)` +
    `database_service.submit = direct_submit` pairing repeated across the persist_batch()
    error-classification and backoff-delay tests below.
    """
    executor.repository.persist_execution_batch = raising_persist(exc)  # pyright: ignore[reportAttributeAccessIssue]
    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]


async def test_bounded_queue_drops_on_full():
    """enqueue_record drops the record and increments the overflow counter once the queue is full."""
    executor = init_executor(queue_max=3)

    rec = make_invocation()

    # Fill queue to max through the real enqueue path
    for _ in range(3):
        executor.enqueue_record(rec)

    assert executor.execution_queue.qsize() == 3
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW) == 0

    # Queue is full — this record must be dropped rather than raising
    executor.enqueue_record(rec)

    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW) == 1
    assert executor.execution_queue.qsize() == 3


async def test_enqueue_record_warns_at_configured_capacity_threshold() -> None:
    """enqueue_record opens the capacity rate-limit window once occupancy *before* the enqueue
    reaches the configured lifecycle.command_executor_capacity_warn_threshold (#1041).
    """
    executor = init_executor(queue_max=4)
    executor.hassette.config.lifecycle.command_executor_capacity_warn_threshold = 0.5  # 2/4

    rec = make_invocation()
    executor.enqueue_record(rec)  # current_size=0 before put — below threshold
    assert executor.capacity_warn_pacer.last_ts is None

    executor.enqueue_record(rec)  # current_size=1 before put — still below threshold
    assert executor.capacity_warn_pacer.last_ts is None

    executor.enqueue_record(rec)  # current_size=2 before put — at threshold
    assert executor.capacity_warn_pacer.last_ts is not None
    assert executor.execution_queue.qsize() == 3


async def test_enqueue_record_capacity_warning_respects_configured_rate_limit() -> None:
    """A second enqueue past the threshold is suppressed until the configured rate-limit window
    elapses (#1041).
    """
    executor = init_executor(queue_max=2)
    executor.hassette.config.lifecycle.command_executor_capacity_warn_threshold = 0.5  # 1/2
    executor.hassette.config.lifecycle.command_executor_capacity_warn_rate_limit_seconds = 1000.0

    rec = make_invocation()
    executor.enqueue_record(rec)  # current_size=0 before put — below threshold
    assert executor.capacity_warn_pacer.last_ts is None

    executor.enqueue_record(rec)  # current_size=1 before put — at threshold, fires
    first_capacity_warn_ts = executor.capacity_warn_pacer.last_ts
    assert first_capacity_warn_ts is not None

    executor.enqueue_record(rec)  # current_size=2 before put — still at/above threshold
    assert executor.capacity_warn_pacer.last_ts == first_capacity_warn_ts, (
        "second warning should be suppressed by rate-limit, leaving the window timestamp untouched"
    )


async def test_retryable_batch_expanded_in_drain(monkeypatch: pytest.MonkeyPatch):
    """RetryableBatch enqueued in write_queue expands into the current batch on drain."""
    executor = init_executor()

    inv = make_invocation(listener_id=5)
    job = make_job_record(job_id=7)
    batch = RetryableBatch(records=[inv, job], retry_count=1)

    executor.execution_queue.put_nowait(batch)

    captured_records: list[ExecutionRecord] = []
    captured_retry_counts: list[int] = []

    async def fake_persist(_executor, records, *, retry_count=0):
        captured_records.extend(records)
        captured_retry_counts.append(retry_count)

    monkeypatch.setattr(execution_pipeline, "persist_batch", fake_persist)

    await execution_pipeline.drain_and_persist(executor)

    assert inv in captured_records
    assert job in captured_records
    # RetryableBatch should preserve its retry_count (was 1)
    assert 1 in captured_retry_counts


async def test_id_none_records_persist():
    """Records with listener_id=None (pre-registration orphans) are NOT dropped."""
    executor = init_executor()

    none_inv = make_invocation(listener_id=None, session_id=1)
    records = [none_inv]

    persist_calls: list[list[ExecutionRecord]] = []

    async def fake_persist_batch(recs):
        persist_calls.append(list(recs))

    executor.repository.persist_execution_batch = fake_persist_batch  # pyright: ignore[reportAttributeAccessIssue]

    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.persist_batch(executor, records)

    # Should have attempted to persist
    assert len(persist_calls) == 1
    assert none_inv in persist_calls[0]


async def test_operational_error_triggers_retry():
    """OperationalError from persist_execution_batch causes re-enqueue as RetryableBatch."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)
    records = [inv]

    wire_raising_persist(executor, sqlite3.OperationalError("disk I/O error"))

    await execution_pipeline.persist_batch(executor, records)

    # Should have re-enqueued as RetryableBatch
    assert not executor.execution_queue.empty()
    assert_requeued_as_retryable_batch(executor, inv)


async def test_write_queue_timeout_triggers_retry():
    """A submit() queue timeout delays the batch via RetryableBatch instead of dropping it.

    submit() only raises TimeoutError for a write that never started, so the retry cannot
    double-insert.
    """
    executor = init_executor()
    inv = make_invocation(listener_id=5, session_id=1)

    wire_raising_persist(executor, TimeoutError("DB write still queued"))

    await execution_pipeline.persist_batch(executor, [inv])

    assert_requeued_as_retryable_batch(executor, inv)
    assert execution_drop_totals(executor.hassette.pipeline_counters) == ExecutionDropTotals(0, 0, 0)


async def test_max_retries_drops_batch():
    """RetryableBatch at _MAX_RETRY_COUNT is dropped and the retries-exhausted counter is incremented."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)
    exhausted_batch = RetryableBatch(records=[inv], retry_count=_MAX_RETRY_COUNT)

    wire_raising_persist(executor, sqlite3.OperationalError("disk I/O error"))

    # Pass the exhausted retry count to indicate the batch has no retries left
    await execution_pipeline.persist_batch(executor, exhausted_batch.records, retry_count=_MAX_RETRY_COUNT)

    # Should NOT have re-enqueued (retry_count >= _MAX_RETRY_COUNT)
    assert executor.execution_queue.empty()
    # Should have incremented dropped_exhausted
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED) == 1


async def test_data_error_drops_immediately():
    """DataError from persist_execution_batch → drop immediately, no re-enqueue and no retry."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)

    wire_raising_persist(executor, sqlite3.DataError("column mismatch"))

    await execution_pipeline.persist_batch(executor, [inv])

    # No re-enqueue: a DataError is a failed write, counted apart from retries-exhausted and dropped where it is raised.
    assert executor.execution_queue.empty()
    counters = executor.hassette.pipeline_counters
    assert counters.get(PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR) == 1
    assert counters.get(PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED) == 0
    assert execution_drop_totals(counters) == ExecutionDropTotals(overflow=0, exhausted=1, shutdown=0)


async def test_integrity_error_row_by_row_fallback():
    """IntegrityError triggers FK fallback via persist_execution_batch_with_fk_fallback; dropped count tracked."""
    executor = init_executor()

    inv_good = make_invocation(listener_id=1, session_id=1)
    inv_bad = make_invocation(listener_id=999, session_id=1)  # FK violation
    records = [inv_good, inv_bad]

    # Simulate: batch call raises IntegrityError; FK fallback drops the bad record
    async def fake_persist_batch(recs):
        if len(recs) > 1:
            raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")

    fallback_batches: list[list[ExecutionRecord]] = []

    async def fake_fk_fallback(recs, _registration_ids):
        fallback_batches.append(list(recs))
        return [inv_bad]

    executor.repository.persist_execution_batch = fake_persist_batch  # pyright: ignore[reportAttributeAccessIssue]
    executor.repository.persist_execution_batch_with_fk_fallback = fake_fk_fallback  # pyright: ignore[reportAttributeAccessIssue]

    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.persist_batch(executor, records)

    assert fallback_batches == [records]


async def test_retryable_batch_future_not_before_is_requeued(monkeypatch: pytest.MonkeyPatch):
    """A RetryableBatch whose not_before is in the future must be re-enqueued, not persisted."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)
    batch = RetryableBatch(
        records=[inv],
        retry_count=1,
        not_before=time.monotonic() + 9999.0,
    )
    executor.execution_queue.put_nowait(batch)

    persist_called = False

    async def fake_persist(_executor, _records, **_kwargs):
        nonlocal persist_called
        persist_called = True

    monkeypatch.setattr(execution_pipeline, "persist_batch", fake_persist)
    # A deferred batch is waited out (until not_before, a queue arrival, or shutdown); set
    # shutdown so the call returns immediately instead of sleeping until the far-future not_before.
    executor.shutdown_event.set()

    await execution_pipeline.drain_and_persist(executor)

    # Must NOT have been persisted
    assert not persist_called
    # Must have been put back into the queue
    assert not executor.execution_queue.empty()
    requeued = executor.execution_queue.get_nowait()
    assert isinstance(requeued, RetryableBatch)
    assert requeued is batch


async def test_retryable_batch_past_not_before_is_persisted(monkeypatch: pytest.MonkeyPatch):
    """A RetryableBatch whose not_before is in the past (or zero) is persisted normally."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)
    batch = RetryableBatch(
        records=[inv],
        retry_count=1,
        not_before=time.monotonic() - 1.0,  # already elapsed
    )
    executor.execution_queue.put_nowait(batch)

    persist_args: list[tuple[list[ExecutionRecord], int]] = []

    async def fake_persist(_executor, records, *, retry_count=0):
        persist_args.append((list(records), retry_count))

    monkeypatch.setattr(execution_pipeline, "persist_batch", fake_persist)

    await execution_pipeline.drain_and_persist(executor)

    assert len(persist_args) == 1
    persisted_records, persisted_retry = persist_args[0]
    assert inv in persisted_records
    assert persisted_retry == 1
    assert executor.execution_queue.empty()


async def test_retryable_batch_not_before_set_to_backoff_delay():
    """When persist_batch re-enqueues a batch, not_before is set to monotonic + (retry_count + 1)."""
    executor = init_executor()

    inv = make_invocation(listener_id=5, session_id=1)

    wire_raising_persist(executor, sqlite3.OperationalError("disk I/O error"))

    before = time.monotonic()
    # retry_count=0 → backoff should be 1s (retry_count + 1 = 1)
    await execution_pipeline.persist_batch(executor, [inv], retry_count=0)
    after = time.monotonic()

    assert not executor.execution_queue.empty()
    queued = assert_requeued_as_retryable_batch(executor, inv)
    # not_before should be approximately before + 1s (retry_count + 1 = 0 + 1)
    assert queued.not_before >= before + 1.0
    assert queued.not_before <= after + 2.0


async def test_retryable_batch_backoff_increases_with_retry_count():
    """Backoff grows linearly: retry 0→1s, retry 1→2s, retry 2→3s."""
    for initial_retry in range(3):
        executor = init_executor()
        inv = make_invocation(listener_id=5, session_id=1)

        wire_raising_persist(executor, sqlite3.OperationalError("disk I/O error"))

        before = time.monotonic()
        await execution_pipeline.persist_batch(executor, [inv], retry_count=initial_retry)
        after = time.monotonic()

        queued = assert_requeued_as_retryable_batch(executor, inv, expected_retry_count=initial_retry + 1)
        expected_delay = float(initial_retry + 1)
        assert queued.not_before >= before + expected_delay
        assert queued.not_before <= after + expected_delay + 0.1


async def test_deferred_batch_dropped_when_queue_full_on_requeue():
    """A deferred RetryableBatch that can't be put back (queue full) is dropped, not raised.

    Two deferred batches are drained out of a maxsize=1 queue in the same drain_and_persist
    call (one via first_item, one already queued); the first re-queue succeeds and fills the
    queue, so the second hits QueueFull.
    """
    executor = init_executor(queue_max=1)

    far_future = time.monotonic() + 9999.0
    inv1 = make_invocation(listener_id=1, session_id=1)
    inv2 = make_invocation(listener_id=2, session_id=1)
    batch1 = RetryableBatch(records=[inv1], retry_count=1, not_before=far_future)
    batch2 = RetryableBatch(records=[inv2], retry_count=1, not_before=far_future)

    executor.execution_queue.put_nowait(batch2)  # occupies the only queue slot
    executor.shutdown_event.set()  # end the backoff wait at once so the re-enqueue runs now

    await execution_pipeline.drain_and_persist(executor, first_item=batch1)

    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW) == len(
        batch2.records
    )
    remaining = executor.execution_queue.get_nowait()
    assert remaining is batch1
    assert executor.execution_queue.empty()


async def test_operational_error_retry_dropped_when_queue_full():
    """OperationalError retry re-enqueue is dropped (not raised) when the queue is already full."""
    executor = init_executor(queue_max=1)
    executor.execution_queue.put_nowait(make_invocation(listener_id=1, session_id=1))  # fills the queue

    inv = make_invocation(listener_id=5, session_id=1)
    wire_raising_persist(executor, sqlite3.OperationalError("disk I/O error"))

    await execution_pipeline.persist_batch(executor, [inv], retry_count=0)

    # Queue was already full, so the retry re-enqueue itself hits QueueFull and is dropped
    # as overflow rather than silently lost.
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW) == 1
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED) == 0


async def test_persist_batch_drops_records_with_no_session_when_session_not_ready():
    """Records with session_id=None are filtered out (with a warning) when no session exists
    yet, while sibling records in the same batch that already carry a session_id still persist.
    """
    executor = init_executor()
    cast("MagicMock", executor.hassette).try_session_id.return_value = None

    inv_no_session = make_invocation(listener_id=1, session_id=None)
    inv_with_session = make_invocation(listener_id=2, session_id=1)

    persist_calls: list[list[ExecutionRecord]] = []

    async def fake_persist_batch(recs):
        persist_calls.append(list(recs))

    executor.repository.persist_execution_batch = fake_persist_batch  # pyright: ignore[reportAttributeAccessIssue]
    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.persist_batch(executor, [inv_no_session, inv_with_session])

    # The no-session record was filtered out (with a warning); its sibling still persisted —
    # this is selective per-record filtering, not an unconditional early return.
    assert persist_calls == [[inv_with_session]]
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_NO_SESSION) == 1


async def test_handle_fk_violation_all_persisted_emits_completion_events():
    """When the FK fallback drops nothing, completion events still fire for the batch."""
    executor = init_executor()
    inv = make_invocation(listener_id=1, session_id=1)
    executor.hassette.send_event = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

    async def fake_fk_fallback(_recs, _registration_ids):
        return []

    executor.repository.persist_execution_batch_with_fk_fallback = fake_fk_fallback  # pyright: ignore[reportAttributeAccessIssue]
    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.handle_fk_violation(executor, [inv])

    executor.hassette.send_event.assert_awaited_once()
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED) == 0


async def test_handle_fk_violation_partial_drop_emits_completion_events_for_persisted_records():
    """When the FK fallback drops one record, completion events still fire for the ones it persisted."""
    executor = init_executor()
    inv_kept = make_invocation(listener_id=1, session_id=1)
    inv_dropped = make_invocation(listener_id=999, session_id=1)
    executor.hassette.send_event = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

    async def fake_fk_fallback(_recs, _registration_ids):
        return [inv_dropped]

    executor.repository.persist_execution_batch_with_fk_fallback = fake_fk_fallback  # pyright: ignore[reportAttributeAccessIssue]
    executor.hassette.database_service.submit = direct_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.handle_fk_violation(executor, [inv_kept, inv_dropped])

    executor.hassette.send_event.assert_awaited_once()
    event = executor.hassette.send_event.await_args_list[0].args[0]
    assert event.payload.data.listener_id == 1


async def test_handle_fk_violation_submit_failure_drops_all_records():
    """If the FK-fallback submit itself raises, every record in the batch is dropped."""
    executor = init_executor()
    inv = make_invocation(listener_id=1, session_id=1)

    async def failing_submit(_coro):
        raise RuntimeError("db unavailable")

    executor.hassette.database_service.submit = failing_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.handle_fk_violation(executor, [inv])

    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR) == 1


async def test_handle_fk_violation_queue_timeout_retries_instead_of_dropping():
    """A queue-wait timeout on the FK-fallback write never ran it, so the batch is retried."""
    executor = init_executor()
    inv = make_invocation(listener_id=1, session_id=1)

    async def timed_out_submit(coro):
        coro.close()
        raise TimeoutError("DB write still queued")

    executor.hassette.database_service.submit = timed_out_submit  # pyright: ignore[reportAttributeAccessIssue]

    await execution_pipeline.handle_fk_violation(executor, [inv], retry_count=1)

    queued = executor.execution_queue.get_nowait()
    assert isinstance(queued, RetryableBatch)
    assert queued.retry_count == 2
    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED) == 0


@pytest.mark.parametrize("error", [sqlite3.DataError("bad"), ValueError("bad")], ids=["data-error", "unknown-error"])
async def test_persist_batch_counts_non_retryable_drops(error: Exception) -> None:
    executor = init_executor()
    wire_raising_persist(executor, error)

    await execution_pipeline.persist_batch(executor, [make_invocation(), make_invocation()])

    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR) == 2


async def test_drain_and_persist_counts_what_a_raise_loses(monkeypatch: pytest.MonkeyPatch) -> None:
    """A persist_batch() that raises loses its own records and every retry batch drained with it."""
    executor = init_executor()
    executor.execution_queue.put_nowait(RetryableBatch(records=[make_invocation(), make_invocation()], retry_count=1))
    monkeypatch.setattr(execution_pipeline, "persist_batch", AsyncMock(side_effect=RuntimeError("boom")))

    with pytest.raises(RuntimeError):
        await execution_pipeline.drain_and_persist(executor, first_item=make_invocation())

    assert executor.hassette.pipeline_counters.get(PipelineCounter.EXECUTION_WRITE_DRAIN_FAILED) == 3
