"""Unit tests for DatabaseService retention-target definitions, batched delete helpers, and parent-guard skip logging.

Split out of ``test_database_service.py`` (see that file's docstring and
.claude/rules/tests-unit-core.md) once the write-queue/submit tests there grew the file past
house-lint's HSL102 threshold. These tests call the retention helpers directly, without a seeded
telemetry database; the end-to-end retention cleanup tests (which also cover the parent-guard skip
streak through ``_do_run_retention_cleanup``) live in ``test_log_records_retention.py``.
"""

import dataclasses
import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiosqlite
import pytest

from hassette.core.database.failsafe import _execute_failsafe_delete
from hassette.core.database.retention import PARENT_GUARD_SKIP_ESCALATION_CYCLES, _execute_target_delete
from hassette.core.database.retention_targets import _FAILSAFE_TABLES, _RETENTION_TABLES, RetentionTarget
from hassette.core.database.service import DatabaseService
from tests.unit.core._fixtures_database_service import mock_hassette, service

__all__ = ["mock_hassette", "service"]  # re-exposed as fixtures

WIDGETS_TARGET = RetentionTarget(
    table="widgets",
    timestamp_col="ts",
    priority=0,
    retention_days_getter=lambda _cfg: 0,
    failsafe_label="widgets",
)

WIDGETS_FRAMEWORK_TARGET = RetentionTarget(
    table="widgets",
    timestamp_col="ts",
    priority=0,
    retention_days_getter=lambda _cfg: 0,
    failsafe_label="framework widgets",
    source_tier="framework",
)


def test_retention_tables_is_list_of_retention_targets() -> None:
    assert isinstance(_RETENTION_TABLES, list)
    assert len(_RETENTION_TABLES) > 0
    for entry in _RETENTION_TABLES:
        assert isinstance(entry, RetentionTarget)


def test_retention_tables_contains_expected_tables() -> None:
    table_names = {t.table for t in _RETENTION_TABLES}
    assert table_names == {
        "log_records",
        "executions",
        "blocking_events",
        "api_writes",
        "listener_misses",
        "lifecycle_events",
        "counter_slices",
    }


def test_retention_tables_split_executions_and_log_records_by_tier() -> None:
    """Executions and log_records each appear twice (per source tier, and DEBUG plus all levels); every other
    table appears once.
    """
    tables = [t.table for t in _RETENTION_TABLES]
    assert sorted({table for table in tables if tables.count(table) > 1}) == ["executions", "log_records"]
    assert all(tables.count(table) <= 2 for table in tables)


def test_retention_tables_priority_ordering() -> None:
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert (
        by_label["debug log records"].priority
        < by_label["listener misses"].priority
        < by_label["framework executions"].priority
        < by_label["blocking events"].priority
        < by_label["app executions"].priority
        == by_label["api writes"].priority
        < by_label["log records"].priority
        < by_label["lifecycle events"].priority
    )


def test_lifecycle_events_age_out_on_retention_days_and_are_failsafe_exempt() -> None:
    """Parent spec 142 D12: the lifecycle table explains an overage, so only age removes its rows."""
    target = next(t for t in _RETENTION_TABLES if t.table == "lifecycle_events")
    assert (target.timestamp_col, target.failsafe_exempt) == ("ts", True)
    config = SimpleNamespace(database=SimpleNamespace(retention_days=11))
    assert target.retention_days_getter(config) == 11  # pyright: ignore[reportArgumentType]


def test_failsafe_tables_excludes_exempt_targets() -> None:
    """The size failsafe operates on _FAILSAFE_TABLES, which drops failsafe_exempt targets.

    Of log_records, only the DEBUG rows are in the chain, and they go first: INFO and above are
    small next to executions and hold the data most needed to diagnose whatever filled the database.
    """
    log_targets = [t for t in _FAILSAFE_TABLES if t.table == "log_records"]
    assert [t.level for t in log_targets] == ["DEBUG"]
    assert [t.failsafe_label for t in _FAILSAFE_TABLES] == [
        "debug log records",
        "listener misses",
        "framework executions",
        "blocking events",
        "app executions",
        "api writes",
    ]


def test_debug_log_target_is_alone_in_its_priority_group() -> None:
    """The DEBUG tier is drained and capped on its own, before any execution tier is touched."""
    debug = next(t for t in _RETENTION_TABLES if t.failsafe_label == "debug log records")
    assert debug.table == "log_records"
    assert debug.level == "DEBUG"
    assert [t.failsafe_label for t in _FAILSAFE_TABLES if t.priority == debug.priority] == ["debug log records"]
    assert all(t.priority > debug.priority for t in _FAILSAFE_TABLES if t is not debug)


def test_debug_log_target_ages_out_with_log_records(mock_hassette: MagicMock) -> None:
    """DEBUG lines share log_retention_days with every other log line; there is no separate age."""
    mock_hassette.config.logging.log_retention_days = 3
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["debug log records"].retention_days_getter(mock_hassette.config) == 3


def test_retention_tables_still_manages_exempt_targets() -> None:
    """Exemption is failsafe-only: age-based retention still covers each exempt table."""
    exempt = {t.failsafe_label for t in _RETENTION_TABLES if t.failsafe_exempt}
    assert exempt == {"log records", "lifecycle events", "counter slices"}


def test_retention_target_timestamp_columns() -> None:
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["log records"].timestamp_col == "timestamp"
    assert by_label["framework executions"].timestamp_col == "execution_start_ts"
    assert by_label["app executions"].timestamp_col == "execution_start_ts"
    assert by_label["blocking events"].timestamp_col == "detected_ts"


def test_retention_target_source_tier() -> None:
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["framework executions"].source_tier == "framework"
    assert by_label["app executions"].source_tier == "app"
    assert by_label["blocking events"].source_tier is None
    assert by_label["log records"].source_tier is None


def test_retention_days_getter_for_log_records(mock_hassette: MagicMock) -> None:
    mock_hassette.config.logging.log_retention_days = 3
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["log records"].retention_days_getter(mock_hassette.config) == 3


def test_retention_days_getter_for_app_executions(mock_hassette: MagicMock) -> None:
    mock_hassette.config.database.retention_days = 14
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["app executions"].retention_days_getter(mock_hassette.config) == 14


def test_retention_days_getter_for_framework_executions(mock_hassette: MagicMock) -> None:
    mock_hassette.config.database.framework_retention_days = 2
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["framework executions"].retention_days_getter(mock_hassette.config) == 2


def test_retention_days_getter_for_blocking_events(mock_hassette: MagicMock) -> None:
    mock_hassette.config.database.retention_days = 21
    by_label = {t.failsafe_label: t for t in _RETENTION_TABLES}
    assert by_label["blocking events"].retention_days_getter(mock_hassette.config) == 21


def test_retention_target_is_frozen() -> None:
    target = _RETENTION_TABLES[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        target.table = "mutated"  # pyright: ignore[reportAttributeAccessIssue]


@pytest.fixture
async def memory_db() -> AsyncIterator[aiosqlite.Connection]:
    """In-memory SQLite connection with a table shaped like a RetentionTarget's target table.

    Uses isolation_level=None (autocommit) to match the real connections DatabaseService opens
    in _initialize() — see core/database/service.py's connect_daemon() calls. Without this, a
    commit()/rollback() failure in a test behaves differently here than it does in production.
    """
    async with aiosqlite.connect(":memory:", isolation_level=None) as db:
        await db.execute(
            "CREATE TABLE widgets (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
            "source_tier TEXT NOT NULL DEFAULT 'app')"
        )
        await db.commit()
        yield db


async def test_execute_target_delete_removes_rows_older_than_cutoff(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts) VALUES (1.0), (5.0), (10.0)")
    await memory_db.commit()

    deleted = await _execute_target_delete(memory_db, WIDGETS_TARGET, cutoff=6.0, batch_limit=100)

    assert deleted == 2

    cursor = await memory_db.execute("SELECT ts FROM widgets")
    rows = await cursor.fetchall()
    assert [row[0] for row in rows] == [10.0]


async def test_execute_target_delete_returns_zero_when_nothing_matches(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts) VALUES (10.0)")
    await memory_db.commit()

    deleted = await _execute_target_delete(memory_db, WIDGETS_TARGET, cutoff=1.0, batch_limit=100)

    assert deleted == 0


async def test_execute_target_delete_caps_at_batch_limit(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts) VALUES (1.0), (2.0), (3.0)")
    await memory_db.commit()

    deleted = await _execute_target_delete(memory_db, WIDGETS_TARGET, cutoff=100.0, batch_limit=2)

    assert deleted == 2
    cursor = await memory_db.execute("SELECT COUNT(*) FROM widgets")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 1


async def test_execute_target_delete_filters_by_source_tier(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts, source_tier) VALUES (1.0, 'app'), (1.0, 'framework')")
    await memory_db.commit()

    deleted = await _execute_target_delete(memory_db, WIDGETS_FRAMEWORK_TARGET, cutoff=100.0, batch_limit=100)

    assert deleted == 1
    cursor = await memory_db.execute("SELECT source_tier FROM widgets")
    rows = await cursor.fetchall()
    assert [row[0] for row in rows] == ["app"]


async def test_execute_failsafe_delete_removes_oldest_n_rows(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts) VALUES (1.0), (2.0), (3.0), (4.0)")
    await memory_db.commit()

    deleted = await _execute_failsafe_delete(memory_db, WIDGETS_TARGET, batch_limit=2)

    assert deleted == 2

    cursor = await memory_db.execute("SELECT ts FROM widgets ORDER BY ts")
    rows = await cursor.fetchall()
    assert [row[0] for row in rows] == [3.0, 4.0]


async def test_execute_failsafe_delete_caps_at_available_rows(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts) VALUES (1.0)")
    await memory_db.commit()

    deleted = await _execute_failsafe_delete(memory_db, WIDGETS_TARGET, batch_limit=100)

    assert deleted == 1


async def test_execute_failsafe_delete_filters_by_source_tier(memory_db: aiosqlite.Connection) -> None:
    await memory_db.execute("INSERT INTO widgets (ts, source_tier) VALUES (1.0, 'app'), (2.0, 'framework')")
    await memory_db.commit()

    deleted = await _execute_failsafe_delete(memory_db, WIDGETS_FRAMEWORK_TARGET, batch_limit=100)

    assert deleted == 1
    cursor = await memory_db.execute("SELECT source_tier FROM widgets")
    rows = await cursor.fetchall()
    assert [row[0] for row in rows] == ["app"]


def test_parent_guard_skip_escalates_to_error_after_consecutive_cycles(
    service: DatabaseService, caplog: pytest.LogCaptureFixture
) -> None:
    """Each skipped cycle extends the streak; the skip is a WARNING naming the streak length until
    ``PARENT_GUARD_SKIP_ESCALATION_CYCLES`` is reached, then an ERROR saying retired rows aren't pruned.
    """
    for cycle in range(1, PARENT_GUARD_SKIP_ESCALATION_CYCLES + 1):
        caplog.clear()
        with caplog.at_level(logging.INFO):
            service._record_parent_guard_skip({"blocking events"}, set())

        assert service._consecutive_parent_guard_skips == cycle
        [record] = [r for r in caplog.records if "skipping parent-guard deletes" in r.getMessage()]
        assert "failed: blocking events" in record.getMessage()
        if cycle < PARENT_GUARD_SKIP_ESCALATION_CYCLES:
            assert record.levelno == logging.WARNING
            assert f"({cycle} consecutive cycle(s))" in record.getMessage()
        else:
            assert record.levelno == logging.ERROR
            assert f"({cycle} consecutive cycles)" in record.getMessage()
            assert "not being pruned" in record.getMessage()
