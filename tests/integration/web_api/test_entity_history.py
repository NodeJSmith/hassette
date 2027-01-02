"""Integration tests for GET /api/entities/{entity_id}/history."""

import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from whenever import Instant

from hassette.exceptions import (
    CommandNotSentError,
    EntityNotFoundError,
    HttpRequestError,
    ResponseTimeoutError,
)
from hassette.models.history import HistoryEntry

from .conftest import get_json

if TYPE_CHECKING:
    from httpx2 import AsyncClient

PATH = "/api/entities/light.kitchen/history"


def history_entry(state: str, at: float) -> HistoryEntry:
    changed = Instant.from_timestamp(at)
    return HistoryEntry(
        entity_id="light.kitchen", state=state, attributes={}, last_changed=changed, last_updated=changed
    )


@pytest.fixture
def get_history(mock_hassette: MagicMock) -> AsyncMock:
    mock_hassette.api.get_history = AsyncMock(return_value=[history_entry("off", 940), history_entry("on", 1003.25)])
    return mock_hassette.api.get_history


async def test_returns_the_states_around_the_moment(client: "AsyncClient", get_history: AsyncMock) -> None:
    data = await get_json(client, f"{PATH}?around=1000&window=60")

    assert data == {
        "entity_id": "light.kitchen",
        "start_ts": 940,
        "end_ts": 1060,
        "states": [{"state": "off", "changed_ts": 940}, {"state": "on", "changed_ts": 1003.25}],
    }
    assert get_history.await_args is not None
    assert get_history.await_args.kwargs["start_time"].timestamp() == 940
    assert get_history.await_args.kwargs["end_time"].timestamp() == 1060


async def test_nothing_kept_for_the_time_is_an_empty_list(client: "AsyncClient", get_history: AsyncMock) -> None:
    get_history.return_value = []

    data = await get_json(client, f"{PATH}?around=1000")

    assert data["states"] == []


@pytest.mark.parametrize(
    "error",
    [
        CommandNotSentError("not connected"),
        ResponseTimeoutError("too slow"),
        TimeoutError(),
        HttpRequestError(502, "Bad Gateway", method="GET", url="history"),
        EntityNotFoundError("no history API"),
        aiohttp.ClientPayloadError("cut off"),
        json.JSONDecodeError("bad body", "{", 1),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_an_unreadable_history_is_reported(
    client: "AsyncClient", get_history: AsyncMock, error: Exception
) -> None:
    get_history.side_effect = error

    data = await get_json(client, f"{PATH}?around=1000", expect_status=503)

    assert data["code"] == "home_assistant_unavailable"


@pytest.mark.parametrize(
    "url",
    [
        "/api/entities/light.kitchen,light.hall/history?around=1000",
        f"{PATH}",
        f"{PATH}?around=1000&window=0",
        f"{PATH}?around=1000&window=90000",
        f"{PATH}?around=1e20",
    ],
)
async def test_bad_requests_are_rejected(client: "AsyncClient", get_history: AsyncMock, url: str) -> None:
    await get_json(client, url, expect_status=422)

    get_history.assert_not_awaited()
