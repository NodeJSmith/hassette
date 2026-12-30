"""Saving the pipeline counters' time slices and reading them back."""

import sqlite3
from collections.abc import AsyncIterator
from unittest.mock import MagicMock

import pytest

from hassette.core.database.service import DatabaseService
from hassette.core.database.session_manager import SessionManager
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.pipeline_counters import PipelineCounter

COUNTER = PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW


@pytest.fixture
async def db_service(db_hassette: MagicMock) -> AsyncIterator[DatabaseService]:
    service = DatabaseService(db_hassette, parent=None)
    await service.on_initialize()
    try:
        yield service
    finally:
        await service.on_shutdown()


@pytest.fixture
async def session_manager(db_hassette: MagicMock, db_service: DatabaseService) -> SessionManager:
    manager = SessionManager(db_hassette, database_service=db_service, parent=None)
    await manager.create_session()
    return manager


def stored_counts(db_service: DatabaseService) -> list[tuple[str, int]]:
    conn = sqlite3.connect(db_service._db_path)
    try:
        return conn.execute("SELECT counter, count FROM counter_slices ORDER BY counter").fetchall()
    finally:
        conn.close()


async def test_nothing_counted_writes_nothing(session_manager: SessionManager, db_service: DatabaseService) -> None:
    await session_manager.save_counters()

    assert stored_counts(db_service) == []


async def test_later_saves_add_to_the_slice(
    db_hassette: MagicMock, session_manager: SessionManager, db_service: DatabaseService
) -> None:
    for count in (2, 3):
        db_hassette.pipeline_counters.increment(COUNTER, count)
        await session_manager.save_counters()

    assert sum(count for _, count in stored_counts(db_service)) == 5
    assert db_hassette.pipeline_counters.unsaved() == []


async def test_a_failed_save_is_retried(
    db_hassette: MagicMock, session_manager: SessionManager, db_service: DatabaseService
) -> None:
    db_hassette.pipeline_counters.increment(COUNTER, 4)
    await db_service.db.execute("ALTER TABLE counter_slices RENAME TO counter_slices_away")
    await db_service.db.commit()

    await session_manager.save_counters()

    assert [s.count for s in db_hassette.pipeline_counters.unsaved()] == [4]
    await db_service.db.execute("ALTER TABLE counter_slices_away RENAME TO counter_slices")
    await db_service.db.commit()
    await session_manager.save_counters()
    assert stored_counts(db_service) == [(COUNTER.id, 4)]


async def test_finalizing_the_session_saves_what_is_left(
    db_hassette: MagicMock, session_manager: SessionManager, db_service: DatabaseService
) -> None:
    db_hassette.pipeline_counters.increment(COUNTER)

    await session_manager.finalize_session()

    assert stored_counts(db_service) == [(COUNTER.id, 1)]


async def test_query_filters_by_range_and_session(
    db_hassette: MagicMock, session_manager: SessionManager, db_service: DatabaseService
) -> None:
    db_hassette.pipeline_counters.increment(COUNTER)
    await session_manager.save_counters()
    telemetry = TelemetryQueryService(db_hassette, parent=None)
    db_hassette.database_service = db_service
    await telemetry.on_initialize()

    (row,) = await telemetry.get_counter_slices()

    assert row.session_id == session_manager.session_id
    assert await telemetry.get_counter_slices(since=row.last_ts, until=row.first_ts) == [row]
    assert await telemetry.get_counter_slices(since=row.last_ts + 1) == []
    assert await telemetry.get_counter_slices(until=row.first_ts - 1) == []
    assert await telemetry.get_counter_slices(session_id=row.session_id + 1) == []
