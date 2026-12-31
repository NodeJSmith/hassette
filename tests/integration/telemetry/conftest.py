"""Shared fixtures for telemetry integration tests."""

from collections.abc import AsyncIterator
from unittest.mock import MagicMock

import pytest

from hassette.core.database.telemetry.query_service import TelemetryQueryService
from tests.support.factories import make_query_service

from .helpers import DbFixture, open_db_with_session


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
