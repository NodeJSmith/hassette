"""The offline Home Assistant transport a bare ``HassetteHarness`` runs on: reads answer empty, writes raise.

Framework services under the harness reach Home Assistant through the root ``Api``. Its websocket and REST doubles
answer reads with empty results and refuse every write with ``OfflineHomeAssistantError``, so a service that writes
fails the test instead of the write being swallowed.
"""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hassette.exceptions import EntityNotFoundError
from hassette.testing import HassetteHarness, make_test_config
from hassette.testing._harness_resources import OfflineHomeAssistantError


@pytest.fixture
async def started(tmp_path: Path):
    async with HassetteHarness(make_test_config(data_dir=tmp_path)) as harness:
        yield harness


async def test_websocket_read_returns_an_empty_result(started: HassetteHarness) -> None:
    assert await started.api.ws_send_and_wait(type="get_states") == []
    assert await started.api.ws_send_and_wait(type="get_config") == {}


async def test_websocket_write_raises(started: HassetteHarness) -> None:
    with pytest.raises(OfflineHomeAssistantError, match="call_service"):
        await started.api.ws_send_and_wait(type="call_service")


async def test_websocket_fire_and_forget_write_raises(started: HassetteHarness) -> None:
    with pytest.raises(OfflineHomeAssistantError, match="fire_event"):
        await started.api.ws_send_json(type="fire_event")


async def test_websocket_tracked_write_raises(started: HassetteHarness) -> None:
    with pytest.raises(OfflineHomeAssistantError, match="fire_event"):
        await started.hassette.api_service.ws_conn.send_fire_and_forget(Mock(), type="fire_event")


async def test_rest_write_raises(started: HassetteHarness) -> None:
    with pytest.raises(OfflineHomeAssistantError, match="REST POST"):
        await started.api.rest_request("POST", "services/light/turn_on")


async def test_rest_read_of_a_list_path_returns_an_empty_list(started: HassetteHarness) -> None:
    response = await started.api.rest_request("GET", "logbook")

    assert response.status == 200
    assert await response.json() == []
    assert await response.text() == ""
    response.release()


async def test_rest_read_of_another_path_returns_an_empty_object(started: HassetteHarness) -> None:
    response = await started.api.rest_request("GET", "config")

    assert await response.json() == {}


async def test_rest_read_of_one_entity_state_raises_entity_not_found(started: HassetteHarness) -> None:
    with pytest.raises(EntityNotFoundError):
        await started.api.rest_request("GET", "states/light.kitchen")


async def test_history_read_returns_an_empty_list(started: HassetteHarness) -> None:
    assert await started.hassette.api_service.get_history_raw("light.kitchen", "2026-01-01") == []
