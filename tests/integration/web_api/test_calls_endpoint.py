"""Integration tests for GET /api/calls and /api/calls/devices: naming and matching the called targets."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from .conftest import get_json, telemetry_error

if TYPE_CHECKING:
    from httpx2 import AsyncClient

CALLS_PATH = "/api/calls"
DEVICES_PATH = "/api/calls/devices"


def target_row(kind: str, target_id: str, *, call_count: int = 1) -> dict:
    return {"target_kind": kind, "target_id": target_id, "call_count": call_count, "last_called_ts": 100.0}


@pytest.fixture
def telemetry(mock_hassette: MagicMock) -> MagicMock:
    """The query service stub, with three called targets and Home Assistant naming one of them."""
    mock_hassette.state_proxy.states = {
        "light.kitchen": {"entity_id": "light.kitchen", "attributes": {"friendly_name": "Ceiling Lamp"}}
    }
    service = mock_hassette.telemetry_query_service
    service.get_called_targets = AsyncMock(
        return_value=[
            target_row("entity", "light.kitchen", call_count=7),
            target_row("entity", "light.stair_ceiling"),
            target_row("area", "living_room"),
        ]
    )
    service.get_calls_by_target = AsyncMock(return_value=([], 8))
    return service


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("ceiling lamp", ["light.kitchen"]),
        ("KITCH", ["light.kitchen"]),
        ("ceiling", ["light.kitchen", "light.stair_ceiling"]),
        ("stair ceiling", ["light.stair_ceiling"]),
        ("living room", ["living_room"]),
        ("garage", []),
    ],
    ids=["friendly-name", "entity-id", "either", "underscore-as-space", "area-id", "nothing"],
)
@pytest.mark.usefixtures("telemetry")
async def test_search_matches_name_or_id(client: "AsyncClient", search: str, expected: list[str]) -> None:
    data = await get_json(client, f"{DEVICES_PATH}?search={search}")

    assert [device["id"] for device in data] == expected


async def test_devices_carry_names_and_counts(client: "AsyncClient", telemetry: MagicMock) -> None:
    data = await get_json(client, f"{DEVICES_PATH}?since=50")

    assert data[0] == {
        "kind": "entity",
        "id": "light.kitchen",
        "name": "Ceiling Lamp",
        "call_count": 7,
        "last_called_ts": 100.0,
    }
    assert [device["name"] for device in data[1:]] == [None, None]
    telemetry.get_called_targets.assert_awaited_once_with(since=50.0)


async def test_calls_are_fetched_for_the_matching_devices(client: "AsyncClient", telemetry: MagicMock) -> None:
    data = await get_json(client, f"{CALLS_PATH}?search=ceiling&since=50&limit=5")

    assert data["total"] == 8
    assert [device["id"] for device in data["devices"]] == ["light.kitchen", "light.stair_ceiling"]
    telemetry.get_calls_by_target.assert_awaited_once_with(
        [("entity", "light.kitchen"), ("entity", "light.stair_ceiling")], since=50.0, limit=5
    )


async def test_entity_id_is_exact(client: "AsyncClient", telemetry: MagicMock) -> None:
    await get_json(client, f"{CALLS_PATH}?entity_id=light.kitchen")

    assert telemetry.get_calls_by_target.await_args.args == ([("entity", "light.kitchen")],)


@pytest.mark.parametrize("path", [CALLS_PATH, DEVICES_PATH])
async def test_unavailable_database_is_a_503(client: "AsyncClient", telemetry: MagicMock, path: str) -> None:
    telemetry.get_called_targets = telemetry_error()

    data = await get_json(client, path, expect_status=503)

    assert data["code"] == "telemetry_unavailable"
