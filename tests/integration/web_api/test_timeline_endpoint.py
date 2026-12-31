"""Integration tests for GET /api/timeline and /api/timeline/counts: the parameters and the response envelope."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import TimelineLoss

from hassette.exceptions import DatabaseUnavailableError, InvalidTimelineCursorError

from .conftest import get_json, telemetry_error

if TYPE_CHECKING:
    from httpx2 import AsyncClient

PATH = "/api/timeline"
COUNTS_PATH = "/api/timeline/counts"


@pytest.fixture
def telemetry(mock_hassette: MagicMock) -> MagicMock:
    mock_hassette.state_proxy.states = {
        "light.kitchen": {"entity_id": "light.kitchen", "attributes": {"friendly_name": "Ceiling Lamp"}}
    }
    service = mock_hassette.database_query_service
    service.get_timeline_losses = AsyncMock(return_value=[TimelineLoss(name="Runs not saved", count=2)])
    service.get_removed_before = AsyncMock(return_value=50.0)
    service.get_timeline = AsyncMock(return_value=([], "next"))
    service.get_timeline_counts = AsyncMock(return_value=([], 3))
    return service


async def test_response_carries_the_cursor_losses_and_heartbeat_interval(
    client: "AsyncClient", telemetry: MagicMock, mock_hassette: MagicMock
) -> None:
    mock_hassette.config.database.heartbeat_interval_seconds = 30

    data = await get_json(client, PATH)

    assert data == {
        "entries": [],
        "next_cursor": "next",
        "losses": [{"name": "Runs not saved", "count": 2}],
        "removed_before": 50.0,
        "heartbeat_interval_seconds": 30.0,
    }
    telemetry.get_timeline.assert_awaited_once()


async def test_losses_that_cannot_be_read_are_unknown_and_not_none_lost(
    client: "AsyncClient", telemetry: MagicMock
) -> None:
    telemetry.get_timeline_losses.side_effect = DatabaseUnavailableError("locked")

    data = await get_json(client, f"{PATH}?since=1&until=2")

    assert (data["losses"], data["removed_before"]) == (None, None)
    (filters,) = telemetry.get_timeline_losses.await_args.args
    assert (filters.since, filters.until) == (1.0, 2.0)


async def test_parameters_become_filters(client: "AsyncClient", telemetry: MagicMock) -> None:
    await get_json(
        client,
        f"{PATH}?since=1&until=2&app_key=porch&instance_name=main&include=run&include=app&handler=Porch.a"
        "&show=failed&search=ceiling&routine=false&miss_reason=filter&fold_failures=true&limit=5&cursor=abc",
    )

    filters = telemetry.get_timeline.await_args.args[0]
    assert (filters.since, filters.until, filters.app_key, filters.instance_name) == (1.0, 2.0, "porch", "main")
    assert (list(filters.include), list(filters.handlers), list(filters.show)) == (
        ["run", "app"],
        ["Porch.a"],
        ["failed"],
    )
    assert (filters.search, list(filters.named_entities)) == ("ceiling", ["light.kitchen"])
    assert (filters.routine, list(filters.miss_reasons), filters.fold_failures) == (False, ["filter"], True)
    assert telemetry.get_timeline.await_args.kwargs == {"limit": 5, "cursor": "abc"}


@pytest.mark.usefixtures("telemetry")
@pytest.mark.parametrize("query", ["include=nope", "show=nope", "miss_reason=nope", "until=nan", "limit=0"])
async def test_invalid_parameter_is_a_422(client: "AsyncClient", query: str) -> None:
    await get_json(client, f"{PATH}?{query}", expect_status=422)


async def test_bad_cursor_is_a_422(client: "AsyncClient", telemetry: MagicMock) -> None:
    telemetry.get_timeline = AsyncMock(side_effect=InvalidTimelineCursorError("cursor is not one this server issued"))

    data = await get_json(client, f"{PATH}?cursor=x", expect_status=422)

    assert data["code"] == "validation_failed"


async def test_counts(client: "AsyncClient", telemetry: MagicMock) -> None:
    data = await get_json(client, f"{COUNTS_PATH}?app_key=porch")

    assert data == {"handlers": [], "restarts": 3}
    assert telemetry.get_timeline_counts.await_args.args[0].app_key == "porch"


@pytest.mark.parametrize("path", [PATH, COUNTS_PATH])
async def test_unavailable_database_is_a_503(client: "AsyncClient", telemetry: MagicMock, path: str) -> None:
    telemetry.get_timeline = telemetry_error()
    telemetry.get_timeline_counts = telemetry_error()

    data = await get_json(client, path, expect_status=503)

    assert data["code"] == "database_unavailable"


@pytest.mark.parametrize("path", [PATH, COUNTS_PATH, "/api/bus/listeners"])
async def test_instance_name_requires_an_app(client: "AsyncClient", telemetry: MagicMock, path: str) -> None:
    data = await get_json(client, f"{path}?instance_name=main", expect_status=422)

    assert (data["code"], data["detail"]) == ("validation_failed", "instance_name requires app_key")
    telemetry.get_timeline.assert_not_awaited()
    telemetry.get_timeline_counts.assert_not_awaited()
