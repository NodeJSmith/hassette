"""Tests for migration 031: integration_entities leaves hassette.db (spec 164)."""

import pytest

from hassette.core.database.migration_runner import run_migrations
from tests.support.sql import sqlite_conn


class TestMigration031:
    """Migration 031 drops ``integration_entities`` and copies nothing out of it."""

    def test_integration_entities_is_dropped_and_its_rows_are_not_kept(
        self, tmp_path_factory: pytest.TempPathFactory
    ) -> None:
        """A 030 database's declared entities are dropped, not copied: apps set their values again at the next start."""
        db_path = tmp_path_factory.mktemp("migration_031") / "test.db"
        run_migrations(db_path, target=30)
        with sqlite_conn(db_path) as conn:
            conn.execute(
                "INSERT INTO integration_entities (app_key, instance_name, key, platform, name, value) "
                "VALUES ('my_app', 'kitchen', 'show', 'switch', 'Show', 'true')"
            )
            conn.commit()

        run_migrations(db_path, target=31)

        with sqlite_conn(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 31
        assert "integration_entities" not in tables
        assert {"sessions", "listeners", "scheduled_jobs"} <= tables
