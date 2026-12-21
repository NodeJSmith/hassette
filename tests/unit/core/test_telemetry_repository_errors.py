"""Unit tests for TelemetryRepository — error handling, FK fallback, rollback, and structural checks."""

import inspect
import sqlite3
import time
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import patch

import aiosqlite
import pytest
from hassette_wire import ExecutionStatus

import hassette.core.telemetry.repository as telemetry_repository_module
from hassette.core.execution_record import ExecutionRecord
from hassette.core.pipeline_counters import PipelineCounter
from hassette.core.telemetry.repository import TelemetryRepository
from hassette.schemas.log_models import BlockingEvent
from tests.support.factories import (
    DEFAULT_TEST_APP_KEY,
    make_execution_record,
    make_job_registration,
    make_listener_registration,
)
from tests.support.registration_rows import register_job_row, register_listener_row, registration_ids_for

# Row id far beyond anything the test fixtures insert, so it reliably violates the FK constraint.
NONEXISTENT_FK_ID = 99999


async def forward_execute(
    original_execute: Callable[..., Awaitable[Any]], sql: str, params: tuple[Any, ...] | None
) -> Any:
    """Forward to the real ``execute()``, preserving positional-vs-omitted ``params`` semantics."""
    if params is not None:
        return await original_execute(sql, params)
    return await original_execute(sql)


async def test_reconcile_rollback_on_exception(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """reconcile_registrations() rolls back the transaction on unexpected errors."""
    original_execute = telemetry_db.execute
    call_count = 0

    async def failing_execute(sql, params=None):
        nonlocal call_count
        call_count += 1
        if call_count > 1:
            raise RuntimeError("simulated DB error")
        return await forward_execute(original_execute, sql, params)

    with (
        patch.object(telemetry_db, "execute", side_effect=failing_execute),
        pytest.raises(RuntimeError, match="simulated DB error"),
    ):
        await telemetry_repo.reconcile_registrations(DEFAULT_TEST_APP_KEY, [], [])


async def test_failed_rollback_is_logged_and_original_error_reraised(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """A rollback that fails with a storage error is logged, and the write's own error still propagates."""

    async def failing_executemany(_sql, _params):
        raise RuntimeError("simulated executemany failure")

    async def failing_rollback():
        raise sqlite3.OperationalError("simulated rollback failure")

    with (
        patch.object(telemetry_db, "executemany", side_effect=failing_executemany),
        patch.object(telemetry_db, "rollback", side_effect=failing_rollback),
        pytest.raises(RuntimeError, match="simulated executemany failure"),
    ):
        await telemetry_repo.persist_execution_batch([make_execution_record()])

    await telemetry_db.rollback()
    telemetry_repo._db_service.logger.exception.assert_called_once()  # pyright: ignore[reportAttributeAccessIssue]


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_success_path(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch_with_fk_fallback() inserts records when no FK violations occur."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())
    job_id = await register_job_row(telemetry_repo, make_job_registration())

    now = time.time()
    handler_rec = make_execution_record(
        listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=now
    )
    job_rec = ExecutionRecord(
        kind="job",
        job_id=job_id,
        session_id=telemetry_session_id,
        execution_start_ts=now,
        duration_ms=10.0,
        status=ExecutionStatus.SUCCESS,
    )

    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(
        [handler_rec, job_rec], await registration_ids_for(telemetry_repo)
    )

    assert dropped == []

    cursor = await telemetry_db.execute(
        "SELECT listener_id, kind FROM executions WHERE listener_id = ?", (listener_id,)
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == listener_id
    assert row[1] == "handler"

    cursor = await telemetry_db.execute("SELECT job_id, kind FROM executions WHERE job_id = ?", (job_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == job_id
    assert row[1] == "job"


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_drops_on_listener_fk_violation(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch_with_fk_fallback() drops handler record with bad listener_id.

    An execution must point at exactly one listener or job row, so one whose row is missing is dropped.
    """
    # dup-ignore-end
    now = time.time()
    record = make_execution_record(
        listener_id=NONEXISTENT_FK_ID, session_id=telemetry_session_id, execution_start_ts=now, duration_ms=5.0
    )

    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(
        [record], await registration_ids_for(telemetry_repo)
    )

    assert dropped == [record]

    cursor = await telemetry_db.execute("SELECT COUNT(*) FROM executions")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0, "Row should be dropped — its listener/job row is missing"


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_mixed_batch_returns_only_dropped(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """In a batch with one valid and one FK-violating record, the valid row commits and only the bad one is returned."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())
    now = time.time()
    kept = make_execution_record(listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=now)
    bad = make_execution_record(listener_id=NONEXISTENT_FK_ID, session_id=telemetry_session_id, execution_start_ts=now)

    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(
        [kept, bad], await registration_ids_for(telemetry_repo)
    )

    assert dropped == [bad]

    cursor = await telemetry_db.execute("SELECT listener_id FROM executions")
    rows = await cursor.fetchall()
    assert [r[0] for r in rows] == [listener_id]


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_drops_on_job_fk_violation(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch_with_fk_fallback() drops job record with bad job_id.

    An execution must point at exactly one listener or job row, so one whose row is missing is dropped.
    """
    # dup-ignore-end
    now = time.time()
    record = ExecutionRecord(
        kind="job",
        job_id=NONEXISTENT_FK_ID,
        session_id=telemetry_session_id,
        execution_start_ts=now,
        duration_ms=10.0,
        status=ExecutionStatus.SUCCESS,
    )

    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(
        [record], await registration_ids_for(telemetry_repo)
    )

    assert dropped == [record]

    cursor = await telemetry_db.execute("SELECT COUNT(*) FROM executions")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0, "Row should be dropped — its listener/job row is missing"


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_counts_repeat_drops_for_one_missing_row(
    telemetry_repo: TelemetryRepository,
    telemetry_session_id: int,
) -> None:
    """Several records for one missing listener row are all dropped; only the first drop is logged, the rest counted."""
    # dup-ignore-end
    now = time.time()
    records = [
        make_execution_record(
            listener_id=NONEXISTENT_FK_ID, session_id=telemetry_session_id, execution_start_ts=now, duration_ms=5.0
        )
        for _ in range(3)
    ]
    registration_ids = await registration_ids_for(telemetry_repo)

    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(records, registration_ids)

    assert dropped == records
    assert registration_ids.reported_missing == {("listener_id", NONEXISTENT_FK_ID)}
    assert registration_ids.counters.get(PipelineCounter.EXECUTION_WRITE_MISSING_REGISTRATION) == 2


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_does_not_retry_a_non_fk_integrity_error(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """A non-FK IntegrityError drops the record without reporting a missing registration row."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())
    record = make_execution_record(
        listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=time.time(), duration_ms=5.0
    )
    original_execute = telemetry_db.execute
    insert_calls = 0

    async def patched_execute(sql, params=None):
        nonlocal insert_calls
        if "INSERT INTO executions" in sql:
            insert_calls += 1
            raise sqlite3.IntegrityError("NOT NULL constraint failed")
        return await forward_execute(original_execute, sql, params)

    registration_ids = await registration_ids_for(telemetry_repo)
    with patch.object(telemetry_db, "execute", side_effect=patched_execute):
        dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback([record], registration_ids)

    assert dropped == [record]
    assert insert_calls == 1, "a dropped record is not retried"
    assert registration_ids.reported_missing == set()


async def test_persist_execution_batch_with_fk_fallback_empty_list(
    telemetry_repo: TelemetryRepository,
) -> None:
    """persist_execution_batch_with_fk_fallback() with empty list returns no dropped records."""
    dropped = await telemetry_repo.persist_execution_batch_with_fk_fallback(
        [], await registration_ids_for(telemetry_repo)
    )
    assert dropped == []


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_with_fk_fallback_rollback_on_exception(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch_with_fk_fallback() rolls back on unexpected errors."""
    # dup-ignore-end
    now = time.time()
    record = make_execution_record(
        listener_id=None, session_id=telemetry_session_id, execution_start_ts=now, duration_ms=5.0
    )

    registration_ids = await registration_ids_for(telemetry_repo)
    original_execute = telemetry_db.execute

    async def patched_execute(sql, params=None):
        if "BEGIN" in sql:
            raise RuntimeError("simulated connection failure")
        return await forward_execute(original_execute, sql, params)

    with (
        patch.object(telemetry_db, "execute", side_effect=patched_execute),
        pytest.raises(RuntimeError, match="simulated connection failure"),
    ):
        await telemetry_repo.persist_execution_batch_with_fk_fallback([record], registration_ids)


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_rollback_on_exception(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch() rolls back and re-raises on unexpected error."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())
    now = time.time()
    record = make_execution_record(listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=now)

    async def failing_executemany(_sql, _params):
        raise RuntimeError("simulated executemany failure")

    with (
        patch.object(telemetry_db, "executemany", side_effect=failing_executemany),
        pytest.raises(RuntimeError, match="simulated executemany failure"),
    ):
        await telemetry_repo.persist_execution_batch([record])

    cursor = await telemetry_db.execute("SELECT COUNT(*) FROM executions")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0, "No rows should be committed after rollback"


def make_blocking_event() -> BlockingEvent:  # factory-local: no shared BlockingEvent factory
    return BlockingEvent(
        session_id=None,
        app_key=DEFAULT_TEST_APP_KEY,
        instance_name=None,
        execution_id=None,
        tier="watchdog",
        primitive=None,
        source_location=None,
        stall_duration_ms=200.0,
        detected_ts=time.time(),
        source_tier="app",
        reason="attributed",
        frames=[],
    )


async def test_insert_blocking_event_drops_row_on_storage_error(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """insert_blocking_event() drops the row instead of raising when the DB write fails."""

    async def failing_execute(_sql, _params=None):
        raise sqlite3.OperationalError("database is locked")

    with patch.object(telemetry_db, "execute", side_effect=failing_execute):
        await telemetry_repo.insert_blocking_event(make_blocking_event())

    cursor = await telemetry_db.execute("SELECT COUNT(*) FROM blocking_events")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0


async def test_insert_blocking_event_propagates_programming_errors(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """insert_blocking_event() lets a non-storage error propagate rather than dropping it silently."""

    async def failing_execute(_sql, _params=None):
        raise RuntimeError("programming error")

    with (
        patch.object(telemetry_db, "execute", side_effect=failing_execute),
        pytest.raises(RuntimeError, match="programming error"),
    ):
        await telemetry_repo.insert_blocking_event(make_blocking_event())


async def test_on_conflict_target_matches_index(telemetry_db: aiosqlite.Connection) -> None:
    """Structural test: idx_listeners_natural columns exactly match ON CONFLICT target.

    Queries sqlite_master for idx_listeners_natural and asserts:
    (a) its column list is exactly (app_key, instance_name, name, topic)
    (b) the repository's ON CONFLICT target is verbatim (app_key, instance_name, name, topic)
    """
    # (a) Verify the index SQL from sqlite_master
    cursor = await telemetry_db.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_listeners_natural'"
    )
    row = await cursor.fetchone()
    assert row is not None, "idx_listeners_natural index must exist in schema"

    index_sql: str = row[0]
    # The SQL should contain exactly these four columns in this order
    assert "app_key, instance_name, name, topic" in index_sql, (
        f"idx_listeners_natural must index (app_key, instance_name, name, topic), got: {index_sql!r}"
    )
    # Must NOT have the old partial/expression form
    assert "COALESCE" not in index_sql, "idx_listeners_natural must not use COALESCE expression"
    assert "WHERE" not in index_sql, "idx_listeners_natural must not be a partial index"
    assert "handler_method" not in index_sql, "idx_listeners_natural must not include handler_method"

    # (b) Verify the repository ON CONFLICT target matches the index verbatim
    source = inspect.getsource(telemetry_repository_module.TelemetryRepository.register_listener)
    # The ON CONFLICT clause must contain exactly (app_key, instance_name, name, topic)
    assert "ON CONFLICT(app_key, instance_name, name, topic)" in source, (
        "register_listener() ON CONFLICT target must be (app_key, instance_name, name, topic) "
        "to match idx_listeners_natural"
    )
    # Must NOT contain the old partial/expression form
    assert "COALESCE" not in source or "ON CONFLICT" not in source.split("COALESCE")[0], (
        "register_listener() ON CONFLICT must not use COALESCE"
    )
