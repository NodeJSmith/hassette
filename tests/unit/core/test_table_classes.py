"""Pins the class of every hassette.db table, keeps retention targets on telemetry tables only, and pins the
SQL of the deletes guarded by the tables' ``session_id`` and ``app_key`` references.
"""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from hassette.core.database_service import DatabaseService
from hassette.core.migration_runner import run_migrations
from hassette.core.retention_targets import _FAILSAFE_TABLES, _RETENTION_TABLES, TABLE_CLASSES, TableClass

from ._fixtures_retention import db, mock_hassette_for_db, retention_service

__all__ = ["db", "mock_hassette_for_db", "retention_service"]  # re-exposed as fixtures

DELETE_SESSIONS_SQL = """
    DELETE FROM sessions
    WHERE stopped_at IS NOT NULL AND stopped_at < ?
      AND id IS NOT ?
      AND NOT EXISTS (SELECT 1 FROM executions WHERE session_id = sessions.id)
      AND NOT EXISTS (SELECT 1 FROM blocking_events WHERE session_id = sessions.id)
      AND NOT EXISTS (SELECT 1 FROM api_writes WHERE session_id = sessions.id)
      AND NOT EXISTS (SELECT 1 FROM lifecycle_events WHERE session_id = sessions.id)
"""

PRUNE_MANIFESTS_SQL = """
    DELETE FROM app_manifests
    WHERE app_key NOT IN (SELECT value FROM json_each(:live_keys))
      AND NOT EXISTS (SELECT 1 FROM listeners WHERE listeners.app_key = app_manifests.app_key)
      AND NOT EXISTS (SELECT 1 FROM scheduled_jobs WHERE scheduled_jobs.app_key = app_manifests.app_key)
      AND NOT EXISTS (SELECT 1 FROM log_records WHERE log_records.app_key = app_manifests.app_key)
      AND NOT EXISTS (SELECT 1 FROM blocking_events WHERE blocking_events.app_key = app_manifests.app_key)
      AND NOT EXISTS (SELECT 1 FROM api_writes WHERE api_writes.app_key = app_manifests.app_key)
      AND NOT EXISTS (SELECT 1 FROM lifecycle_events WHERE lifecycle_events.app_key = app_manifests.app_key)
    RETURNING app_key
"""


def normalize_sql(sql: str) -> str:
    return " ".join(sql.split())


def migrated_tables(db_path: Path) -> set[str]:
    run_migrations(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        return {name for (name,) in rows}


def test_every_migrated_table_is_classified(tmp_path: Path) -> None:
    """A table added by a migration must be classified, and a dropped table must leave the registry."""
    assert migrated_tables(tmp_path / "hassette.db") == set(TABLE_CLASSES)


def test_retention_and_failsafe_targets_are_telemetry() -> None:
    """Age retention and the size failsafe delete rows only from telemetry tables."""
    targets = {t.table for t in [*_RETENTION_TABLES, *_FAILSAFE_TABLES]}
    non_telemetry = {table for table in targets if TABLE_CLASSES.get(table) is not TableClass.TELEMETRY}
    assert non_telemetry == set()


@pytest.mark.parametrize(
    ("table", "expected_sql"),
    [
        pytest.param("sessions", DELETE_SESSIONS_SQL, id="sessions"),
        pytest.param("app_manifests", PRUNE_MANIFESTS_SQL, id="app_manifests"),
    ],
)
async def test_reference_guarded_delete_sql(
    db: aiosqlite.Connection,
    retention_service: DatabaseService,
    monkeypatch: pytest.MonkeyPatch,
    table: str,
    expected_sql: str,
) -> None:
    """The parent-guard phase keeps every session and manifest that a table still references."""
    executed: list[str] = []
    real_execute = db.execute

    async def recording_execute(sql: str, *args: Any, **kwargs: Any) -> aiosqlite.Cursor:
        executed.append(normalize_sql(sql))
        return await real_execute(sql, *args, **kwargs)

    monkeypatch.setattr(db, "execute", recording_execute)
    await retention_service._run_parent_guard_deletes(  # pyright: ignore[reportPrivateUsage]
        cutoff=0.0, now=0.0, live_app_keys=[], live_instances=[], current_session_id=None
    )

    deletes = [sql for sql in executed if sql.startswith(f"DELETE FROM {table} ")]
    assert deletes == [normalize_sql(expected_sql)]
