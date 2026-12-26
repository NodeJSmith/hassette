"""Shared fixtures for telemetry integration tests."""

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hassette.core.database.telemetry.query_service import TelemetryQueryService
from tests.support.factories import make_query_service
from tests.support.helpers import (
    DB_HASSETTE_DATABASE_MAX_SIZE_MB,
    DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS,
    DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX,
)
from tests.support.mock_hassette import make_mock_hassette

from .helpers import DbFixture, open_db_with_session


@pytest.fixture
def db_hassette(premigrated_db_path: Path) -> MagicMock:
    """Variant of integration/conftest.db_hassette with web_api enabled for telemetry query tests."""
    return make_mock_hassette(
        data_dir=premigrated_db_path.parent,
        set_ready=False,
        database={
            "telemetry_write_queue_max": DB_HASSETTE_TELEMETRY_WRITE_QUEUE_MAX,
            "max_size_mb": DB_HASSETTE_DATABASE_MAX_SIZE_MB,
        },
        lifecycle={"shutdown_timeout_seconds": DB_HASSETTE_SHUTDOWN_TIMEOUT_SECONDS},
        web_api={"run": True},
    )


@pytest.fixture
async def db(db_hassette: MagicMock) -> AsyncIterator[DbFixture]:
    """Initialize a DatabaseService with a seeded session row.

    Yields:
        Tuple of (DatabaseService instance, session_id).
    """
    db_service, session_id = await open_db_with_session(db_hassette)
    db_hassette.session_id = session_id
    db_hassette.try_session_id.return_value = session_id
    db_hassette.database_service = db_service
    yield db_service, session_id
    await db_service.on_shutdown()


@pytest.fixture
def query_service(db_hassette: MagicMock, db: DbFixture) -> TelemetryQueryService:  # noqa: ARG001
    """A TelemetryQueryService reading the database the ``db`` fixture opened."""
    return make_query_service(db_hassette)
