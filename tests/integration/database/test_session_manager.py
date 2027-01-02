"""Integration tests for SessionManager."""

import sqlite3
import time
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.core.database.service import DatabaseService
from hassette.core.database.session_manager import SessionManager


@pytest.fixture
async def db_service(db_hassette: MagicMock) -> AsyncIterator[DatabaseService]:
    """Provide an initialized DatabaseService for session tests."""
    service = DatabaseService(db_hassette, parent=None)
    await service.on_initialize()
    try:
        yield service
    finally:
        await service.on_shutdown()


@pytest.fixture
def session_manager(db_hassette: MagicMock, db_service: DatabaseService) -> SessionManager:
    """Create a SessionManager wired to the test DatabaseService."""
    return SessionManager(db_hassette, database_service=db_service, parent=None)


async def test_session_manager_creates_session(session_manager: SessionManager, db_service: DatabaseService) -> None:
    """create_session inserts a 'running' session row and sets session_id."""
    await session_manager.create_session()

    session_id = session_manager.session_id
    assert isinstance(session_id, int)
    assert session_id > 0

    cursor = await db_service.db.execute("SELECT status, stopped_at FROM sessions WHERE id = ?", (session_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "running"
    assert row[1] is None  # stopped_at is NULL while running


async def test_started_at_is_the_time_on_the_session_row(
    session_manager: SessionManager, db_service: DatabaseService
) -> None:
    """A range that begins at started_at includes the session's own row, so the two must be the same number."""
    assert session_manager.started_at is None

    await session_manager.create_session()

    cursor = await db_service.db.execute("SELECT started_at FROM sessions WHERE id = ?", (session_manager.session_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert session_manager.started_at == row[0]


async def test_session_manager_marks_orphaned_sessions(
    session_manager: SessionManager, db_service: DatabaseService
) -> None:
    """mark_orphaned_sessions marks stuck 'running' sessions as 'unknown'."""
    db = db_service.db

    # Insert a fake 'running' session to simulate an orphan
    heartbeat_ts = time.time() - 600
    await db.execute(
        "INSERT INTO sessions (started_at, last_heartbeat_at, status) VALUES (?, ?, 'running')",
        (heartbeat_ts - 100, heartbeat_ts),
    )
    await db.commit()

    cursor = await db.execute("SELECT id FROM sessions WHERE status = 'running'")
    row = await cursor.fetchone()
    assert row is not None
    orphan_id = row[0]

    await session_manager.mark_orphaned_sessions()

    cursor = await db.execute("SELECT status, stopped_at FROM sessions WHERE id = ?", (orphan_id,))
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "unknown"
    assert row[1] == pytest.approx(heartbeat_ts, abs=1)


async def test_session_manager_finalizes_session(session_manager: SessionManager, db_service: DatabaseService) -> None:
    """finalize_session writes 'success' status and stopped_at when no crash occurred."""
    await session_manager.create_session()
    session_id = session_manager.session_id
    db_path = db_service._db_path

    await session_manager.finalize_session()

    # Read via direct connection since the async one may still be open
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT status, stopped_at FROM sessions WHERE id = ?", (session_id,)).fetchone()
        assert row is not None
        assert row[0] == "success"
        assert row[1] is not None
    finally:
        conn.close()


async def test_finalize_session_records_fatal_reason(
    session_manager: SessionManager, db_service: DatabaseService, db_hassette: MagicMock
) -> None:
    """A fatal shutdown finalizes the session as 'failure' with the fatal reason as its error message."""
    await session_manager.create_session()
    session_id = session_manager.session_id
    db_hassette.fatal_shutdown_reason = "service 'BusService' crashed: RuntimeError"

    await session_manager.finalize_session()

    conn = sqlite3.connect(db_service._db_path)
    try:
        row = conn.execute(
            "SELECT status, stopped_at, error_message, error_type FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] == "failure"
    assert row[1] is not None
    assert row[2] == "service 'BusService' crashed: RuntimeError"
    assert row[3] is None, "only the fatal reason is recorded; the traceback stays in the log"


async def test_session_id_raises_before_create(session_manager: SessionManager) -> None:
    """session_id raises RuntimeError if accessed before create_session()."""
    with pytest.raises(RuntimeError, match="Session ID is not initialized"):
        _ = session_manager.session_id


async def test_mark_orphaned_sessions_no_orphans(session_manager: SessionManager, db_service: DatabaseService) -> None:
    """mark_orphaned_sessions is a no-op when no sessions are in 'running' status."""
    await session_manager.mark_orphaned_sessions()

    cursor = await db_service.db.execute("SELECT count(*) FROM sessions WHERE status = 'unknown'")
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0


async def test_finalize_session_no_session(session_manager: SessionManager) -> None:
    """finalize_session returns early when no session has been created."""
    # Should not raise — early return
    await session_manager.finalize_session()


async def test_finalize_session_db_not_initialized(db_hassette: MagicMock) -> None:
    """finalize_session returns early when database is not initialized."""
    db_service_mock = MagicMock()
    db_service_mock.is_db_ready = False

    sm = SessionManager(db_hassette, database_service=db_service_mock, parent=None)
    sm._session_id = 1  # pretend a session was created

    # Should not raise — logs warning and returns
    await sm.finalize_session()


async def test_finalize_session_db_error(session_manager: SessionManager, db_service: DatabaseService) -> None:
    """A failed finalize UPDATE reaches the caller; ``Hassette._finalize_session`` is what logs it."""
    await session_manager.create_session()

    # Patch execute to raise on the finalize UPDATE
    db_service.db.execute = AsyncMock(side_effect=sqlite3.OperationalError("disk I/O error"))

    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        await session_manager.finalize_session()


async def test_mark_orphaned_sessions_backfills_crashed_session(
    session_manager: SessionManager, db_service: DatabaseService
) -> None:
    """A session with status='failure' and stopped_at NULL gets stopped_at backfilled but keeps its status.

    Reproduces the bug where a service crash set status='failure' but the process died before
    finalize_session() could set stopped_at. The old orphan-marking query only matched
    status='running', so these rows stayed with stopped_at NULL forever, and retention never
    deletes a session without it.
    """
    db = db_service.db

    # Insert a crashed session: status='failure', stopped_at NULL (simulates crash then kill)
    heartbeat_ts = time.time() - 600
    await db.execute(
        """
        INSERT INTO sessions (started_at, last_heartbeat_at, status, error_type, error_message)
        VALUES (?, ?, 'failure', 'ConnectionError', 'lost connection')
        """,
        (heartbeat_ts - 100, heartbeat_ts),
    )
    await db.commit()

    cursor = await db.execute("SELECT id FROM sessions WHERE status = 'failure'")
    row = await cursor.fetchone()
    assert row is not None
    crashed_session_id = row[0]

    await session_manager.mark_orphaned_sessions()

    cursor = await db.execute(
        "SELECT status, stopped_at, error_type, error_message FROM sessions WHERE id = ?",
        (crashed_session_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "failure", "status must stay 'failure', not be overwritten to 'unknown'"
    assert row[1] == pytest.approx(heartbeat_ts, abs=1), "stopped_at must be backfilled from last_heartbeat_at"
    assert row[2] == "ConnectionError", "error_type must be preserved"
    assert row[3] == "lost connection", "error_message must be preserved"
