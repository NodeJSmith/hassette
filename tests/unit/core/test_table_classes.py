"""Pins the class of every hassette.db table and keeps retention targets on telemetry tables only."""

import sqlite3
from contextlib import closing
from pathlib import Path

from hassette.core.migration_runner import run_migrations
from hassette.core.retention_targets import _FAILSAFE_TABLES, _RETENTION_TABLES, TABLE_CLASSES, TableClass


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
