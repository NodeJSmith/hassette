"""Integration tests for GET /api/diagnostics/history: the range it reads and the response envelope."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from .conftest import get_json, telemetry_error

if TYPE_CHECKING:
    from httpx2 import AsyncClient

PATH = "/api/diagnostics/history"


@pytest.fixture
def telemetry(mock_hassette: MagicMock) -> MagicMock:
    service = mock_hassette.telemetry_query_service
    service.get_freezes = AsyncMock(return_value=([], 7))
    service.get_restarts = AsyncMock(return_value=[])
    service.get_connection_outages = AsyncMock(return_value=[])
    service.get_service_failures = AsyncMock(return_value=[])
    return service


async def test_every_part_reads_the_requested_range(client: "AsyncClient", telemetry: MagicMock) -> None:
    data = await get_json(client, f"{PATH}?since=1&until=2")

    assert data == {"restarts": [], "outages": [], "service_failures": [], "freezes": [], "freeze_count": 7}
    for read in ("get_freezes", "get_restarts", "get_connection_outages", "get_service_failures"):
        getattr(telemetry, read).assert_awaited_once_with(since=1.0, until=2.0)


async def test_unavailable_database_is_a_503(client: "AsyncClient", telemetry: MagicMock) -> None:
    telemetry.get_freezes = telemetry_error()

    data = await get_json(client, PATH, expect_status=503)

    assert data["code"] == "telemetry_unavailable"
