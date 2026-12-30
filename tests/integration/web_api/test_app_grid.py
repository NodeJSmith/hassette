"""Integration tests for the ``GET /api/telemetry/app-grid`` endpoint."""

import asyncio
import logging
import time
from dataclasses import fields
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from hassette_wire import (
    AppActivity,
    AppRun,
    AppRunResult,
    HandlerRef,
    LastError,
    LastErrorResult,
    RefusedCall,
    RefusedCalls,
)
from httpx2 import ASGITransport, AsyncClient

from hassette.exceptions import TelemetryUnavailableError
from hassette.schemas.summary_models import AppHealthAggregates, AppHealthSummary
from hassette.web.routes.telemetry import GridEnrichments
from tests.support.web_manifest_helpers import make_manifest_db_row
from tests.support.web_telemetry_helpers import make_api_write, make_execution

from .conftest import APP_GRID_PATH, get_json, seed_grid_apps, telemetry_error

GRID_SINCE = 1_700_000_000.0
STALLED_QUERY_SECONDS = 1.0
"""How long a stalled enrichment mock runs before its read timeout fails it. Run one after another,
they take this long times their number, above the three the latency test allows."""
RESPONSE_GUARD_SECONDS = 5
"""Fails a request that would otherwise hang, instead of hanging the test."""
GRID_ENRICHMENT_QUERIES = (
    "get_all_app_summaries",
    "get_per_app_activity_buckets",
    "get_per_app_last_errors",
    "get_blocking_event_counts",
    "get_per_app_newest_runs",
    "get_per_app_last_actions",
    "get_per_app_refused_calls",
)

ROUTE_LOGGER_NAME = "hassette.web.routes.telemetry"
SUMMARY_WARNING_PREFIX = "App grid served without these activity parts: "

# What `seed_grid_enrichments` gives the seeded app, and how each value reads on the wire.
SEEDED_INVOCATIONS = 12
SEEDED_BUCKET = (3, 1)
SEEDED_BUCKET_JSON = {"ok": SEEDED_BUCKET[0], "err": SEEDED_BUCKET[1]}
SEEDED_ERROR_MESSAGE = "boom"
SEEDED_BLOCKING_EVENTS = 9
SEEDED_NEWEST_RUN_ID = "newest"
SEEDED_LAST_ACTION_ID = "acted"
SEEDED_REFUSED_CALLS = 4
SEEDED_HANDLER = HandlerRef(kind="handler", id=3, name="on_door", handler_method="on_door", instance_name="main")
ALL_PARTS_NAMED = ", ".join(AppActivity.model_fields)
SEEDED_PARTS = {
    "stats": SEEDED_INVOCATIONS,
    "activity_buckets": [SEEDED_BUCKET_JSON],
    "last_error": SEEDED_ERROR_MESSAGE,
    "blocking_event_count": SEEDED_BLOCKING_EVENTS,
    "newest_run": SEEDED_NEWEST_RUN_ID,
    "last_action": SEEDED_LAST_ACTION_ID,
    "refused_calls": SEEDED_REFUSED_CALLS,
}
"""The seeded app's parts, reduced to the values the tests compare."""


class TestAppGrid:
    async def test_app_grid_rows_nest_app_and_activity(self, client: AsyncClient, mock_hassette: MagicMock) -> None:
        """The grid spine is DB-sourced; each row is the app summary plus its activity."""
        seed_grid_apps(mock_hassette, "my_app")

        data = await get_json(client, APP_GRID_PATH)

        assert len(data["apps"]) == 1
        entry = data["apps"][0]
        assert set(entry) == {"app", "activity"}
        assert entry["app"]["app_key"] == "my_app"
        assert entry["app"]["class_name"] == "MyApp"
        assert entry["app"]["filename"] == "my_app.py"
        assert entry["app"]["in_current_config"] is True
        assert "recent_invocations_1h" not in entry["app"]
        assert "auto_loaded" not in entry["app"]
        # No summary for the app: zero counts and an all-zero health record with no averages.
        assert entry["activity"]["stats"]["total_invocations"] == 0
        assert entry["activity"]["stats"]["health"] == {
            "error_rate": 0.0,
            "error_rate_class": "good",
            "health_status": "excellent",
            "last_activity_ts": None,
            "handler_avg_duration_ms": None,
            "job_avg_duration_ms": None,
        }

    async def test_app_grid_omits_apps_removed_from_config(self, client: AsyncClient, mock_hassette: MagicMock) -> None:
        """A DB-only app (removed from config, nothing still tracked) is left out of the grid."""
        mock_hassette.telemetry_query_service.get_all_app_manifests = AsyncMock(
            return_value=[make_manifest_db_row(app_key="orphan_app")]
        )

        data = await get_json(client, APP_GRID_PATH)

        assert data["apps"] == []

    async def test_app_grid_carries_blocking_event_counts(self, client: AsyncClient, mock_hassette: MagicMock) -> None:
        """Each entry gets its app's blocking-event count for the requested window; absent apps read 0."""
        seed_grid_apps(mock_hassette, "my_app", "clean_app")
        mock_hassette.telemetry_query_service.get_blocking_event_counts = AsyncMock(
            return_value={"my_app": SEEDED_BLOCKING_EVENTS}
        )

        data = await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")

        counts = {e["app"]["app_key"]: e["activity"]["blocking_event_count"] for e in data["apps"]}
        assert counts == {"my_app": SEEDED_BLOCKING_EVENTS, "clean_app": 0}
        call = mock_hassette.telemetry_query_service.get_blocking_event_counts.call_args
        assert call.kwargs == {"since": pytest.approx(GRID_SINCE)}

    async def test_grid_with_since_computes_every_part_and_echoes_since(
        self, client: AsyncClient, mock_hassette: MagicMock
    ) -> None:
        """With a window, every part is computed; an app with no error in it reads as computed empties."""
        seed_grid_apps(mock_hassette, "my_app", "quiet_app")
        seed_grid_enrichments(mock_hassette, "my_app")

        data = await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")

        assert data["since"] == pytest.approx(GRID_SINCE)
        rows = {e["app"]["app_key"]: e["activity"] for e in data["apps"]}
        assert rows["my_app"]["stats"]["total_invocations"] == SEEDED_INVOCATIONS
        assert rows["my_app"]["activity_buckets"] == [SEEDED_BUCKET_JSON]
        assert rows["my_app"]["last_error"] == {
            "error": {
                "error_message": SEEDED_ERROR_MESSAGE,
                "error_type": "ValueError",
                "ts": pytest.approx(GRID_SINCE + 5),
                "handler": SEEDED_HANDLER.model_dump(),
                "failure_count": 1,
            },
            "failed_instances": ["main"],
            "other_instances": [],
        }
        assert rows["my_app"]["blocking_event_count"] == SEEDED_BLOCKING_EVENTS
        assert rows["my_app"]["newest_run"]["run"]["execution"]["execution_id"] == SEEDED_NEWEST_RUN_ID
        assert rows["my_app"]["last_action"]["run"]["execution"]["execution_id"] == SEEDED_LAST_ACTION_ID
        assert rows["my_app"]["last_action"]["run"]["handler"] == SEEDED_HANDLER.model_dump()
        assert rows["my_app"]["refused_calls"]["count"] == SEEDED_REFUSED_CALLS
        assert rows["my_app"]["refused_calls"]["latest"]["call"]["write_id"] == "write-1"
        # Ran and found nothing for this app: computed empties, never null.
        assert rows["quiet_app"]["stats"]["total_invocations"] == 0
        assert rows["quiet_app"]["activity_buckets"] == []
        assert rows["quiet_app"]["last_error"] == {"error": None, "failed_instances": [], "other_instances": []}
        assert rows["quiet_app"]["blocking_event_count"] == 0
        assert rows["quiet_app"]["newest_run"] == {"run": None, "other_instances": []}
        assert rows["quiet_app"]["last_action"] == {"run": None, "other_instances": []}
        assert rows["quiet_app"]["refused_calls"] == {
            "count": 0,
            "latest": None,
            "instances": [],
            "other_instances": [],
        }
        mock_hassette.telemetry_query_service.get_per_app_refused_calls.assert_awaited_once_with(
            since=pytest.approx(GRID_SINCE)
        )

    async def test_grid_without_since_leaves_windowed_parts_null(
        self, client: AsyncClient, mock_hassette: MagicMock
    ) -> None:
        """since=None means all-time totals: buckets and last error don't run, so they are null."""
        seed_grid_apps(mock_hassette, "my_app")
        seed_grid_enrichments(mock_hassette, "my_app")

        data = await get_json(client, APP_GRID_PATH)

        assert data["since"] is None
        activity = data["apps"][0]["activity"]
        assert activity["activity_buckets"] is None
        assert activity["last_error"] is None
        assert activity["stats"]["total_invocations"] == SEEDED_INVOCATIONS
        assert activity["blocking_event_count"] == SEEDED_BLOCKING_EVENTS
        assert activity["newest_run"]["run"]["execution"]["execution_id"] == SEEDED_NEWEST_RUN_ID
        assert activity["last_action"]["run"]["execution"]["execution_id"] == SEEDED_LAST_ACTION_ID
        assert activity["refused_calls"]["count"] == SEEDED_REFUSED_CALLS
        mock_hassette.telemetry_query_service.get_per_app_refused_calls.assert_awaited_once_with(since=None)
        mock_hassette.telemetry_query_service.get_per_app_activity_buckets.assert_not_called()
        mock_hassette.telemetry_query_service.get_per_app_last_errors.assert_not_called()

    @pytest.mark.parametrize(
        ("query_method", "part"),
        [
            ("get_all_app_summaries", "stats"),
            ("get_per_app_activity_buckets", "activity_buckets"),
            ("get_per_app_last_errors", "last_error"),
            ("get_blocking_event_counts", "blocking_event_count"),
            ("get_per_app_newest_runs", "newest_run"),
            ("get_per_app_last_actions", "last_action"),
            ("get_per_app_refused_calls", "refused_calls"),
        ],
    )
    async def test_a_failed_enrichment_nulls_only_its_part_in_every_row(
        self,
        client: AsyncClient,
        mock_hassette: MagicMock,
        caplog: pytest.LogCaptureFixture,
        query_method: str,
        part: str,
    ) -> None:
        """The failed part is null in every row, the others keep their real values, and the
        route logs one summary warning naming the part (the operator's only aggregate signal).
        """
        seed_grid_apps(mock_hassette, "my_app", "other_app")
        seed_grid_enrichments(mock_hassette, "my_app")
        setattr(mock_hassette.telemetry_query_service, query_method, telemetry_error(f"{query_method} failed"))

        with caplog.at_level(logging.WARNING, logger=ROUTE_LOGGER_NAME):
            data = await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")

        assert all(e["activity"][part] is None for e in data["apps"])
        my_app_activity = next(e["activity"] for e in data["apps"] if e["app"]["app_key"] == "my_app")
        actual_parts = {
            "stats": my_app_activity["stats"] and my_app_activity["stats"]["total_invocations"],
            "activity_buckets": my_app_activity["activity_buckets"],
            "last_error": my_app_activity["last_error"] and my_app_activity["last_error"]["error"]["error_message"],
            "blocking_event_count": my_app_activity["blocking_event_count"],
            "newest_run": my_app_activity["newest_run"]
            and my_app_activity["newest_run"]["run"]["execution"]["execution_id"],
            "last_action": my_app_activity["last_action"]
            and my_app_activity["last_action"]["run"]["execution"]["execution_id"],
            "refused_calls": my_app_activity["refused_calls"] and my_app_activity["refused_calls"]["count"],
        }
        assert actual_parts == {**SEEDED_PARTS, part: None}
        assert grid_summary_warnings(caplog) == [f"{SUMMARY_WARNING_PREFIX}{part}"]
        (record,) = grid_summary_records(caplog)
        assert record.failed_parts == [part]  # pyright: ignore[reportAttributeAccessIssue]
        assert record.since == pytest.approx(GRID_SINCE)  # pyright: ignore[reportAttributeAccessIssue]

    async def test_every_failed_part_is_named_in_one_summary_warning(
        self, client: AsyncClient, mock_hassette: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        seed_grid_apps(mock_hassette, "my_app")
        for method in GRID_ENRICHMENT_QUERIES:
            setattr(mock_hassette.telemetry_query_service, method, telemetry_error(f"{method} failed"))

        with caplog.at_level(logging.WARNING, logger=ROUTE_LOGGER_NAME):
            data = await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")

        assert data["apps"][0]["activity"] == dict.fromkeys(AppActivity.model_fields)
        assert grid_summary_warnings(caplog) == [f"{SUMMARY_WARNING_PREFIX}{ALL_PARTS_NAMED}"]

    async def test_a_fully_successful_grid_logs_no_summary_warning(
        self, client: AsyncClient, mock_hassette: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        seed_grid_apps(mock_hassette, "my_app")

        with caplog.at_level(logging.WARNING, logger=ROUTE_LOGGER_NAME):
            await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")

        assert grid_summary_warnings(caplog) == []

    async def test_stalled_enrichments_answer_within_one_read_timeout(
        self, client: AsyncClient, mock_hassette: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A DB stall after the manifest query costs about one read timeout, not one per enrichment."""
        seed_grid_apps(mock_hassette, "my_app")

        async def stall_past_read_timeout(*_args: object, **_kwargs: object) -> None:
            await asyncio.sleep(STALLED_QUERY_SECONDS)
            raise TelemetryUnavailableError("read timed out")

        for method in GRID_ENRICHMENT_QUERIES:
            setattr(mock_hassette.telemetry_query_service, method, AsyncMock(side_effect=stall_past_read_timeout))

        started = time.monotonic()
        with caplog.at_level(logging.WARNING, logger=ROUTE_LOGGER_NAME):
            data = await get_json(client, f"{APP_GRID_PATH}?since={GRID_SINCE}")
        elapsed = time.monotonic() - started

        assert elapsed < STALLED_QUERY_SECONDS * 3
        assert set(data["apps"][0]["activity"].values()) == {None}
        assert grid_summary_warnings(caplog) == [f"{SUMMARY_WARNING_PREFIX}{ALL_PARTS_NAMED}"]

    async def test_a_non_telemetry_error_returns_500_with_no_enrichment_left_running(
        self, app: FastAPI, mock_hassette: MagicMock
    ) -> None:
        """A bug in one enrichment is a 500, and the response waits for the siblings it started with."""
        seed_grid_apps(mock_hassette, "my_app")
        seed_grid_enrichments(mock_hassette, "my_app")
        sibling_started = asyncio.Event()
        sibling_finished = asyncio.Event()

        async def fail_once_sibling_started(*_args: object, **_kwargs: object) -> None:
            await sibling_started.wait()
            raise RuntimeError("enrichment bug")

        async def slow_sibling(*_args: object, **_kwargs: object) -> dict[str, int]:
            sibling_started.set()
            await asyncio.sleep(0.05)
            sibling_finished.set()
            return {}

        ts = mock_hassette.telemetry_query_service
        ts.get_all_app_summaries = AsyncMock(side_effect=fail_once_sibling_started)
        ts.get_blocking_event_counts = AsyncMock(side_effect=slow_sibling)

        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as raw_client:
            async with asyncio.timeout(RESPONSE_GUARD_SECONDS):
                response = await raw_client.get(f"{APP_GRID_PATH}?since={GRID_SINCE}")

        assert response.status_code == 500
        assert sibling_finished.is_set()

    @pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
    @pytest.mark.parametrize("path", [APP_GRID_PATH, "/api/logs/recent"])
    async def test_non_finite_since_is_rejected(self, client: AsyncClient, path: str, value: str) -> None:
        """A non-finite since would echo as null (all-time) while the windowed queries ran."""
        response = await client.get(f"{path}?since={value}")
        assert response.status_code == 422


def test_grid_enrichments_has_one_field_per_activity_part() -> None:
    """The route names failed parts from these fields, so a new AppActivity part can't skip the warning."""
    assert [f.name for f in fields(GridEnrichments)] == list(AppActivity.model_fields)


def seed_grid_enrichments(mock_hassette: MagicMock, app_key: str) -> None:
    """Give ``app_key`` real, non-zero results from every grid enrichment query."""
    ts = mock_hassette.telemetry_query_service
    aggregates = AppHealthAggregates.empty().model_copy(
        update={"total_invocations": SEEDED_INVOCATIONS, "handler_errors": 1}
    )
    ts.get_all_app_summaries = AsyncMock(
        return_value={app_key: AppHealthSummary(handler_count=2, job_count=1, aggregates=aggregates)}
    )
    ts.get_per_app_activity_buckets = AsyncMock(return_value={app_key: [SEEDED_BUCKET]})
    ts.get_per_app_last_errors = AsyncMock(
        return_value={
            app_key: LastErrorResult(
                error=LastError(
                    error_message=SEEDED_ERROR_MESSAGE,
                    error_type="ValueError",
                    ts=GRID_SINCE + 5,
                    handler=SEEDED_HANDLER,
                    failure_count=1,
                ),
                failed_instances=["main"],
            )
        }
    )
    ts.get_blocking_event_counts = AsyncMock(return_value={app_key: SEEDED_BLOCKING_EVENTS})
    ts.get_per_app_newest_runs = AsyncMock(return_value={app_key: seeded_run(SEEDED_NEWEST_RUN_ID)})
    ts.get_per_app_last_actions = AsyncMock(return_value={app_key: seeded_run(SEEDED_LAST_ACTION_ID)})
    ts.get_per_app_refused_calls = AsyncMock(
        return_value={
            app_key: RefusedCalls(
                count=SEEDED_REFUSED_CALLS,
                latest=RefusedCall(call=make_api_write(outcome="rejected"), handler=SEEDED_HANDLER),
                instances=["main"],
            )
        }
    )


def seeded_run(execution_id: str) -> AppRunResult:
    return AppRunResult(
        run=AppRun(execution=make_execution(execution_id=execution_id), handler=SEEDED_HANDLER, calls=[], call_count=0)
    )


def grid_summary_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith(SUMMARY_WARNING_PREFIX)]


def grid_summary_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in grid_summary_records(caplog)]
