"""DatabaseService fixtures for tests/unit/core/.

Not re-exported from ``conftest.py`` like this directory's other ``_fixtures_*.py`` modules --
``conftest.py`` already re-exports a differently-configured ``mock_hassette`` fixture from
``_fixtures_app_lifecycle.py`` (sealed=False, dev_mode=True, no database/lifecycle overrides),
and importing a second fixture under the same name into that flat namespace would silently
shadow it for the rest of the directory. Consumers import directly from this module instead:
``test_database_service.py``, ``test_database_service_toctou_regression.py``,
``test_database_heartbeat_progress.py`` and ``test_database_storage_error_handlers.py``.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from hassette.core.database.service import DatabaseService
from tests.support.helpers import DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS, DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX
from tests.support.mock_hassette import make_mock_hassette


@pytest.fixture
def mock_hassette(tmp_path: Path) -> MagicMock:
    """Create a mock Hassette with database config defaults and a current session."""
    hassette = make_mock_hassette(
        data_dir=tmp_path,
        set_ready=False,
        database={"telemetry_write_queue_max": DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX},
        lifecycle={"shutdown_timeout_seconds": DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS},
    )
    hassette.session_id = 1
    hassette.try_session_id.return_value = 1
    return hassette


@pytest.fixture
def service(mock_hassette: MagicMock) -> DatabaseService:
    """Create a DatabaseService instance."""
    return DatabaseService(mock_hassette, parent=None)


@pytest.fixture
async def initialized_service_with_worker(service: DatabaseService) -> AsyncIterator[DatabaseService]:
    """Initialize DatabaseService with the worker running; cancel worker in cleanup.

    Does NOT call on_shutdown — leaves worker task and connection management to the test.
    """
    # Every query reads as an empty database (each PRAGMA returns 0, each DELETE removes 0 rows), so
    # the startup cleanup catch-up in on_initialize() runs for real and finds nothing to do.
    cursor = AsyncMock()
    cursor.fetchone = AsyncMock(return_value=(0,))
    cursor.rowcount = 0
    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock(return_value=cursor)
    mock_conn.commit = AsyncMock()
    mock_conn.close = AsyncMock()
    # stop() is aiosqlite's *synchronous* counterpart to close() (see stop_connection_sync()) --
    # an unconfigured attribute on an AsyncMock defaults to AsyncMock too, which would return an
    # unawaited coroutine here and fail the suite via PytestUnraisableExceptionWarning. Same
    # reasoning applies to `_thread`: stop_connection_sync() checks `thread.is_alive()` and would
    # otherwise get an unawaited coroutine back instead of a real bool.
    mock_conn.stop = MagicMock()
    mock_conn._thread = None

    async def fake_connect(*_args: object, **_kwargs: object) -> AsyncMock:
        return mock_conn

    with (
        patch.object(service, "run_migrations"),
        patch("hassette.core.database.service.connect_daemon", side_effect=fake_connect),
    ):
        await service.on_initialize()
    try:
        yield service
    finally:
        if service.write_queue.worker is not None and not service.write_queue.worker.done():
            service.write_queue.worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await service.write_queue.worker


async def join_write_queue(service: DatabaseService) -> None:
    """Wait until every job already on ``service``'s write queue has run."""
    assert service.write_queue.queue is not None
    await service.write_queue.queue.join()
