"""Integration tests for CommandExecutor with real SQLite database."""

import asyncio
import time
from collections.abc import Coroutine
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import pytest
from hassette_wire import ExecutionStatus

from hassette.commands import ExecuteJob
from hassette.core import execution_pipeline
from hassette.core.command_executor import CommandExecutor
from hassette.core.database_service import DatabaseService
from hassette.core.execution_pipeline import RetryableBatch
from hassette.core.execution_record import ExecutionRecord
from hassette.core.execution_record_builder import build_execution_record
from hassette.exceptions import DependencyError, HassetteError
from hassette.utils.execution import ExecutionResult
from tests.support.factories import (
    make_execution_record,
    make_job_registration,
    make_listener_registration,
    make_mock_listener,
)
from tests.support.sql import count_rows

from .conftest import (
    execute_job_and_pop_record,
    invoke_cmd,
    make_mock_job,
    pop_execution_record,
    pop_user_timeout_error_record,
)


def queue_record(
    executor: CommandExecutor,
    listener_id: int,
    session_id: int,
    *,
    status: ExecutionStatus = ExecutionStatus.SUCCESS,
    duration_ms: float = 10.0,
) -> None:
    """Put one handler execution record straight onto the executor's write queue.

    ``execution_id`` stays None so a caller can queue several records without tripping the
    UNIQUE constraint on that column.
    """
    executor._write_queue.put_nowait(
        make_execution_record(
            listener_id=listener_id,
            session_id=session_id,
            execution_start_ts=time.time(),
            duration_ms=duration_ms,
            status=status,
            execution_id=None,
        )
    )


async def test_cancelled_error_reraises(executor: CommandExecutor) -> None:
    """CancelledError must be re-raised after queueing a 'cancelled' record."""
    listener = make_mock_listener(invoke_side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await executor.execute(invoke_cmd(listener))

    # Record should have been queued
    record = pop_execution_record(executor)
    assert record.status is ExecutionStatus.CANCELLED
    assert record.listener_id == 1


async def test_restart_cancellation_persists_cancelled_row(
    executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]
) -> None:
    """A cancelled invocation lands as a status='cancelled' execution row.

    ``restart`` mode cancels the in-flight child task, surfacing as ``CancelledError`` inside the
    handler invocation. ``test_cancelled_error_reraises`` proves that path queues a
    ``status='cancelled'`` record; this test proves such a record persists to the ``executions``
    table — no new mechanism, the existing cancellation row path.
    """
    db_service, session_id = initialized_db

    listener_id = await executor.register_listener(make_listener_registration())

    queue_record(executor, listener_id, session_id, status=ExecutionStatus.CANCELLED)
    await execution_pipeline.drain_and_persist(executor)

    # dup-ignore-start: shares the "fetch one row, assert count then fields" shape with
    # tests/unit/core/test_telemetry_repository_schema.py's persist_execution_batch() assertions —
    # different test tier (integration vs. unit) exercising unrelated code paths
    # (execution_pipeline.drain_and_persist here vs. TelemetryRepository.persist_execution_batch
    # there); not extractable across that boundary.
    cursor = await db_service.db.execute(
        "SELECT status FROM executions WHERE listener_id = ?",
        (listener_id,),
    )
    rows = list(await cursor.fetchall())
    assert len(rows) == 1
    assert rows[0][0] == "cancelled"
    # dup-ignore-end


@pytest.mark.parametrize(
    ("exc", "expect_traceback"),
    [
        pytest.param(DependencyError("missing dep"), False, id="dependency_error"),
        pytest.param(HassetteError("framework error"), False, id="hassette_error"),
        pytest.param(ValueError("oops"), True, id="unexpected_error"),
    ],
)
async def test_handler_error_swallowed(executor: CommandExecutor, exc: Exception, expect_traceback: bool) -> None:
    """Handler errors are swallowed (not re-raised) and recorded with status='error'.

    Framework errors are logged via logger.error, so they carry no traceback; an unexpected
    exception goes through logger.exception and stores one.
    """
    listener = make_mock_listener(invoke_side_effect=exc)

    # Should not raise
    await executor.execute(invoke_cmd(listener))

    record = pop_execution_record(executor)
    assert record.status is ExecutionStatus.ERROR
    assert record.error_type == type(exc).__name__
    assert record.error_message == str(exc)
    if expect_traceback:
        assert record.error_traceback is not None
        assert type(exc).__name__ in record.error_traceback
    else:
        assert record.error_traceback is None


async def test_success_record_queued(executor: CommandExecutor) -> None:
    """Successful invocation must queue a 'success' record."""
    await executor.execute(invoke_cmd(make_mock_listener()))

    record = pop_execution_record(executor)
    assert record.status is ExecutionStatus.SUCCESS
    assert record.listener_id == 1
    assert record.error_type is None
    assert record.error_message is None
    assert record.error_traceback is None
    assert record.duration_ms >= 0


async def test_execute_timeout_fires(executor: CommandExecutor) -> None:
    """Handler exceeding timeout produces 'timed_out' record."""

    async def slow_handler(_event):
        await asyncio.sleep(10)

    listener = make_mock_listener()
    listener.invoke = slow_handler
    listener.invoker.invoke = slow_handler

    await executor.execute(invoke_cmd(listener, effective_timeout=0.05))

    assert pop_execution_record(executor).status is ExecutionStatus.TIMED_OUT


async def test_execute_timeout_none_is_noop(executor: CommandExecutor) -> None:
    """effective_timeout=None does not enforce timeout."""
    await executor.execute(invoke_cmd(make_mock_listener()))

    assert pop_execution_record(executor).status is ExecutionStatus.SUCCESS


@pytest.mark.parametrize("effective_timeout", [None, 10.0], ids=["no_timeout", "unexpired_timeout"])
async def test_handler_raised_timeout_error_recorded_as_error(
    executor: CommandExecutor, effective_timeout: float | None
) -> None:
    """A TimeoutError raised by the handler itself is a user-code error, not a framework timeout."""
    listener = make_mock_listener(invoke_side_effect=TimeoutError("upstream"))

    await executor.execute(invoke_cmd(listener, effective_timeout=effective_timeout))

    record = pop_user_timeout_error_record(executor)
    assert record.error_message == "upstream"
    assert record.error_traceback is not None
    assert "TimeoutError" in record.error_traceback


@pytest.mark.parametrize("effective_timeout", [None, 10.0], ids=["no_timeout", "unexpired_timeout"])
async def test_job_raised_timeout_error_recorded_as_error(
    executor: CommandExecutor, effective_timeout: float | None
) -> None:
    """A TimeoutError raised by the job callable itself is recorded as an error with a traceback."""
    callable_mock = AsyncMock(side_effect=TimeoutError("upstream"))

    cmd = ExecuteJob(
        job=make_mock_job(),
        callable=callable_mock,
        job_db_id=42,
        source_tier="app",
        effective_timeout=effective_timeout,
    )
    await executor.execute(cmd)

    pop_user_timeout_error_record(executor)


async def test_timeout_warning_rate_limited(executor: CommandExecutor) -> None:
    """Multiple rapid timeouts produce at most one WARNING per 60s window."""

    async def slow_handler(_event):
        await asyncio.sleep(10)

    listener = make_mock_listener()
    listener.invoke = slow_handler
    listener.invoker.invoke = slow_handler

    warnings_logged: list[str] = []
    original_warning = executor.logger.warning

    def capture_warning(msg, *args):
        warnings_logged.append(msg % args if args else msg)

    executor.logger.warning = capture_warning  # pyright: ignore[reportAttributeAccessIssue]

    # Fire 3 timeouts with the same listener_id
    for _ in range(3):
        await executor.execute(invoke_cmd(listener, effective_timeout=0.01))

    executor.logger.warning = original_warning  # pyright: ignore[reportAttributeAccessIssue]

    # Only one timeout warning should have been logged (rate-limited by listener_id)
    timeout_warnings = [w for w in warnings_logged if "timed out" in w.lower() or "timeout" in w.lower()]
    assert len(timeout_warnings) == 1, f"Expected 1 timeout warning, got {len(timeout_warnings)}: {timeout_warnings}"


async def test_timeout_warning_lazy_eviction(executor: CommandExecutor) -> None:
    """Stale entries are evicted during rate-limit check."""

    async def slow_handler(_event):
        await asyncio.sleep(10)

    listener = make_mock_listener(listener_id=2)
    listener.invoke = slow_handler
    listener.invoker.invoke = slow_handler

    # Manually seed a stale entry (>60s ago)
    executor._timeout_warn_timestamps = {1: time.monotonic() - 120.0}  # pyright: ignore[reportAttributeAccessIssue]

    # Fire a timeout for a different listener_id
    await executor.execute(invoke_cmd(listener, listener_id=2, effective_timeout=0.01))

    # Stale entry for listener_id=1 should have been evicted
    assert 1 not in executor._timeout_warn_timestamps


async def test_serve_drains_queue_to_db(executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]) -> None:
    """Records placed in the write queue appear in executions after drain."""
    db_service, session_id = initialized_db

    # First register a listener to get a valid listener_id FK
    reg = make_listener_registration()
    listener_id = await executor.register_listener(reg)

    # Queue a success record directly
    queue_record(executor, listener_id, session_id)

    # Drain without going through serve() loop — call drain_and_persist directly
    await execution_pipeline.drain_and_persist(executor)

    # Verify it landed in DB
    # dup-ignore-start: shares the "fetch one row, assert count then fields" shape with
    # tests/unit/core/test_telemetry_repository_schema.py's persist_execution_batch() assertions —
    # different test tier (integration vs. unit) exercising unrelated code paths
    # (execution_pipeline.drain_and_persist here vs. TelemetryRepository.persist_execution_batch
    # there); not extractable across that boundary.
    cursor = await db_service.db.execute(
        "SELECT status, listener_id, session_id FROM executions WHERE listener_id = ?",
        (listener_id,),
    )
    rows = list(await cursor.fetchall())
    assert len(rows) == 1
    assert rows[0][0] == "success"
    assert rows[0][1] == listener_id
    assert rows[0][2] == session_id
    # dup-ignore-end


async def test_flush_queue_on_shutdown(executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]) -> None:
    """flush_queue() persists remaining records before returning."""
    db_service, session_id = initialized_db

    reg = make_listener_registration()
    listener_id = await executor.register_listener(reg)

    # Put two records in the queue
    for _ in range(2):
        queue_record(executor, listener_id, session_id, duration_ms=5.0)

    await execution_pipeline.flush_queue(executor)

    # Both records should be in DB, queue should be empty
    assert executor._write_queue.empty()

    assert await count_rows(db_service.db, "executions", listener_id=listener_id) == 2


async def test_shutdown_through_the_lifecycle_flushes_queued_records(
    db_hassette: AsyncMock, initialized_db: tuple[DatabaseService, int]
) -> None:
    """A started executor stopped by ``shutdown()`` persists every queued record before its serve task is cancelled."""
    db_service, session_id = initialized_db
    db_hassette.children = [db_service]
    exc = CommandExecutor(db_hassette, parent=db_hassette)
    await exc.initialize()
    listener_id = await exc.register_listener(make_listener_registration())
    for _ in range(3):
        queue_record(exc, listener_id, session_id, duration_ms=5.0)

    await exc.shutdown()

    assert exc._write_queue.empty()
    assert await count_rows(db_service.db, "executions", listener_id=listener_id) == 3
    assert exc.get_drop_counters()[2] == 0


async def test_records_left_after_the_flush_are_counted_as_shutdown_drops(
    executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]
) -> None:
    """When the flush's bound runs out, on_shutdown() counts what is still queued instead of losing it silently."""
    _db_service, session_id = initialized_db
    queue_record(executor, 1, session_id)
    retry = [make_execution_record(listener_id=1, session_id=session_id, execution_id=None) for _ in range(2)]
    executor._write_queue.put_nowait(RetryableBatch(records=retry))

    await executor.on_shutdown()

    assert executor._write_queue.empty()
    assert executor.get_drop_counters()[2] == 3


async def test_batch_in_flight_when_the_flush_is_cancelled_is_counted_as_shutdown_drops(
    executor: CommandExecutor, initialized_db: tuple[DatabaseService, int]
) -> None:
    """A batch the flush already dequeued, cancelled mid-write, counts as a shutdown drop and the cancel propagates."""
    _db_service, session_id = initialized_db
    entered = asyncio.Event()

    async def blocked_submit(coro: Coroutine[Any, Any, None]) -> None:
        coro.close()  # never awaited by this stub; close it so it isn't finalized unawaited
        entered.set()
        await asyncio.Event().wait()

    executor.hassette.database_service.submit = blocked_submit  # pyright: ignore[reportAttributeAccessIssue]
    for _ in range(2):
        queue_record(executor, 1, session_id)

    flush = asyncio.create_task(execution_pipeline.flush_queue(executor))
    await asyncio.wait_for(entered.wait(), timeout=5)
    assert executor._write_queue.empty()
    flush.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flush

    assert executor.get_drop_counters()[2] == 2


async def test_execute_job_success_record_queued(executor: CommandExecutor) -> None:
    """Successful job execution queues a unified ExecutionRecord with kind='job'."""
    job = make_mock_job()
    callable_mock = AsyncMock(return_value=None)

    record = await execute_job_and_pop_record(executor, job, callable_mock, job_db_id=42)
    assert record.status is ExecutionStatus.SUCCESS
    assert record.job_id == 42
    assert record.duration_ms >= 0


async def test_execute_job_error_swallowed(executor: CommandExecutor) -> None:
    """Job error is swallowed and queues a unified ExecutionRecord with kind='job'."""
    job = make_mock_job()
    callable_mock = AsyncMock(side_effect=RuntimeError("job failed"))

    record = await execute_job_and_pop_record(executor, job, callable_mock, job_db_id=42)
    assert record.status is ExecutionStatus.ERROR
    assert record.error_type == "RuntimeError"
    assert record.error_message == "job failed"
    assert record.error_traceback is not None


def test_build_record_uses_session_id_directly(db_hassette: AsyncMock) -> None:
    """build_record() reads session_id via try_session_id() and embeds it in the record."""
    exc = CommandExecutor(db_hassette, parent=db_hassette)
    db_hassette.session_id = 99
    db_hassette.try_session_id.return_value = 99

    cmd = invoke_cmd(make_mock_listener(), listener_id=5)
    result = ExecutionResult()
    result.status = ExecutionStatus.SUCCESS
    result.duration_ms = 1.0

    record = build_execution_record(cmd, result, time.time(), "test-exec-id", session_id=exc.hassette.try_session_id())
    assert isinstance(record, ExecutionRecord)
    assert record.session_id == 99
    assert record.listener_id == 5


async def test_persist_batch_drops_presession_records(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """persist_batch() silently drops records with session_id=None when session unavailable.

    Records queued before _create_session() runs have session_id=None. When the session
    is unavailable at drain time, those records are dropped with a warning.
    """
    db_service, session_id = initialized_db
    reg = make_listener_registration()
    listener_id = await executor.register_listener(reg)

    now = time.time()
    valid = make_execution_record(
        listener_id=listener_id, session_id=session_id, execution_start_ts=now, execution_id=None
    )
    pre_session = make_execution_record(
        listener_id=listener_id, session_id=None, execution_start_ts=now, execution_id=None
    )

    # Patch try_session_id to return None so the "session not ready" path is triggered
    executor.hassette.try_session_id = MagicMock(return_value=None)

    await execution_pipeline.persist_batch(executor, [valid, pre_session])

    # Restore session_id to the real value for the next assertion query
    type(executor.hassette).session_id = PropertyMock(return_value=session_id)  # pyright: ignore[reportAttributeAccessIssue]
    executor.hassette.try_session_id = MagicMock(return_value=session_id)

    # dup-ignore-start: shares the "fetch one row, assert count then fields" shape with
    # tests/unit/core/test_telemetry_repository_schema.py's persist_execution_batch() assertions —
    # different test tier (integration vs. unit) exercising unrelated code paths
    # (execution_pipeline.drain_and_persist here vs. TelemetryRepository.persist_execution_batch
    # there); not extractable across that boundary.
    cursor = await db_service.db.execute(
        "SELECT session_id FROM executions WHERE listener_id = ?",
        (listener_id,),
    )
    rows = list(await cursor.fetchall())
    # valid record has session_id set — it is persisted; pre_session has None — dropped
    assert len(rows) == 1
    assert rows[0][0] == session_id
    # dup-ignore-end


async def test_register_listener_blocks_until_database_ready(
    db_hassette: AsyncMock,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """register_listener() waits for DatabaseService before accessing .db.

    Regression: BusService fires register_listener() as a background task immediately
    on add_listener(), before CommandExecutor.on_initialize() completes. Previously
    this crashed with RuntimeError("Database connection is not initialized").
    """
    db_service, _ = initialized_db

    db_ready = asyncio.Event()

    async def gated_wait(resources: list) -> bool:
        if db_service in resources:
            await db_ready.wait()
        return True

    db_hassette.wait_for_ready = gated_wait
    exc = CommandExecutor(db_hassette, parent=db_hassette)

    task = asyncio.create_task(exc.register_listener(make_listener_registration()))
    await asyncio.sleep(0)
    assert not task.done(), "register_listener should block while DatabaseService is not ready"

    db_ready.set()
    listener_id = await asyncio.wait_for(task, timeout=1.0)
    assert listener_id > 0


async def test_register_job_blocks_until_database_ready(
    db_hassette: AsyncMock,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """register_job() waits for DatabaseService before accessing .db.

    Regression: same race as register_listener — SchedulerService fires register_job()
    as a background task before the DB is ready.
    """
    db_service, _ = initialized_db

    db_ready = asyncio.Event()

    async def gated_wait(resources: list) -> bool:
        if db_service in resources:
            await db_ready.wait()
        return True

    db_hassette.wait_for_ready = gated_wait
    exc = CommandExecutor(db_hassette, parent=db_hassette)

    task = asyncio.create_task(exc.register_job(make_job_registration()))
    await asyncio.sleep(0)
    assert not task.done(), "register_job should block while DatabaseService is not ready"

    db_ready.set()
    job_id = await asyncio.wait_for(task, timeout=1.0)
    assert job_id > 0


async def test_concurrent_registrations_do_not_raise(
    db_hassette: AsyncMock,
) -> None:
    """N concurrent register_listener() calls complete without OperationalError.

    Regression: before routing writes through database_service.submit(), concurrent
    callers each called db.execute() + db.commit() directly on the same aiosqlite
    connection, causing 'cannot start a transaction within a transaction' OperationalError.

    After the fix, all writes are serialized through the DatabaseService worker, so
    concurrent callers wait their turn and every call returns a valid positive ID.
    """
    db_service = DatabaseService(db_hassette, parent=db_hassette)
    await db_service.on_initialize()
    db_hassette.database_service = db_service

    try:
        exc = CommandExecutor(db_hassette, parent=db_hassette)
        await exc.on_initialize()

        batch_size = 10
        regs = [make_listener_registration(topic=f"test.topic.{i}") for i in range(batch_size)]

        ids = await asyncio.gather(*[exc.register_listener(reg) for reg in regs])

        assert len(ids) == batch_size
        assert all(isinstance(id_, int) and id_ > 0 for id_ in ids), f"All IDs must be positive ints, got: {ids}"
    finally:
        await db_service.on_shutdown()


async def test_fk_preserved_across_restart(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """Upsert same natural key across simulated restarts preserves FK from invocations.

    Regression: before upsert, clear_registrations() deleted the row and re-INSERT
    created a new ID, orphaning historical handler_invocations rows.
    """
    db_service, session_id = initialized_db

    # Register listener (first "session")
    reg = make_listener_registration()
    listener_id = await executor.register_listener(reg)
    assert listener_id > 0

    # Create an execution history row
    await db_service.db.execute(
        "INSERT INTO executions (kind, listener_id, session_id, execution_start_ts, duration_ms, status)"
        " VALUES ('handler', ?, ?, ?, ?, ?)",
        (listener_id, session_id, time.time(), 1.0, "success"),
    )
    await db_service.db.commit()

    # Simulate restart: re-register with same natural key (upsert)
    new_id = await executor.register_listener(reg)

    # Must return the SAME ID — FK reference in executions is preserved
    assert new_id == listener_id, (
        f"Re-registration must return the same listener_id={listener_id}, got {new_id}. "
        "FK references from executions would be orphaned if the ID changes."
    )

    # Verify the execution still references the same listener
    # dup-ignore-start: shares the "fetch one row, assert count then fields" shape with
    # tests/unit/core/test_telemetry_repository_schema.py's persist_execution_batch() assertions —
    # different test tier (integration vs. unit) exercising unrelated code paths
    # (execution_pipeline.drain_and_persist here vs. TelemetryRepository.persist_execution_batch
    # there); not extractable across that boundary.
    cursor = await db_service.db.execute(
        "SELECT listener_id FROM executions WHERE listener_id = ?",
        (listener_id,),
    )
    rows = list(await cursor.fetchall())
    assert len(rows) == 1
    assert rows[0][0] == listener_id
    # dup-ignore-end


async def test_reconciliation_ordering(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """reconcile_registrations() correctly retires stale rows after re-registration.

    This replaces the deleted clear_registrations test and verifies the post-ready
    reconciliation contract: stale rows (not in live_ids) are retired, while
    live rows are preserved.
    """
    db_service, session_id = initialized_db

    # Register two listeners
    reg_a = make_listener_registration(topic="topic.a")
    reg_b = make_listener_registration(
        handler_method="test_app.on_event_b",
        topic="topic.b",
        name="test_app.on_event_b",
    )
    id_a = await executor.register_listener(reg_a)
    id_b = await executor.register_listener(reg_b)

    # Create history for id_b (so it gets retired, not deleted)
    await db_service.db.execute(
        "INSERT INTO executions (kind, listener_id, session_id, execution_start_ts, duration_ms, status)"
        " VALUES ('handler', ?, ?, ?, ?, ?)",
        (id_b, session_id, time.time(), 1.0, "success"),
    )
    await db_service.db.commit()

    # Reconcile: only id_a is live; id_b is stale but has history
    await executor.reconcile_registrations("test_app", [id_a], [])

    # id_a should be untouched
    cursor = await db_service.db.execute("SELECT retired_at FROM listeners WHERE id = ?", (id_a,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is None, "Live listener should not be retired"

    # id_b should be retired (has history)
    cursor = await db_service.db.execute("SELECT retired_at FROM listeners WHERE id = ?", (id_b,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is not None, "Stale listener with history should be retired"


async def test_reconcile_registrations_forwards_instance_name(
    executor: CommandExecutor,
    initialized_db: tuple[DatabaseService, int],
) -> None:
    """reconcile_registrations() forwards instance_name through to the repository call.

    Registers a sibling instance's listener and confirms it survives reconciliation scoped
    to a different instance_name — this only passes if CommandExecutor actually forwards
    the kwarg to TelemetryRepository.reconcile_registrations() via DatabaseService.submit(),
    rather than dropping it.
    """
    db_service, _session_id = initialized_db

    id_target = await executor.register_listener(make_listener_registration(instance_name="instance_0"))
    id_sibling = await executor.register_listener(
        make_listener_registration(instance_name="instance_1", handler_method="test_app.on_event_sibling")
    )

    # Reconcile only instance_0 with no live IDs: id_target should be retired (stale),
    # id_sibling (a different instance) must be untouched.
    await executor.reconcile_registrations("test_app", [], [], instance_name="instance_0")

    cursor = await db_service.db.execute("SELECT retired_at FROM listeners WHERE id = ?", (id_target,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is not None, "Stale listener for the reconciled instance_name should be retired"

    cursor = await db_service.db.execute("SELECT retired_at FROM listeners WHERE id = ?", (id_sibling,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] is None, "Listener for the sibling instance_name should be untouched"
