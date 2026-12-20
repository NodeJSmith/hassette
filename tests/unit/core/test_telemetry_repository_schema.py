"""Unit tests for TelemetryRepository execution batch persistence, schema shape, and query builders.

Kept as a single file rather than split by concern: no shorter filename covers all three areas, and
splitting would trade one imperfect file name for two or three others sharing the same fixtures and
setup. A reader who searches for `persist_execution_batch`, `build_delete_stale_jobs_query`,
or `build_retire_query` and doesn't find them by name should check this file next.
"""

import time
from collections.abc import Callable

import aiosqlite
import pytest
from hassette_wire import ExecutionStatus

from hassette.core.execution_record import ExecutionRecord
from hassette.core.telemetry.reconcile_sql import (
    build_delete_stale_jobs_query,
    build_retire_query,
    build_retire_unconfigured_instances_query,
    history_exists_sql,
)
from hassette.core.telemetry.repository import TelemetryRepository
from tests.support.factories import (
    DEFAULT_TEST_APP_KEY,
    make_execution_record,
    make_job_registration,
    make_listener_registration,
)
from tests.support.registration_rows import register_job_row, register_listener_row


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_inserts_handler_records(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch() inserts handler ExecutionRecords into the executions table."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())

    now = time.time()
    records = [
        make_execution_record(listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=now),
        ExecutionRecord(
            kind="handler",
            listener_id=listener_id,
            session_id=telemetry_session_id,
            execution_start_ts=now + 1,
            duration_ms=10.0,
            status=ExecutionStatus.ERROR,
            error_type="ValueError",
            error_message="oops",
            error_traceback="Traceback...",
        ),
    ]

    await telemetry_repo.persist_execution_batch(records)

    cursor = await telemetry_db.execute(
        "SELECT status, duration_ms, kind FROM executions WHERE listener_id = ? ORDER BY execution_start_ts",
        (listener_id,),
    )
    rows = list(await cursor.fetchall())
    assert len(rows) == 2
    assert rows[0]["status"] == "success"
    assert rows[0]["kind"] == "handler"
    assert rows[1]["status"] == "error"
    assert rows[1]["kind"] == "handler"


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_inserts_job_records(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch() inserts job ExecutionRecords into the executions table."""
    # dup-ignore-end
    job_id = await register_job_row(telemetry_repo, make_job_registration())

    now = time.time()
    records = [
        ExecutionRecord(
            kind="job",
            job_id=job_id,
            session_id=telemetry_session_id,
            execution_start_ts=now,
            duration_ms=20.0,
            status=ExecutionStatus.SUCCESS,
        ),
    ]

    await telemetry_repo.persist_execution_batch(records)

    # dup-ignore-start: shares the "fetch one row, assert count then fields" shape with
    # tests/integration/test_command_executor.py's post-drain assertions — different test tier
    # (unit vs. integration) exercising unrelated code paths (TelemetryRepository.persist_execution_batch
    # here vs. execution_pipeline.drain_and_persist there); not extractable across that boundary.
    cursor = await telemetry_db.execute(
        "SELECT status, job_id, kind FROM executions WHERE job_id = ?",
        (job_id,),
    )
    rows = list(await cursor.fetchall())
    assert len(rows) == 1
    assert rows[0]["status"] == "success"
    assert rows[0]["job_id"] == job_id
    assert rows[0]["kind"] == "job"
    # dup-ignore-end


async def test_persist_execution_batch_handles_empty_list(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
) -> None:
    """persist_execution_batch() with empty list completes without error and inserts nothing."""
    await telemetry_repo.persist_execution_batch([])

    cursor = await telemetry_db.execute("SELECT COUNT(*) AS count FROM executions")
    row = await cursor.fetchone()
    assert row is not None
    assert row["count"] == 0


# dup-ignore-start: pytest test function signature — Python has no way to share a function
# signature between separate test functions (see .claude/rules/tests-unit-core.md).
async def test_persist_execution_batch_unified(
    telemetry_repo: TelemetryRepository,
    telemetry_db: aiosqlite.Connection,
    telemetry_session_id: int,
) -> None:
    """persist_execution_batch() inserts ExecutionRecord rows into executions with correct kind."""
    # dup-ignore-end
    listener_id = await register_listener_row(telemetry_repo, make_listener_registration())
    job_id = await register_job_row(telemetry_repo, make_job_registration())

    now = time.time()
    records = [
        make_execution_record(listener_id=listener_id, session_id=telemetry_session_id, execution_start_ts=now),
        ExecutionRecord(
            kind="job",
            job_id=job_id,
            session_id=telemetry_session_id,
            execution_start_ts=now + 1,
            duration_ms=15.0,
            status=ExecutionStatus.SUCCESS,
        ),
    ]

    await telemetry_repo.persist_execution_batch(records)

    cursor = await telemetry_db.execute("SELECT kind, listener_id, job_id FROM executions ORDER BY execution_start_ts")
    rows = list(await cursor.fetchall())
    assert len(rows) == 2
    assert rows[0]["kind"] == "handler"
    assert rows[0]["listener_id"] == listener_id
    assert rows[0]["job_id"] is None
    assert rows[1]["kind"] == "job"
    assert rows[1]["job_id"] == job_id
    assert rows[1]["listener_id"] is None


async def test_schema_has_name_column(telemetry_db: aiosqlite.Connection) -> None:
    """Listeners table includes the name column (NOT NULL in unified schema)."""
    cursor = await telemetry_db.execute("PRAGMA table_info(listeners)")
    rows = list(await cursor.fetchall())
    column_names = [row["name"] for row in rows]
    assert "name" in column_names


async def test_schema_has_retired_at_column(telemetry_db: aiosqlite.Connection) -> None:
    """Both listeners and scheduled_jobs have a retired_at column."""
    cursor = await telemetry_db.execute("PRAGMA table_info(listeners)")
    rows = list(await cursor.fetchall())
    listener_columns = [row["name"] for row in rows]
    assert "retired_at" in listener_columns

    cursor = await telemetry_db.execute("PRAGMA table_info(scheduled_jobs)")
    rows = list(await cursor.fetchall())
    job_columns = [row["name"] for row in rows]
    assert "retired_at" in job_columns


async def test_unique_index_enforced(telemetry_db: aiosqlite.Connection) -> None:
    """Two non-once listeners with same natural key (name + topic) raises IntegrityError."""
    sql = """
        INSERT INTO listeners
            (app_key, name, handler_method, topic, once, source_location)
        VALUES ('app', 'app.handler', 'app.handler', 'light.on', 0, 'app.py:1')
    """
    await telemetry_db.execute(sql)
    await telemetry_db.commit()

    with pytest.raises(aiosqlite.IntegrityError):
        await telemetry_db.execute(sql)


async def test_active_views_exist(telemetry_db: aiosqlite.Connection) -> None:
    """SELECT * FROM active_listeners and active_scheduled_jobs succeeds."""
    cursor = await telemetry_db.execute("SELECT * FROM active_listeners")
    rows = list(await cursor.fetchall())
    assert rows == []

    cursor = await telemetry_db.execute("SELECT * FROM active_scheduled_jobs")
    rows = list(await cursor.fetchall())
    assert rows == []


def test_build_delete_stale_jobs_query_includes_instance_name_clause() -> None:
    """build_delete_stale_jobs_query() with instance_name adds the AND instance_name clause and bind param."""
    sql, params = build_delete_stale_jobs_query(DEFAULT_TEST_APP_KEY, [], instance_name="instance_2")

    assert "AND instance_name = :instance_name" in sql
    assert params["instance_name"] == "instance_2"


def test_build_delete_stale_jobs_query_omits_instance_name_clause_when_none() -> None:
    """build_delete_stale_jobs_query() with instance_name=None (default) adds no clause."""
    sql, params = build_delete_stale_jobs_query(DEFAULT_TEST_APP_KEY, [])

    assert "instance_name" not in sql
    assert "instance_name" not in params


@pytest.mark.parametrize("table", ["listeners", "scheduled_jobs"])
def test_build_retire_query_includes_instance_name_clause(table: str) -> None:
    """build_retire_query() with instance_name adds the AND instance_name clause and bind param."""
    sql, params = build_retire_query(
        table, DEFAULT_TEST_APP_KEY, [], time.time(), only_with_history=False, instance_name="instance_3"
    )

    assert "AND instance_name = :instance_name" in sql
    assert params["instance_name"] == "instance_3"


@pytest.mark.parametrize("table", ["listeners", "scheduled_jobs"])
def test_build_retire_query_omits_instance_name_clause_when_none(table: str) -> None:
    """build_retire_query() with instance_name=None (default) adds no clause."""
    sql, params = build_retire_query(table, DEFAULT_TEST_APP_KEY, [], time.time(), only_with_history=False)

    assert "instance_name" not in sql
    assert "instance_name" not in params


@pytest.mark.parametrize(
    "build",
    [
        lambda table: history_exists_sql(table),
        lambda table: build_retire_query(table, DEFAULT_TEST_APP_KEY, [], time.time(), only_with_history=False),
        lambda table: build_retire_unconfigured_instances_query(table, [], time.time()),
    ],
    ids=["history_exists_sql", "build_retire_query", "build_retire_unconfigured_instances_query"],
)
def test_reconcile_builders_refuse_unknown_table(build: Callable[[str], object]) -> None:
    """Every builder that interpolates a table name rejects one outside the allowlist."""
    with pytest.raises(ValueError, match="unknown table"):
        build("app_manifests; DROP TABLE executions")
