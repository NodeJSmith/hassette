"""Tests for migration 032: listeners.priority is dropped (#4563)."""

import pytest

from hassette.core.database.migration_runner import run_migrations
from tests.support.sql import sqlite_conn


class TestMigration032:
    """Migration 032 drops ``listeners.priority`` and keeps every listener row."""

    def test_priority_column_is_dropped_and_rows_are_kept(self, tmp_path_factory: pytest.TempPathFactory) -> None:
        db_path = tmp_path_factory.mktemp("migration_032") / "test.db"
        run_migrations(db_path, target=31)
        with sqlite_conn(db_path) as conn:
            conn.execute("""
                INSERT INTO listeners (app_key, instance_name, handler_method, topic, name, source_location, priority)
                VALUES ('my_app', 'kitchen', 'on_light', 'state_changed', 'light', 'app.py:1', 100)
            """)
            conn.commit()

        run_migrations(db_path, target=32)

        with sqlite_conn(db_path) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(listeners)")}
            listener_names = [row[0] for row in conn.execute("SELECT name FROM listeners")]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == 32
        assert "priority" not in columns
        assert listener_names == ["light"]
