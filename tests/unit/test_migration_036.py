"""Tests for migration 036: lifecycle_events accepts service rows (#5268)."""

import sqlite3

import pytest

from hassette.core.database.migration_runner import run_migrations
from tests.support.sql import sqlite_conn

INSERT = """
    INSERT INTO lifecycle_events (session_id, kind, to_status, details, ts) VALUES (1, ?, 'failed', '{}', 1.0)
"""


class TestMigration036:
    """Migration 036 rebuilds ``lifecycle_events``, keeping its rows, ids and indexes."""

    def test_rows_are_kept_and_service_rows_are_accepted(self, tmp_path_factory: pytest.TempPathFactory) -> None:
        db_path = tmp_path_factory.mktemp("migration_036") / "test.db"
        run_migrations(db_path, target=35)
        with sqlite_conn(db_path) as conn:
            conn.execute("INSERT INTO sessions (id, started_at, last_heartbeat_at, status) VALUES (1, 1, 1, 'running')")
            conn.execute(INSERT, ("app",))
            conn.execute(INSERT, ("block",))
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(INSERT, ("service",))
            conn.commit()

        run_migrations(db_path, target=36)

        with sqlite_conn(db_path) as conn:
            conn.execute(INSERT, ("service",))
            rows = list(conn.execute("SELECT id, kind FROM lifecycle_events ORDER BY id"))
            indexes = {row[1] for row in conn.execute("PRAGMA index_list(lifecycle_events)")}
        assert [tuple(row) for row in rows] == [(1, "app"), (2, "block"), (3, "service")]
        assert indexes == {"idx_le_ts", "idx_le_app_ts", "idx_le_session"}
