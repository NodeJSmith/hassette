"""Integration tests for validation, error guards, and edge cases in the web API."""

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.pipeline_counters import PipelineCounter
from hassette.schemas.query_constants import MAX_LOG_LIMIT, MAX_QUERY_LIMIT
from hassette.web.dependencies import SQLITE_MAX_INTEGER, SQLITE_MIN_INTEGER

from .conftest import APP_GRID_PATH, TELEMETRY_STATUS_PATH, get_json, seed_grid_apps, telemetry_error

if TYPE_CHECKING:
    from httpx2 import AsyncClient

# Each entry is a storage failure an optional enrichment query must absorb, keeping the response
# at 200. The message differs only to document which underlying error the service wrapped.
WRAPPED_STORAGE_ERRORS = [
    pytest.param("database is locked", id="sqlite-error"),
    pytest.param("disk I/O error", id="oserror"),
    pytest.param("Connection is closed", id="closed-connection"),
]


class TestStatusDropCounters:
    """Verify /telemetry/status returns dropped_overflow and dropped_exhausted."""

    async def test_drop_counters_surface_in_status(self, client: "AsyncClient", mock_hassette: MagicMock) -> None:
        """Registry counts appear in the wire totals, with every failed-write reason summed into exhausted."""
        for counter, count in (
            (PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW, 7),
            (PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED, 3),
            (PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR, 2),
            (PipelineCounter.EXECUTION_WRITE_SHUTDOWN, 1),
            (PipelineCounter.EXECUTION_FILTER_FRAMEWORK_SAMPLED, 4),
            (PipelineCounter.ERROR_HANDLER_HANDLER_RAISED, 6),
        ):
            mock_hassette.pipeline_counters.increment(counter, count)

        data = await get_json(client, TELEMETRY_STATUS_PATH)

        assert (data["dropped_overflow"], data["dropped_exhausted"], data["dropped_shutdown"]) == (7, 5, 1)
        assert (data["dropped_filtered"], data["error_handler_failures"]) == (4, 6)

    async def test_status_degraded_has_zero_drop_counters(
        self, client: "AsyncClient", mock_hassette: MagicMock
    ) -> None:
        """When DB is degraded, dropped counters default to 0 (safe fallback)."""
        mock_hassette.database_query_service.check_health = telemetry_error()

        data = await get_json(client, TELEMETRY_STATUS_PATH, expect_status=503)

        assert data["degraded"] is True
        assert data["dropped_overflow"] == 0
        assert data["dropped_exhausted"] == 0


class TestHassetteAppKey:
    """Verify __hassette__ app_key returns framework data (OpenAPI doc coverage)."""

    @pytest.mark.parametrize(
        ("path", "service_method"),
        [
            ("/api/telemetry/app/__hassette__/health", "get_app_health_aggregates"),
            ("/api/telemetry/app/__hassette__.scheduler_service/health", "get_app_health_aggregates"),
            ("/api/telemetry/app/__hassette__/listeners", "get_listener_summary"),
        ],
    )
    async def test_hassette_app_key_accepted(
        self, client: "AsyncClient", mock_hassette: MagicMock, path: str, service_method: str
    ) -> None:
        """A reserved framework app_key has no manifest row, yet is accepted (200) and forwarded to the service."""
        await get_json(client, path)

        call_kwargs = getattr(mock_hassette.database_query_service, service_method).call_args.kwargs
        assert call_kwargs["app_key"] == path.split("/")[4]


class TestAppGridDbErrorFallback:
    """DatabaseUnavailableError degradation guard on app_grid's optional enrichment query.

    The enrichment query failing must leave the response at 200 with every entry's ``stats`` null --
    the DB spine query succeeds independently, so every manifest entry still appears.
    """

    @pytest.mark.parametrize("message", WRAPPED_STORAGE_ERRORS)
    async def test_database_unavailable_returns_200_with_null_stats(
        self, client: "AsyncClient", mock_hassette: MagicMock, message: str
    ) -> None:
        """get_all_app_summaries raising nulls each row's stats rather than reading as zero, healthy data."""
        seed_grid_apps(mock_hassette, "a", "b")
        mock_hassette.database_query_service.get_all_app_summaries = telemetry_error(message)

        data = await get_json(client, APP_GRID_PATH)

        assert len(data["apps"]) == 2
        assert all(entry["activity"]["stats"] is None for entry in data["apps"])


class TestAppKeyValidation:
    """Verify that invalid app_key values are rejected with 400 on management routes.

    The validation is performed by require_valid_app_key() in web/dependencies.py using the regex
    ``^[a-zA-Z_][a-zA-Z0-9_.]{0,127}$``. It raises ``WebApiError(ProblemCode.INVALID_APP_KEY)``, which
    answers a 400 problem+json body with code ``invalid_app_key`` rather than a 422 validation error.
    """

    @pytest.mark.parametrize(
        ("action", "app_key"),
        [
            (action, key)
            for action in ("start", "stop", "reload")
            for key in (
                "!!invalid",
                "0starts_with_digit",
                "-starts_with_dash",
                "a" * 129,  # exceeds 128-char limit (pattern allows 1 + up to 127 = 128 total)
            )
        ],
    )
    async def test_invalid_app_key_returns_400(self, client: "AsyncClient", action: str, app_key: str) -> None:
        """Invalid app_key format returns 400 on all management actions."""
        response = await client.post(f"/api/apps/{app_key}/{action}")
        assert response.status_code == 400

    @pytest.mark.parametrize("action", ["start", "stop", "reload"])
    async def test_invalid_app_key_on_an_instance_route_returns_400(self, client: "AsyncClient", action: str) -> None:
        """The key's format is checked before the instance name is looked up."""
        response = await client.post(f"/api/apps/!!invalid/instances/no_such_instance/{action}")
        assert response.status_code == 400
        assert response.json()["code"] == "invalid_app_key"

    @pytest.mark.parametrize("path", ["/api/apps/!!invalid/debug", "/api/apps/!!invalid/instances/main/debug"])
    @pytest.mark.parametrize(
        ("body", "status", "code"),
        [({"enabled": True}, 400, "invalid_app_key"), ({}, 422, "validation_failed")],
        ids=["valid-body", "invalid-body"],
    )
    async def test_debug_routes_check_the_body_before_the_app_key(
        self, client: "AsyncClient", path: str, body: dict[str, bool], status: int, code: str
    ) -> None:
        """An invalid key answers 400, but an invalid body answers its 422 first."""
        response = await client.put(path, json=body)
        assert response.status_code == status
        assert response.json()["code"] == code

    @pytest.mark.parametrize("action", ["start", "stop", "reload"])
    async def test_nonexistent_app_key_returns_404(
        self, client: "AsyncClient", mock_hassette: MagicMock, action: str
    ) -> None:
        """Non-existent app_key returns 404 when registry has no manifest and no running instances."""
        mock_hassette._app_handler.registry.get_manifest.return_value = None
        mock_hassette._app_handler.registry.get_instances.return_value = {}
        response = await client.post(f"/api/apps/unknown_app/{action}")
        assert response.status_code == 404

    @pytest.mark.parametrize(
        "app_key",
        ["my_app.v2", "a" + "b" * 127],
        ids=["dots-and-underscores", "exactly-128-chars"],
    )
    async def test_valid_app_key_accepted(self, client: "AsyncClient", app_key: str) -> None:
        """app_key forms the regex permits are accepted (1 letter + up to 127 more)."""
        response = await client.post(f"/api/apps/{app_key}/start")
        assert response.status_code == 200


class TestLimitParameterValidation:
    """Verify out-of-range limit parameters return 422 across all relevant endpoints."""

    @pytest.mark.parametrize(
        ("path", "limit"),
        [
            ("/api/logs/recent", 0),
            ("/api/logs/recent", MAX_LOG_LIMIT + 1),
            ("/api/telemetry/listener/1/executions", 0),
            ("/api/telemetry/listener/1/executions", MAX_QUERY_LIMIT + 1),
            ("/api/telemetry/listener/1/misses", 0),
            ("/api/telemetry/listener/1/misses", MAX_QUERY_LIMIT + 1),
            ("/api/telemetry/job/1/executions", 0),
            ("/api/telemetry/job/1/executions", MAX_QUERY_LIMIT + 1),
        ],
    )
    async def test_out_of_range_limit_returns_422(self, client: "AsyncClient", path: str, limit: int) -> None:
        response = await client.get(f"{path}?limit={limit}")
        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("path", "limit"),
        [
            ("/api/logs/recent", MAX_LOG_LIMIT),
            ("/api/telemetry/listener/1/executions", MAX_QUERY_LIMIT),
            ("/api/telemetry/listener/1/misses", MAX_QUERY_LIMIT),
            ("/api/telemetry/job/1/executions", MAX_QUERY_LIMIT),
        ],
    )
    async def test_limit_at_max_accepted(
        self, client: "AsyncClient", mock_hassette: MagicMock, path: str, limit: int
    ) -> None:
        mock_hassette.database_query_service.get_executions = AsyncMock(return_value=[])
        mock_hassette.database_query_service.get_listener_misses = AsyncMock(return_value=[])
        response = await client.get(f"{path}?limit={limit}")
        assert response.status_code == 200


class TestIntegerParameterValidation:
    """Verify integers SQLite can't hold return 422 naming the parameter, rather than failing at the query."""

    @pytest.mark.parametrize(
        ("path", "parameter"),
        [
            ("/api/logs/counts?after_id={value}", "after_id"),
            ("/api/logs/counts?up_to_id={value}", "up_to_id"),
            ("/api/executions/run-1/repeats?nth={value}", "nth"),
            ("/api/telemetry/listener/{value}/executions", "listener_id"),
            ("/api/telemetry/listener/{value}/misses", "listener_id"),
            ("/api/telemetry/job/{value}/executions", "job_id"),
        ],
    )
    @pytest.mark.parametrize("value", [SQLITE_MAX_INTEGER + 1, SQLITE_MIN_INTEGER - 1])
    async def test_out_of_range_integer_returns_422(
        self, client: "AsyncClient", path: str, parameter: str, value: int
    ) -> None:
        response = await client.get(path.format(value=value))

        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "validation_failed"
        assert parameter in body["detail"]

    @pytest.mark.parametrize("row_id", [SQLITE_MIN_INTEGER, -1, SQLITE_MAX_INTEGER])
    async def test_row_id_sqlite_can_hold_is_accepted(
        self, client: "AsyncClient", mock_hassette: MagicMock, row_id: int
    ) -> None:
        mock_hassette.database_query_service.get_executions = AsyncMock(return_value=[])

        assert await get_json(client, f"/api/telemetry/job/{row_id}/executions") == []
