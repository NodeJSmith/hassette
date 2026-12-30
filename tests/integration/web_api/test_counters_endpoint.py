"""``GET /api/diagnostics/counters``."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

from hassette_wire import CounterSlice

from hassette.pipeline_counters import PipelineCounter
from tests.integration.web_api.conftest import get_json

if TYPE_CHECKING:
    from httpx import AsyncClient

PATH = "/api/diagnostics/counters"
SHOWN = [c.id for c in PipelineCounter if c.description is not None]


def slice_row(counter: PipelineCounter, count: int) -> CounterSlice:
    return CounterSlice(counter=counter.id, session_id=1, slice_start=0.0, count=count, first_ts=1.0, last_ts=2.0)


async def test_lists_every_shown_counter_with_its_total(client: "AsyncClient", mock_hassette: MagicMock) -> None:
    rows = [
        slice_row(PipelineCounter.LOG_QUEUE_OVERFLOW, 2),
        slice_row(PipelineCounter.LOG_QUEUE_OVERFLOW, 3),
        slice_row(PipelineCounter.EXECUTION_FILTER_FRAMEWORK_SAMPLED, 9),
    ]
    mock_hassette.telemetry_query_service.get_counter_slices = AsyncMock(return_value=rows)

    data = await get_json(client, f"{PATH}?since=1&until=5")

    totals = {item["counter"]: item["count"] for item in data["counters"]}
    assert list(totals) == SHOWN
    assert totals["log_queue_overflow"] == 5
    assert sum(totals.values()) == 5
    assert [row["count"] for row in data["slices"]] == [2, 3]
    mock_hassette.telemetry_query_service.get_counter_slices.assert_awaited_once_with(
        since=1.0, until=5.0, session_id=None
    )


async def test_current_session_asks_for_that_session(client: "AsyncClient", mock_hassette: MagicMock) -> None:
    mock_hassette.try_session_id.return_value = 7

    await get_json(client, f"{PATH}?current_session=true")

    mock_hassette.telemetry_query_service.get_counter_slices.assert_awaited_once_with(
        since=None, until=None, session_id=7
    )


async def test_current_session_before_there_is_one_reads_nothing(
    client: "AsyncClient", mock_hassette: MagicMock
) -> None:
    mock_hassette.try_session_id.return_value = None

    data = await get_json(client, f"{PATH}?current_session=true")

    assert data["slices"] == []
    mock_hassette.telemetry_query_service.get_counter_slices.assert_not_awaited()
