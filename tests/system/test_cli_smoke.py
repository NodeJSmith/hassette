"""CLI smoke tests against the real hassette web API (Docker HA + demo apps).

These are end-to-end tests — not mocked. They start a hassette instance with
demo apps, instantiate HassetteCLIClient directly, and verify that each API
endpoint deserializes correctly into its expected Pydantic model.

Run via: uv run nox -s system
"""

import asyncio
import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hassette_wire import (
    AppGridResponse,
    AppListResponse,
    ConfigSchemaResponse,
    JobSummary,
    ListenerSummary,
    LogEntry,
    SystemStatusResponse,
    TelemetryStatusResponse,
)
from pydantic import SecretStr

from hassette.cli.client import HassetteCLIClient
from hassette.config.config import HassetteConfig
from hassette.config.models import AppsConfig, LifecycleConfig
from hassette.config.web_models import CliConfig, WebApiConfig
from hassette.web.auth.tokens import TOKEN_FILENAME

from .conftest import (
    HA_TOKEN,
    SystemTestConfig,
    app_entries,
    free_port,
    live_web_server,
    make_web_system_config,
)

SYSTEM_APPS_DIR = Path(__file__).parent / "apps"
HASSETTE_STARTUP_TIMEOUT_SECONDS = 30

pytestmark = [pytest.mark.system]


@contextlib.contextmanager
def _cli_client(config: HassetteConfig) -> Iterator[HassetteCLIClient]:
    """Build a non-JSON-mode CLI client pointed at the running server."""
    client = HassetteCLIClient(config, json_mode=False)
    try:
        yield client
    finally:
        client.close()


def _web_config_with_bus_app(ha_url: str, tmp_path: Path) -> tuple[SystemTestConfig, str]:
    """Build a web-enabled config with an entry for each app in the system apps dir.

    BusHandlerApp in tests/system/apps/ registers a listener for
    light.kitchen_lights — gives us an app with real listeners for filter tests.
    """
    port = free_port()
    data_dir = tmp_path / "data"

    config = SystemTestConfig(
        base_url=ha_url,
        token=SecretStr(HA_TOKEN),
        data_dir=data_dir,
        apps=AppsConfig.model_validate({"directory": SYSTEM_APPS_DIR, **app_entries(SYSTEM_APPS_DIR)}),
        web_api=WebApiConfig(run=True, port=port),
        # The server generates this token on start; the CLI reads it only through a cli.* source.
        cli=CliConfig(token_file=data_dir / TOKEN_FILENAME),
        lifecycle=LifecycleConfig(startup_timeout_seconds=HASSETTE_STARTUP_TIMEOUT_SECONDS),
    )
    return config, f"http://127.0.0.1:{port}"


async def test_health_deserializes(ha_container: str, tmp_path: Path) -> None:
    """GET /api/health deserializes to SystemStatusResponse."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            result = await asyncio.to_thread(client.get, "/api/health", SystemStatusResponse)

    assert isinstance(result, SystemStatusResponse)
    assert result.status in ("ok", "degraded", "starting")


async def test_config_deserializes(ha_container: str, tmp_path: Path) -> None:
    """GET /api/config deserializes to ConfigSchemaResponse with schema and values."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            result = await asyncio.to_thread(client.get, "/api/config", ConfigSchemaResponse)

    assert isinstance(result, ConfigSchemaResponse)
    assert isinstance(result.config_schema, dict)
    assert isinstance(result.config_values, dict)
    assert result.config_values.get("web_api", {}).get("port", 0) > 0


async def test_telemetry_status_deserializes(ha_container: str, tmp_path: Path) -> None:
    """GET /api/telemetry/status deserializes to TelemetryStatusResponse."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            result = await asyncio.to_thread(client.get, "/api/telemetry/status", TelemetryStatusResponse)

    assert isinstance(result, TelemetryStatusResponse)


async def test_dashboard_deserializes(ha_container: str, tmp_path: Path) -> None:
    """`hassette dashboard` reads GET /api/telemetry/app-grid, which deserializes to AppGridResponse."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            result = await asyncio.to_thread(client.get, "/api/telemetry/app-grid", AppGridResponse)

    assert isinstance(result, AppGridResponse)
    assert isinstance(result.apps, list)


async def test_app_list_non_empty(ha_container: str, tmp_path: Path) -> None:
    """GET /api/apps deserializes and has a non-empty app list."""
    config, base_url = _web_config_with_bus_app(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            result = await asyncio.to_thread(client.get, "/api/apps", AppListResponse)

    assert isinstance(result, AppListResponse)
    assert len(result.apps) > 0


async def test_listeners_deserializes(ha_container: str, tmp_path: Path) -> None:
    """GET /api/bus/listeners deserializes to list[ListenerSummary]."""
    config, base_url = _web_config_with_bus_app(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            raw: list[Any] = await asyncio.to_thread(client.get, "/api/bus/listeners", list)

    listeners = [ListenerSummary.model_validate(e) for e in raw]
    assert isinstance(listeners, list)
    for listener in listeners:
        assert isinstance(listener, ListenerSummary)


async def test_listener_app_filter_returns_subset(ha_container: str, tmp_path: Path) -> None:
    """Per-app listener endpoint returns only listeners belonging to that app."""
    config, base_url = _web_config_with_bus_app(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            all_raw: list[Any] = await asyncio.to_thread(client.get, "/api/bus/listeners", list)
            all_listeners = [ListenerSummary.model_validate(e) for e in all_raw]

            if not all_listeners:
                pytest.skip("No listeners registered — BusHandlerApp may not have started in time")

            app_key = all_listeners[0].app_key

            filtered_raw: list[Any] = await asyncio.to_thread(
                client.get,
                f"/api/telemetry/app/{app_key}/listeners",
                list,
            )
            filtered = [ListenerSummary.model_validate(e) for e in filtered_raw]

    assert len(filtered) > 0
    assert len(filtered) <= len(all_listeners)
    for listener in filtered:
        assert listener.app_key == app_key


async def test_listener_instance_filter(ha_container: str, tmp_path: Path) -> None:
    """Per-app listener endpoint with instance_name returns a valid subset."""
    config, base_url = _web_config_with_bus_app(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            all_raw: list[Any] = await asyncio.to_thread(client.get, "/api/bus/listeners", list)
            all_listeners = [ListenerSummary.model_validate(e) for e in all_raw]

            if not all_listeners:
                pytest.skip("No listeners registered — BusHandlerApp may not have started in time")

            app_key = all_listeners[0].app_key

            instance_raw: list[Any] = await asyncio.to_thread(
                client.get,
                f"/api/telemetry/app/{app_key}/listeners",
                list,
                {"instance_name": "instance_0"},
            )
            instance_listeners = [ListenerSummary.model_validate(e) for e in instance_raw]

    assert isinstance(instance_listeners, list)
    for listener in instance_listeners:
        assert listener.app_key == app_key


async def test_jobs_deserializes(ha_container: str, tmp_path: Path) -> None:
    """GET /api/scheduler/jobs deserializes to list[JobSummary]."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            raw: list[Any] = await asyncio.to_thread(client.get, "/api/scheduler/jobs", list)

    jobs = [JobSummary.model_validate(e) for e in raw]
    assert isinstance(jobs, list)
    for job in jobs:
        assert isinstance(job, JobSummary)


async def test_logs_respects_limit(ha_container: str, tmp_path: Path) -> None:
    """GET /api/logs/recent?limit=10 returns ≤10 entries and deserializes to LogEntry."""
    config, base_url = make_web_system_config(ha_container, tmp_path)
    async with live_web_server(config, base_url):
        with _cli_client(config) as client:
            raw: list[Any] = await asyncio.to_thread(client.get, "/api/logs/recent", list, {"limit": 10})

    entries = [LogEntry.model_validate(e) for e in raw]
    assert isinstance(entries, list)
    assert len(entries) <= 10
    for entry in entries:
        assert isinstance(entry, LogEntry)


def test_wrong_port_exits_with_code_2(tmp_path: Path) -> None:
    """Querying a non-existent server exits with code 2."""
    config = SystemTestConfig(
        base_url="http://localhost:18123",
        token=SecretStr("dummy"),
        data_dir=tmp_path / "data",
        apps=AppsConfig(directory=tmp_path / "apps"),
        web_api=WebApiConfig(run=False, port=19999),
        lifecycle=LifecycleConfig(startup_timeout_seconds=HASSETTE_STARTUP_TIMEOUT_SECONDS),
    )
    with _cli_client(config) as client, pytest.raises(SystemExit) as exc_info:
        client.get("/api/health", SystemStatusResponse)

    assert exc_info.value.code == 2
