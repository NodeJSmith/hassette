"""Unit tests for the PRAGMA user_version migration runner.

Covers:
- migrations applied in order, user_version set atomically
- crash mid-migration leaves DB at previous version
- new columns (trigger_mode, retry_count, etc.) exist after 001
- kind CHECK constraint rejects invalid values at the SQL level
"""

import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from hassette.core.database.migration_runner import (
    _apply_migration,
    _set_auto_vacuum,
    collect_migrations,
    read_user_version,
    run_migrations,
)
from hassette.testing.config import LATEST_MIGRATION_VERSION
from tests.support.sql import (
    insert_execution_row,
    insert_job_row,
    insert_listener_row,
    insert_session_row,
    sqlite_conn,
    table_columns,
)

THREAD_SYNC_TIMEOUT_SECONDS = 5
THREAD_JOIN_TIMEOUT_SECONDS = 10
# How long an unserialized second run gets to reach its own first migration.
OVERLAP_WINDOW_SECONDS = 0.3
EXACTLY_ONE_PARENT_CHECK = r"CHECK constraint failed: \(listener_id IS NOT NULL\) \+ \(job_id IS NOT NULL\) = 1"


def _user_version(db_path: Path) -> int:
    with sqlite_conn(db_path) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


def tables(db_path: Path) -> set[str]:
    with sqlite_conn(db_path) as conn:
        cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        return {row[0] for row in cursor.fetchall()}


def columns(db_path: Path, table: str) -> set[str]:
    with sqlite_conn(db_path) as conn:
        return table_columns(conn, table)


def test_collect_migrations_finds_sql_files(tmp_path: Path) -> None:
    """collect_migrations returns {version: path} for numeric .sql stems."""
    (tmp_path / "001.sql").write_text("SELECT 1;")
    (tmp_path / "002.sql").write_text("SELECT 2;")
    (tmp_path / "not_numeric.sql").write_text("SELECT 3;")

    with patch("hassette.core.database.migration_runner._MIGRATIONS_DIR", tmp_path):
        result = collect_migrations(None)

    assert 1 in result
    assert 2 in result
    assert all(isinstance(k, int) for k in result)
    # non-numeric stem is excluded
    assert len(result) == 2


def test_collect_migrations_respects_target(tmp_path: Path) -> None:
    """collect_migrations with target=1 returns only version 1."""
    (tmp_path / "001.sql").write_text("SELECT 1;")
    (tmp_path / "002.sql").write_text("SELECT 2;")

    with patch("hassette.core.database.migration_runner._MIGRATIONS_DIR", tmp_path):
        result = collect_migrations(1)

    assert set(result.keys()) == {1}


def test_collect_migrations_empty_dir(tmp_path: Path) -> None:
    """collect_migrations returns empty dict for a directory with no .sql files."""
    with patch("hassette.core.database.migration_runner._MIGRATIONS_DIR", tmp_path):
        result = collect_migrations(None)

    assert result == {}


def test_read_user_version_fresh_db(tmp_path: Path) -> None:
    """Fresh database has PRAGMA user_version = 0."""
    db_path = tmp_path / "fresh.db"
    conn = sqlite3.connect(db_path)
    conn.close()

    assert read_user_version(db_path) == 0


def test_read_user_version_after_set(tmp_path: Path) -> None:
    """read_user_version returns the value set by a prior migration."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 5")
    conn.close()

    assert read_user_version(db_path) == 5


def test_set_auto_vacuum_sets_incremental(tmp_path: Path) -> None:
    """_set_auto_vacuum sets auto_vacuum = INCREMENTAL (2) on a fresh database."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)
    conn.close()

    _set_auto_vacuum(db_path)

    with sqlite_conn(db_path) as conn:
        mode = conn.execute("PRAGMA auto_vacuum").fetchone()[0]

    assert mode == 2


def test_set_auto_vacuum_noop_if_already_incremental(tmp_path: Path) -> None:
    """_set_auto_vacuum does not fail if auto_vacuum is already INCREMENTAL."""
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
    conn.close()

    # Should not raise
    _set_auto_vacuum(db_path)

    with sqlite_conn(db_path) as conn:
        mode = conn.execute("PRAGMA auto_vacuum").fetchone()[0]

    assert mode == 2


def test_apply_migration_creates_table(tmp_path: Path) -> None:
    """_apply_migration runs the SQL and sets PRAGMA user_version."""
    db_path = tmp_path / "test.db"
    sql_path = tmp_path / "001.sql"
    sql_path.write_text("CREATE TABLE foo (id INTEGER PRIMARY KEY);")

    _apply_migration(db_path, 1, sql_path)

    assert "foo" in tables(db_path)
    assert _user_version(db_path) == 1


def test_overlapping_runs_apply_each_migration_once(tmp_path: Path) -> None:
    """A run that starts while another is still applying waits for it, then applies nothing twice.

    A run abandoned by a startup timeout keeps going in its thread while the next run starts on the same
    database; without serialization both read the same starting version and apply the same migrations.
    """
    db_path = tmp_path / "test.db"
    first_started = threading.Event()
    release_first = threading.Event()
    applied: list[int] = []
    errors: list[Exception] = []

    def slow_apply(path: Path, version: int, sql_path: Path) -> None:
        applied.append(version)
        if version == 1:
            first_started.set()
            release_first.wait(timeout=THREAD_SYNC_TIMEOUT_SECONDS)
        _apply_migration(path, version, sql_path)

    def run() -> None:
        try:
            run_migrations(db_path)
        except Exception as exc:
            errors.append(exc)

    with patch("hassette.core.database.migration_runner._apply_migration", side_effect=slow_apply):
        abandoned = threading.Thread(target=run)
        abandoned.start()
        assert first_started.wait(timeout=THREAD_SYNC_TIMEOUT_SECONDS)
        second = threading.Thread(target=run)
        second.start()
        second.join(timeout=OVERLAP_WINDOW_SECONDS)
        release_first.set()
        abandoned.join(timeout=THREAD_JOIN_TIMEOUT_SECONDS)
        second.join(timeout=THREAD_JOIN_TIMEOUT_SECONDS)
        assert not abandoned.is_alive(), "first migration run did not finish"
        assert not second.is_alive(), "second migration run did not finish"

    assert errors == []
    assert applied == list(range(1, LATEST_MIGRATION_VERSION + 1))
    assert _user_version(db_path) == LATEST_MIGRATION_VERSION


def test_apply_migration_sets_version_atomically(tmp_path: Path) -> None:
    """Simulated crash mid-migration leaves DB at previous user_version.

    Each migration is atomic — crash leaves DB at previous version.
    """
    db_path = tmp_path / "test.db"

    # Apply migration 1 successfully first
    sql1 = tmp_path / "001.sql"
    sql1.write_text("CREATE TABLE v1 (id INTEGER PRIMARY KEY);")
    _apply_migration(db_path, 1, sql1)
    assert _user_version(db_path) == 1

    # Simulate migration 2 that raises mid-way by having bad SQL after a valid statement
    sql2 = tmp_path / "002.sql"
    sql2.write_text("CREATE TABLE v2 (id INTEGER PRIMARY KEY);\nNOT VALID SQL;")

    with pytest.raises(RuntimeError, match="Migration 2"):
        _apply_migration(db_path, 2, sql2)

    # user_version must still be 1 — the failed migration left no trace
    assert _user_version(db_path) == 1
    # v2 table must not exist (rolled back)
    assert "v2" not in tables(db_path)


def test_run_migrations_applies_001(tmp_path: Path) -> None:
    """run_migrations applies all migrations in order and sets version to head."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    assert _user_version(db_path) == LATEST_MIGRATION_VERSION
    assert "executions" in tables(db_path)
    assert "listeners" in tables(db_path)
    assert "scheduled_jobs" in tables(db_path)
    assert "sessions" in tables(db_path)
    assert "log_records" in tables(db_path)
    assert "blocking_events" in tables(db_path)
    assert "app_manifests" in tables(db_path)


def test_run_migrations_idempotent(tmp_path: Path) -> None:
    """Calling run_migrations twice does not raise or change the version."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)
    run_migrations(db_path)  # second call is a no-op

    assert _user_version(db_path) == LATEST_MIGRATION_VERSION


def test_run_migrations_partial_target(tmp_path: Path) -> None:
    """run_migrations with target=0 applies nothing to a fresh database."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path, target=0)

    assert _user_version(db_path) == 0
    assert "executions" not in tables(db_path)


def test_run_migrations_skips_already_applied(tmp_path: Path) -> None:
    """Migrations up to current version are not reapplied."""
    migrations_dir = tmp_path / "migrations_sql"
    migrations_dir.mkdir()
    real_001 = Path(__file__).parent.parent.parent.parent / "src" / "hassette" / "migrations_sql" / "001.sql"
    (migrations_dir / "001.sql").write_bytes(real_001.read_bytes())
    db_path = tmp_path / "test.db"

    with patch("hassette.core.database.migration_runner._MIGRATIONS_DIR", migrations_dir):
        run_migrations(db_path)
        version_after_first = _user_version(db_path)

        # A fake second migration with invalid SQL must never run, because
        # version 1 is already current and target=1 caps application at 1.
        (migrations_dir / "002.sql").write_text("THIS IS INVALID SQL THAT SHOULD NEVER RUN;")
        run_migrations(db_path, target=1)
        assert _user_version(db_path) == version_after_first


def test_new_columns_exist_after_001(tmp_path: Path) -> None:
    """Known future columns exist in executions table after 001 applies."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    cols = columns(db_path, "executions")
    # Future columns baked into initial schema to avoid follow-up migrations
    assert "trigger_mode" in cols, "trigger_mode missing from executions"
    assert "retry_count" in cols, "retry_count missing from executions"
    assert "attempt_number" in cols, "attempt_number missing from executions"
    assert "args_json" in cols, "args_json missing from executions"
    assert "kwargs_json" in cols, "kwargs_json missing from executions"


def test_kind_check_rejects_invalid_values(tmp_path: Path) -> None:
    """Kind CHECK constraint rejects values other than 'handler' and 'job'."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    with sqlite_conn(db_path, foreign_keys=True) as conn:
        insert_session_row(conn)
        insert_listener_row(conn)
        conn.commit()

        # Valid kind values must succeed
        insert_execution_row(conn, kind="handler", listener_id=1, session_id=1, execution_start_ts=1.0, duration_ms=5.0)
        conn.commit()

        # Invalid kind must raise IntegrityError
        with pytest.raises(sqlite3.IntegrityError):
            insert_execution_row(
                conn, kind="invalid_kind", listener_id=1, session_id=1, execution_start_ts=2.0, duration_ms=5.0
            )


def test_kind_check_accepts_job(tmp_path: Path) -> None:
    """kind='job' is accepted when job_id is set (and listener_id is NULL)."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    with sqlite_conn(db_path, foreign_keys=True) as conn:
        insert_session_row(conn)
        insert_job_row(conn)
        conn.commit()

        insert_execution_row(conn, kind="job", job_id=1, session_id=1, execution_start_ts=1.0, duration_ms=5.0)
        conn.commit()

        cursor = conn.execute("SELECT kind FROM executions WHERE id = 1")
        assert cursor.fetchone()[0] == "job"


def test_fk_mutex_check_rejects_both_null(tmp_path: Path) -> None:
    """CHECK constraint rejects rows with both listener_id and job_id NULL."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    with sqlite_conn(db_path, foreign_keys=True) as conn:
        insert_session_row(conn)
        conn.commit()

        # Raw SQL because insert_execution_row fills in a listener_id when both are None.
        with pytest.raises(sqlite3.IntegrityError, match=EXACTLY_ONE_PARENT_CHECK):
            conn.execute(
                "INSERT INTO executions "
                "(kind, listener_id, job_id, session_id, execution_start_ts, duration_ms, status)"
                " VALUES ('handler', NULL, NULL, 1, 1.0, 5.0, 'success')"
            )


def test_fk_mutex_check_rejects_both_set(tmp_path: Path) -> None:
    """CHECK constraint rejects rows with both listener_id and job_id set."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    with sqlite_conn(db_path, foreign_keys=True) as conn:
        insert_session_row(conn)
        insert_listener_row(conn)
        insert_job_row(conn)
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError, match=EXACTLY_ONE_PARENT_CHECK):
            insert_execution_row(
                conn, kind="handler", listener_id=1, job_id=1, session_id=1, execution_start_ts=1.0, duration_ms=5.0
            )


def test_listeners_natural_key_unique_index(tmp_path: Path) -> None:
    """idx_listeners_natural is on (app_key, instance_index, name, topic) with no WHERE filter."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path)

    with sqlite_conn(db_path) as conn:
        cursor = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_listeners_natural'")
        row = cursor.fetchone()

    assert row is not None, "idx_listeners_natural index not found"
    index_sql = row[0].lower()

    # Must include name and topic
    assert "name" in index_sql
    assert "topic" in index_sql

    # Must NOT have a WHERE clause (once-listeners now participate in upsert)
    assert "where" not in index_sql

    # Must NOT include handler_method or coalesce in the key
    assert "handler_method" not in index_sql
    assert "coalesce" not in index_sql


def test_migration_033_backfills_target_rows_from_recorded_writes(tmp_path: Path) -> None:
    """Writes recorded before 033 are found by target afterwards."""
    db_path = tmp_path / "test.db"
    run_migrations(db_path, target=32)
    with sqlite_conn(db_path) as conn:
        for write_id, target in (("a", '{"entity_id":["light.a","light.a"],"area_id":["porch"]}'), ("b", None)):
            conn.execute(
                "INSERT INTO api_writes (write_id, app_key, instance_name, kind, target, outcome, sent_ts) "
                "VALUES (?, 'app', 'main', 'call_service', ?, 'success', 5.0)",
                (write_id, target),
            )
        conn.commit()

    run_migrations(db_path)

    with sqlite_conn(db_path) as conn:
        rows = conn.execute("SELECT target_kind, target_id, sent_ts FROM api_write_targets ORDER BY 1").fetchall()
    assert [tuple(row) for row in rows] == [("area", "porch", 5.0), ("entity", "light.a", 5.0)]
