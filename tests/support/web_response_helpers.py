"""Reusable factory functions for web API response test data."""

from typing import Any

import tomli_w
from hassette_wire import (
    AppActivity,
    AppActivityStats,
    AppConfigResponse,
    AppGridEntry,
    AppGridResponse,
    AppHealth,
    AppRunResult,
    AppSource,
    AppSummary,
    ConfigSchemaResponse,
    LastErrorResult,
    RefusedCalls,
    SystemStatusResponse,
    TelemetryStatusResponse,
)

from hassette.config.models import DEFAULT_WEB_API_PORT
from hassette.testing.config import DEFAULT_TEST_APP_KEY, TEST_EPOCH_B
from tests.support.web_manifest_helpers import make_app_summary


def make_system_status_response(
    status: str = "ok",
    websocket_connected: bool = True,
    bootstrap_released: bool = True,
    uptime_seconds: float = 3600.0,
    entity_count: int = 120,
    app_count: int = 3,
    version: str = "0.1.0",
    log_persistence_active: bool = True,
) -> SystemStatusResponse:
    """Build a SystemStatusResponse with sensible defaults."""
    return SystemStatusResponse(
        status=status,  # pyright: ignore[reportArgumentType]
        websocket_connected=websocket_connected,
        bootstrap_released=bootstrap_released,
        uptime_seconds=uptime_seconds,
        entity_count=entity_count,
        app_count=app_count,
        version=version,
        log_persistence_active=log_persistence_active,
    )


def make_telemetry_status_response(
    degraded: bool = False,
    dropped_overflow: int = 0,
    dropped_exhausted: int = 0,
    dropped_shutdown: int = 0,
    error_handler_failures: int = 0,
) -> TelemetryStatusResponse:
    """Build a TelemetryStatusResponse with sensible defaults."""
    return TelemetryStatusResponse(
        degraded=degraded,
        dropped_overflow=dropped_overflow,
        dropped_exhausted=dropped_exhausted,
        dropped_shutdown=dropped_shutdown,
        error_handler_failures=error_handler_failures,
    )


def make_app_activity(
    handler_count: int = 2,
    job_count: int = 1,
    total_invocations: int = 100,
    total_errors: int = 0,
    total_timed_out: int = 0,
    total_executions: int = 50,
    total_job_errors: int = 0,
    total_job_timed_out: int = 0,
    health: AppHealth | None = None,
) -> AppActivity:
    """Build an AppActivity with every part computed: no buckets, last error, blocking events, runs or refused calls.

    To model a part whose enrichment failed or didn't run, null it on the result:
    ``make_app_activity().model_copy(update={"stats": None})``.
    """
    return AppActivity(
        stats=AppActivityStats(
            handler_count=handler_count,
            job_count=job_count,
            total_invocations=total_invocations,
            total_errors=total_errors,
            total_timed_out=total_timed_out,
            total_executions=total_executions,
            total_job_errors=total_job_errors,
            total_job_timed_out=total_job_timed_out,
            health=health if health is not None else make_app_health(),
        ),
        activity_buckets=[],
        last_error=LastErrorResult(error=None, failed_instances=[]),
        blocking_event_count=0,
        newest_run=AppRunResult(run=None),
        last_action=AppRunResult(run=None),
        refused_calls=RefusedCalls(count=0, latest=None, instances=[]),
    )


def make_app_grid_entry(app: AppSummary | None = None, activity: AppActivity | None = None) -> AppGridEntry:
    """Build an AppGridEntry from an app summary and its activity, defaulting each."""
    return AppGridEntry(
        app=app if app is not None else make_app_summary(),
        activity=activity if activity is not None else make_app_activity(),
    )


def make_app_grid_response(
    entries: list[AppGridEntry] | None = None,
    since: float | None = None,
) -> AppGridResponse:
    """Build an AppGridResponse from a list of entries."""
    return AppGridResponse(apps=entries if entries is not None else [make_app_grid_entry()], since=since)


def make_config_schema_response() -> ConfigSchemaResponse:
    """Build a ConfigSchemaResponse with sensible defaults for testing.

    Returns a representative envelope containing a stub schema and a values dict
    that covers every config group — including ``database``, ``websocket``, and
    ``blocking_io``, the groups the old global endpoint omitted.
    """
    return ConfigSchemaResponse(
        config_schema={
            "type": "object",
            "properties": {"web_api": {"type": "object"}, "dev_mode": {"type": "boolean"}},
        },
        config_values={
            "dev_mode": False,
            "base_url": "http://homeassistant.local:8123",
            "asyncio_debug_mode": False,
            "allow_reload_in_prod": False,
            "token": None,
            "data_dir": "/home/user/.local/share/hassette",
            "config_dir": "/home/user/.config/hassette",
            "web_api": {
                "run": True,
                "run_ui": True,
                "ui_hot_reload": False,
                "host": "0.0.0.0",
                "port": DEFAULT_WEB_API_PORT,
                "cors_origins": [],
            },
            "logging": {"log_level": "INFO", "web_api": "WARNING"},
            "lifecycle": {
                "startup_timeout_seconds": 30,
                "app_startup_timeout_seconds": 20,
                "shutdown_timeout_seconds": 10,
            },
            "apps": {"warn_unconfigured": True, "directory": "apps"},
            "scheduler": {"behind_schedule_threshold_seconds": 5, "job_timeout_seconds": 600.0},
            "file_watcher": {"watch_files": True},
            "database": {"retention_days": 7, "max_size_mb": 500},
            "websocket": {"reconnect_delay_seconds": 5, "max_reconnect_attempts": 10},
            "blocking_io": {"enabled": True, "warn_threshold_ms": 100},
        },
    )


def make_app_health(
    error_rate: float = 0.0,
    error_rate_class: str = "good",
    health_status: str = "excellent",
    last_activity_ts: float | None = TEST_EPOCH_B,
    handler_avg_duration_ms: float | None = 5.0,
    job_avg_duration_ms: float | None = 10.0,
) -> AppHealth:
    """Build an AppHealth with sensible defaults."""
    return AppHealth(
        error_rate=error_rate,
        error_rate_class=error_rate_class,  # pyright: ignore[reportArgumentType]
        health_status=health_status,  # pyright: ignore[reportArgumentType]
        last_activity_ts=last_activity_ts,
        handler_avg_duration_ms=handler_avg_duration_ms,
        job_avg_duration_ms=job_avg_duration_ms,
    )


def strip_none(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: strip_none(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [strip_none(v) for v in obj if v is not None]
    return obj


def config_to_toml(app_key: str, app_config: dict[str, Any] | list[dict[str, Any]]) -> str:
    toml_wrapper: dict[str, Any] = {"hassette": {"apps": {app_key: {"config": strip_none(app_config)}}}}
    return tomli_w.dumps(toml_wrapper)


def make_app_config_response(
    app_key: str = DEFAULT_TEST_APP_KEY,
    filename: str = "test_app.py",
    class_name: str = "TestApp",
    enabled: bool = True,
    autostart: bool = True,
    app_config: dict | list[dict] | None = None,
    config_schema: dict | None = None,
    framework_fields: list[str] | None = None,
) -> AppConfigResponse:
    """Build an AppConfigResponse with sensible defaults."""
    resolved_config = app_config if app_config is not None else {"setting_name": "default"}
    return AppConfigResponse(
        app_key=app_key,
        filename=filename,
        class_name=class_name,
        enabled=enabled,
        autostart=autostart,
        app_config=resolved_config,
        config_toml=config_to_toml(app_key, resolved_config),
        config_schema=config_schema,
        framework_fields=framework_fields if framework_fields is not None else [],
    )


def make_app_source(
    app_key: str = DEFAULT_TEST_APP_KEY,
    filename: str = "test_app.py",
    content: str = "class TestApp:\n    pass\n",
    line_count: int = 2,
) -> AppSource:
    """Build an AppSource with sensible defaults."""
    return AppSource(
        app_key=app_key,
        filename=filename,
        content=content,
        line_count=line_count,
    )
