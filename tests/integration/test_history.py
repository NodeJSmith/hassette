import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from whenever import PlainDateTime

from hassette.api import Api
from hassette.api.entity_data import fetch_history
from hassette.testing._server import SimpleTestServer

TEST_DATA_PATH = Path.cwd().joinpath("tests", "data", "api_responses")

history_raw = json.loads((TEST_DATA_PATH / "full_history.json").read_text())
history_minimal_raw = json.loads((TEST_DATA_PATH / "minimal_history.json").read_text())

light_entryway_raw_history = history_raw[0]
light_entryway_minimal_history = history_minimal_raw[0]


START = PlainDateTime(2025, 6, 30, 0, 0, 0)
END = PlainDateTime(2025, 6, 30, 23, 59, 59)


def make_history_path(
    entity_ids: Iterable[str],
    start: PlainDateTime,
    end: PlainDateTime,
    *,
    minimal: bool = False,
) -> tuple[str, str]:
    ids = ",".join(entity_ids)
    path = f"/api/history/period/{start.format_iso()}"
    qs = f"filter_entity_id={ids}&end_time={end.format_iso()}"
    if minimal:
        qs += "&minimal_response=true"
    return path, qs


async def test_get_histories(hassette_with_mock_api: tuple[Api, SimpleTestServer]) -> None:
    """get_histories fetches each entity and returns a mapping."""
    api_client, mock_server = hassette_with_mock_api

    # Expect one GET to the combined history endpoint for two entities
    path, qs = make_history_path(["light.entryway", "light.office"], START, END, minimal=False)
    mock_server.expect("GET", path, qs, json=history_raw, status=200)

    history_by_entity = await api_client.get_histories(
        entity_ids=["light.entryway", "light.office"],
        start_time=START,
        end_time=END,
        minimal_response=False,
    )

    assert isinstance(history_by_entity, dict), "Expected history to be a dict"
    assert "light.entryway" in history_by_entity, "Expected light.entryway in history"
    assert "light.office" in history_by_entity, "Expected light.office in history"


async def test_history_is_normalized(hassette_with_mock_api: tuple[Api, SimpleTestServer]):
    """Minimal and full history variants normalise to the same result."""
    api_client, mock_server = hassette_with_mock_api

    path, qs = make_history_path(["light.entryway"], START, END, minimal=False)
    mock_server.expect("GET", path, qs, json=history_raw[0])
    path_minimal, qs_minimal = make_history_path(["light.entryway"], START, END, minimal=True)
    mock_server.expect("GET", path_minimal, qs_minimal, json=history_minimal_raw[0])

    full_history = await api_client.get_history("light.entryway", START, END, minimal_response=False)
    minimal_history = await api_client.get_history("light.entryway", START, END, minimal_response=True)

    assert minimal_history, "Minimal history should not be empty"
    assert full_history, "Normal history should not be empty"
    assert minimal_history == full_history, "Minimal and normal history should be equal after normalization"


async def test_minimal_history_differs_if_not_normalized(hassette_with_mock_api: tuple[Api, SimpleTestServer]) -> None:
    """Without normalization, minimal and full history responses differ."""
    api_client, mock_server = hassette_with_mock_api

    # Expect the non-minimal and minimal variants for a single entity
    path1, qs1 = make_history_path(["light.entryway"], START, END, minimal=False)
    mock_server.expect("GET", path1, qs1, json=light_entryway_raw_history, status=200)

    path2, qs2 = make_history_path(["light.entryway"], START, END, minimal=True)
    mock_server.expect("GET", path2, qs2, json=light_entryway_minimal_history, status=200)

    # Patched to pass the payload through, so the two reads differ only by what Home Assistant sent.
    with patch("hassette.api.entity_data.normalize_history", side_effect=lambda entries: entries):
        full, minimal = [
            await fetch_history(
                api_client,
                entity_id="light.entryway",
                start_time=START,
                end_time=END,
                significant_changes_only=False,
                minimal_response=minimal_response,
                no_attributes=False,
            )
            for minimal_response in (False, True)
        ]

    assert minimal, "Minimal history should not be empty"
    assert full, "Normal history should not be empty"
    assert minimal != full, "Minimal and normal history responses should differ"


@pytest.mark.parametrize(
    ("options", "expected_flag"),
    [
        pytest.param({}, "", id="omitted"),
        pytest.param({"significant_changes_only": True}, "", id="true"),
        pytest.param({"significant_changes_only": False}, "&significant_changes_only=0", id="false"),
    ],
)
async def test_significant_changes_only_query(
    hassette_with_mock_api: tuple[Api, SimpleTestServer], options: dict[str, Any], expected_flag: str
) -> None:
    """Both history reads send ``significant_changes_only=0`` for False, and leave the option out otherwise."""
    api_client, mock_server = hassette_with_mock_api
    path, qs = make_history_path(["light.entryway"], START, END)
    for _ in range(2):
        mock_server.expect("GET", path, qs + expected_flag, json=[light_entryway_raw_history])

    history = await api_client.get_history("light.entryway", START, END, **options)
    histories = await api_client.get_histories(["light.entryway"], START, END, **options)

    assert history, "The mock server should have matched the get_history query"
    assert histories == {"light.entryway": history}
