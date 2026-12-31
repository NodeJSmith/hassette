"""Fixtures for Playwright-based e2e tests of the Hassette Web UI."""

import asyncio
import logging
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from hassette_wire import QueryAuthor
from playwright.sync_api import Page, ViewportSize
from spa_build import FRONTEND_DIR, SPA_INDEX, build_spa_if_stale, spa_build_steps

from hassette.schemas.query_constants import RECENT_LOGS_DEFAULT_LIMIT
from hassette.types.types import FRAMEWORK_APP_KEY, WARNING_AND_ABOVE_LEVEL_NAMES, is_framework_key
from hassette.web.app import create_fastapi_app
from tests.e2e.mock_fixtures import (
    MANUAL_JOB_ID,
    build_app_health_summaries,
    build_executions,
    build_job_telemetry,
    build_listener_telemetry,
    build_manifests,
    build_old_snapshot,
    build_scheduler_jobs,
    build_timeline_runs,
    wire_app_health_summaries,
    wire_app_manifest_lookups,
    wire_config,
    wire_invocation_telemetry,
    wire_job_telemetry,
    wire_listener_telemetry,
    wire_owner_resolution,
    wire_scheduler_trigger,
    wire_timeline,
)
from tests.support.log_factories import LogRecordEntry, RecordingLogCaptureHandler, make_recording_log_capture_handler
from tests.support.uvicorn import start_uvicorn_server, stop_uvicorn_server
from tests.support.web_mocks import create_hassette_stub, create_mock_runtime_query_service

if TYPE_CHECKING:
    from fastapi import FastAPI

    from hassette.core.runtime_query_service import RuntimeQueryService

# Shared viewport constants for e2e tests.
# Mobile height 812 = iPhone X (safe-area / notch testing).
# Desktop 1024x768 = standard desktop above mobile breakpoint.
MOBILE_VIEWPORT: ViewportSize = {"width": 375, "height": 812}
SMALL_MOBILE_VIEWPORT: ViewportSize = {"width": 320, "height": 480}
MOBILE_BOUNDARY_VIEWPORT: ViewportSize = {"width": 768, "height": 1024}
NARROW_DESKTOP_VIEWPORT: ViewportSize = {"width": 800, "height": 600}
DESKTOP_VIEWPORT: ViewportSize = {"width": 1024, "height": 768}

DRAWER_SETTLE_MS = 200
ANIMATION_SETTLE_MS = 300
EXTENDED_SETTLE_MS = 500
DATA_LOAD_TIMEOUT_MS = 5000

MOCK_LAST_CHANGED = "2024-01-01T00:00:00"

_READY_STATES = {
    "light.kitchen": {
        "entity_id": "light.kitchen",
        "state": "on",
        "attributes": {"brightness": 255, "friendly_name": "Kitchen Light"},
        "last_changed": MOCK_LAST_CHANGED,
        "last_updated": MOCK_LAST_CHANGED,
    },
    "light.bedroom": {
        "entity_id": "light.bedroom",
        "state": "off",
        "attributes": {"brightness": 0, "friendly_name": "Bedroom Light"},
        "last_changed": MOCK_LAST_CHANGED,
        "last_updated": MOCK_LAST_CHANGED,
    },
    "sensor.temperature": {
        "entity_id": "sensor.temperature",
        "state": "22.5",
        "attributes": {"unit_of_measurement": "°C", "friendly_name": "Temperature"},
        "last_changed": MOCK_LAST_CHANGED,
        "last_updated": MOCK_LAST_CHANGED,
    },
    "switch.fan": {
        "entity_id": "switch.fan",
        "state": "on",
        "attributes": {"friendly_name": "Fan"},
        "last_changed": MOCK_LAST_CHANGED,
        "last_updated": MOCK_LAST_CHANGED,
    },
    "binary_sensor.door": {
        "entity_id": "binary_sensor.door",
        "state": "off",
        "attributes": {"device_class": "door", "friendly_name": "Front Door"},
        "last_changed": MOCK_LAST_CHANGED,
        "last_updated": MOCK_LAST_CHANGED,
    },
}


def build_mock_hassette(*, is_ready: bool = True, auth_enabled: bool = False) -> MagicMock:
    """Build a fully-wired mock Hassette stub with rich seed telemetry data.

    ``is_ready=False`` simulates WebsocketService never having connected to HA
    (the "starting" system-status scenario) — states are empty, matching what
    StateProxy.on_initialize() produces in that case (see
    design/specs/018-dashboard-without-ha/design.md). This wrapper deliberately
    drives StateProxy readiness and WebsocketService connectivity together
    (both reflect "never connected to HA"); ``create_hassette_stub`` itself
    keeps those two signals independent.
    """
    hassette = create_hassette_stub(
        states=_READY_STATES if is_ready else {},
        manifests=build_manifests(),
        old_snapshot=build_old_snapshot(),
        scheduler_jobs=build_scheduler_jobs(),
        is_ready=is_ready,
        websocket_connected=is_ready,
        auth_enabled=auth_enabled,
        app_action_mocks=True,
    )

    # Wire telemetry seed data.
    wire_listener_telemetry(hassette, build_listener_telemetry())
    wire_job_telemetry(hassette, build_job_telemetry())
    wire_scheduler_trigger(hassette, {MANUAL_JOB_ID: "send_notification"})
    wire_invocation_telemetry(hassette, build_executions())
    wire_app_health_summaries(hassette, build_app_health_summaries())
    wire_timeline(hassette, build_timeline_runs(build_listener_telemetry(), build_job_telemetry()))

    # Owner resolution wiring.
    wire_owner_resolution(hassette)

    # Wire manifest lookups for /apps/{key}/config and /apps/{key}/source endpoints.
    wire_app_manifest_lookups(hassette, build_manifests())

    # Wire realistic config stub so GET /config returns valid data.
    wire_config(hassette, auth_enabled=auth_enabled)

    hassette.telemetry_query_service = hassette._telemetry_query_service

    return hassette


@pytest.fixture(scope="session")
def mock_hassette():
    """Create a session-scoped mock Hassette with rich seed data."""
    return build_mock_hassette(is_ready=True)


@pytest.fixture(scope="session")
def mock_hassette_starting():
    """Mock Hassette with WebsocketService never connected — drives the 'starting' status scenario.

    Backs a separate live server (``live_server_starting``) so this degraded-status scenario
    doesn't affect the shared happy-path ``mock_hassette``/``live_server`` used by every other
    e2e test.
    """
    return build_mock_hassette(is_ready=False)


@pytest.fixture(scope="session")
def runtime_query_service(mock_hassette):
    """Create a session-scoped RuntimeQueryService wired to mock_hassette."""
    return create_mock_runtime_query_service(mock_hassette, use_real_lock=False)


@pytest.fixture(scope="session")
def runtime_query_service_starting(mock_hassette_starting):
    """Create a session-scoped RuntimeQueryService wired to mock_hassette_starting."""
    return create_mock_runtime_query_service(mock_hassette_starting, use_real_lock=False)


@pytest.fixture(scope="session")
def log_handler():
    """Create a LogCaptureHandler with seed log entries for e2e tests."""
    handler = make_recording_log_capture_handler()
    entries = [
        ("hassette.core", logging.INFO, "Hassette started successfully"),
        ("hassette.apps.my_app", logging.INFO, "MyApp initialized"),
        ("hassette.apps.my_app", logging.WARNING, "Light kitchen unresponsive"),
        ("hassette.core", logging.DEBUG, "WebSocket heartbeat sent"),
        ("hassette.apps.my_app", logging.ERROR, "Failed to call service"),
        (
            "hassette.apps.my_app",
            logging.INFO,
            "Processing state change for sensor.living_room_temperature with attributes: "
            "unit_of_measurement=°C, friendly_name=Living Room Temperature, device_class=temperature, "
            "state_class=measurement, last_reset=2024-01-01T00:00:00+00:00",
        ),
    ]
    for logger_name, level, msg in entries:
        record = logging.LogRecord(
            name=logger_name,
            level=level,
            pathname="test.py",
            lineno=1,
            msg=msg,
            args=(),
            exc_info=None,
        )
        prefix = "hassette.apps."
        if logger_name.startswith(prefix):
            record.app_key = logger_name[len(prefix) :].split(".")[0]
            record.author = "app"
        else:
            record.author = "framework"
        handler.emit(record)
    return handler


@pytest.fixture(scope="session")
def ensure_spa_built():
    """Build the frontend SPA if the build output is missing or older than the frontend sources."""
    if not (FRONTEND_DIR / "package.json").exists():
        pytest.skip("frontend/ directory not found — cannot build SPA for e2e tests")
    # Unlocked precheck, only to return early and to skip (rather than fail) when npm is missing;
    # build_spa_if_stale recomputes the steps under the lock.
    if not spa_build_steps():
        return
    if not shutil.which("npm"):
        pytest.skip("npm not found — cannot build SPA for e2e tests")
    # Each xdist worker has its own session fixture; the lock makes them build one at a time, and the
    # late ones find the SPA fresh once they hold it.
    build_spa_if_stale()
    if not SPA_INDEX.exists():
        pytest.fail("Frontend build completed but spa/index.html not found")


def make_log_records_from_buffer(handler: RecordingLogCaptureHandler):
    """Return an async function that serves log records from the capture handler buffer.

    Replaces ``TelemetryQueryService.get_log_records`` in E2E tests so the seeded
    LogCaptureHandler data is returned by the REST API (which queries the DB
    in production, but we don't run a real DB in E2E).

    Filter semantics must match the SQL in ``TelemetryQueryService.get_log_records()``
    (exact equality per column, not range-based).
    """

    # Stands in for TelemetryQueryService.get_log_records, so its filter params must match the real
    # method's.
    async def _get_log_records(
        *,
        limit: int = RECENT_LOGS_DEFAULT_LIMIT,
        since: float | None = None,
        until: float | None = None,
        app_key: str | None = None,
        level: str | None = None,
        execution_id: str | None = None,
        author: QueryAuthor | None = None,
        instance_name: str | None = None,
    ) -> list[dict]:
        entries: list[LogRecordEntry] = handler.captured
        # LogEntry.id is a DB-only concept LogRecordEntry doesn't carry (it's the in-memory
        # pre-persistence capture). seq is already a unique, monotonic per-session counter, so it
        # stands in for id here — this buffer is the only "database" e2e tests have.
        result = [{**e.to_dict(), "id": e.seq} for e in entries]
        if since is not None:
            result = [r for r in result if r["timestamp"] >= since]
        if until is not None:
            result = [r for r in result if r["timestamp"] <= until]
        if app_key == FRAMEWORK_APP_KEY:
            result = [r for r in result if r.get("app_key") is None or is_framework_key(r["app_key"])]
        elif app_key is not None:
            result = [r for r in result if r.get("app_key") == app_key]
        if level is not None:
            result = [r for r in result if r.get("level") == level]
        if execution_id is not None:
            result = [r for r in result if r.get("execution_id") == execution_id]
        if author is None:  # the default view, as log_author_clause builds it in SQL
            result = [r for r in result if r["author"] == "app" or r["level"] in WARNING_AND_ABOVE_LEVEL_NAMES]
        elif author != "all":
            result = [r for r in result if r["author"] == author]
        if instance_name is not None:
            result = [r for r in result if r.get("instance_name") == instance_name]
        result.sort(key=lambda r: r["timestamp"], reverse=True)
        return result[:limit]

    return _get_log_records


def make_log_page_from_buffer(handler: RecordingLogCaptureHandler):
    """Return stand-ins for ``get_log_page`` and ``get_log_counts``, which the Logs list reads.

    They cover the filters the e2e tests use: level, app, author and search, in one page.
    """

    def matching(app_key: str | None, search: str | None) -> list[dict]:
        # The buffer's records all carry seq 0, so their position stands in for the database id.
        rows = [{**e.to_dict(), "id": index, "handler": None} for index, e in enumerate(handler.captured, 1)]
        if app_key is not None:
            rows = [r for r in rows if r.get("app_key") == app_key]
        if search:
            rows = [r for r in rows if search.lower() in r["message"].lower()]
        return rows

    def newest_id() -> int:
        return len(handler.captured)

    async def _get_log_page(
        *,
        sort: str = "newest",
        app_key: str | None = None,
        levels: list[str] | None = None,
        search: str | None = None,
        author: QueryAuthor | None = None,
        **_unused: object,
    ) -> tuple[list[dict], str | None, int]:
        rows = matching(app_key, search)
        if levels:
            rows = [r for r in rows if r["level"] in levels]
        if author is None:
            rows = [r for r in rows if r["author"] == "app" or r["level"] in WARNING_AND_ABOVE_LEVEL_NAMES]
        elif author != "all":
            rows = [r for r in rows if r["author"] == author]
        rows.sort(key=lambda r: r["timestamp"], reverse=sort != "oldest")
        return rows, None, newest_id()

    async def _get_log_counts(
        *,
        app_key: str | None = None,
        search: str | None = None,
        after_id: int | None = None,
        **_unused: object,
    ) -> tuple[list[dict], int]:
        groups: dict[tuple, dict] = {}
        for row in matching(app_key, search):
            if after_id is not None and row["id"] <= after_id:
                continue
            key = (row.get("app_key"), row["level"], row["author"])
            group = groups.setdefault(
                key,
                {
                    "app_key": key[0],
                    "handler_method": None,
                    "handler_kind": None,
                    "level": key[1],
                    "author": key[2],
                    "count": 0,
                    "latest_timestamp": row["timestamp"],
                },
            )
            group["count"] += 1
            group["latest_timestamp"] = max(group["latest_timestamp"], row["timestamp"])
        return list(groups.values()), newest_id()

    return _get_log_page, _get_log_counts


def wire_log_queries(hassette, handler: RecordingLogCaptureHandler) -> None:
    """Serve every log endpoint from the seeded capture buffer."""
    telemetry = hassette.telemetry_query_service
    telemetry.get_log_records = make_log_records_from_buffer(handler)
    telemetry.get_log_page, telemetry.get_log_counts = make_log_page_from_buffer(handler)


@pytest.fixture(scope="session")
def fastapi_app(mock_hassette, runtime_query_service, log_handler, ensure_spa_built):  # noqa: ARG001
    """Create the FastAPI app instance."""
    wire_log_queries(mock_hassette, log_handler)

    # Wire log_handler as the capture_handler on the mock logging_service so
    # RuntimeQueryService.on_initialize() can reach it via hassette.logging_service.capture_handler.
    mock_hassette.logging_service.capture_handler = log_handler

    return create_fastapi_app(mock_hassette)


@pytest.fixture(scope="session")
def fastapi_app_starting(mock_hassette_starting, runtime_query_service_starting, log_handler, ensure_spa_built):  # noqa: ARG001
    """Create the FastAPI app instance backed by the 'starting'-status mock Hassette."""
    wire_log_queries(mock_hassette_starting, log_handler)
    mock_hassette_starting.logging_service.capture_handler = log_handler

    return create_fastapi_app(mock_hassette_starting)


@pytest.fixture(scope="session")
def live_server(fastapi_app):
    """Start a real uvicorn server in a daemon thread and yield its base URL."""
    server, thread, port = start_uvicorn_server(fastapi_app, ws="none")
    yield f"http://127.0.0.1:{port}"
    stop_uvicorn_server(server, thread)


@pytest.fixture(scope="session")
def live_server_starting(fastapi_app_starting):
    """Start a separate uvicorn server backed by the 'starting'-status mock Hassette.

    Kept independent from ``live_server`` (own port, own mock) so tests exercising the
    HA-unreachable scenario cannot bleed state into the happy-path server every other
    e2e test uses.
    """
    server, thread, port = start_uvicorn_server(fastapi_app_starting, ws="none")
    yield f"http://127.0.0.1:{port}"
    stop_uvicorn_server(server, thread)


@pytest.fixture(scope="session")
def base_url(live_server: str) -> str:
    """Override pytest-playwright's base_url fixture."""
    return live_server


def seed_time_preset_1h(page, origin_url: str) -> None:
    """Seed timePreset='1h' in localStorage for origin_url's origin.

    The UI uses useScopedQuery, which gates fetches on restartEpochSeconds, set
    from the WebSocket connected message. When ws='none' (the default test
    server), the WS never connects and restartEpochSeconds stays null, so the default
    preset "since-restart" permanently blocks all scoped API calls and app detail
    pages never finish loading.

    Switching to the "1h" preset unblocks useScopedQuery: resolveSince("1h", null)
    returns Date.now()/1000 - 3600, which is a valid timestamp regardless of WS.

    localStorage is origin-scoped, so this must run once per distinct server
    origin (e.g. live_server and live_server_starting run on different ports —
    different origins — and each needs its own seed call).

    Strategy: navigate to the origin first (to establish the right localStorage
    scope), set the key, then let the caller navigate freely. The SPA reads
    timePreset from localStorage on each mount, so any subsequent page.goto()
    will see the pre-set value.
    """
    page.goto(origin_url + "/")
    page.evaluate("localStorage.setItem('hassette:timePreset', JSON.stringify('1h'));")


def click_outside_menu(page: Page) -> None:
    """Click below the phone's open menu, which covers only the top of the page."""
    page.mouse.click(MOBILE_VIEWPORT["width"] - 10, MOBILE_VIEWPORT["height"] - 10)


@pytest.fixture(autouse=True)
def set_time_preset_to_1h(request: pytest.FixtureRequest, page, base_url: str) -> None:
    """Force timePreset='1h' in localStorage before every test page load.

    Tests that use live_server_ws explicitly exercise the WS path and must NOT
    have the preset forced — they get restartEpochSeconds from the real WS
    connected message and test the "since-restart" gate.

    Tests marked ``own_server`` serve their own app on another origin, so seeding the shared
    live_server would only leave its page polling while the test attaches request listeners.
    """
    if any(name.startswith("live_server_ws") for name in request.fixturenames):
        return
    if request.node.get_closest_marker("own_server"):
        return
    seed_time_preset_1h(page, base_url)


#
# Two server configurations serve different testing needs:
#
#  live_server (session-scoped, ws='none') — used by almost all E2E tests.
#    WebSocket is disabled to avoid the websockets.legacy DeprecationWarning
#    that becomes a hard error under pytest's filterwarnings=["error"].
#    The set_time_preset_to_1h autouse fixture picks a fixed window so
#    telemetry loads without a WS-provided restart time.
#
#  live_server_ws (function-scoped, ws='websockets-sansio') — used only by
#    tests that need to exercise the WebSocket path, including the
#    since-restart window. websockets-sansio avoids the legacy DeprecationWarning.
#    Tests using this fixture get the server's uptime from the real WS
#    connected message — nothing is mocked.


@contextmanager
def serve_ws(
    app: "FastAPI",
    runtime_query_service: "RuntimeQueryService",
    on_startup: Callable[[], None] | None = None,
) -> Iterator[str]:
    """Run ``app`` under a WebSocket-enabled uvicorn server; yields its base URL.

    ``on_startup`` runs on the server's event loop just before it begins serving.

    Uses ws='websockets-sansio' to avoid the websockets.legacy DeprecationWarning
    that is promoted to an error by pytest's filterwarnings=["error"] setting.

    Runtime query services built for e2e use use_real_lock=False (a MagicMock for
    _lock) because asyncio.Lock was loop-bound in older Pythons. Since Python 3.10+,
    Lock picks up the running loop on first use, so a real Lock is swapped in while
    the server runs (register_ws_client / unregister_ws_client need it) and the
    original mock is restored afterwards to avoid cross-test contamination.
    """
    original_lock = runtime_query_service._lock
    runtime_query_service._lock = asyncio.Lock()

    # Short graceful shutdown: browser WebSocket stays open until Playwright
    # releases it, so we cannot wait forever. Cancel lingering connections
    # after 1 second and proceed. The daemon thread ensures the process
    # does not hang if the server does not exit cleanly.
    server, thread, port = start_uvicorn_server(
        app, ws="websockets-sansio", timeout_graceful_shutdown=1, on_startup=on_startup
    )
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        try:
            stop_uvicorn_server(server, thread)
        finally:
            runtime_query_service._lock = original_lock


@pytest.fixture
def live_server_ws(fastapi_app, runtime_query_service):
    """WebSocket-enabled uvicorn server for session-path tests (see ``serve_ws``).

    Function-scoped: the server starts and stops per test to keep WS tests isolated.
    """
    with serve_ws(fastapi_app, runtime_query_service) as url:
        yield url


@pytest.fixture
def live_server_ws_inject(fastapi_app, runtime_query_service):
    """WebSocket-enabled server that exposes a sync broadcast helper for injection tests.

    Extends the live_server_ws pattern with a ``broadcast_sync(msg)`` callable
    that pushes an arbitrary dict to all connected WS clients from the test thread.
    The server's asyncio event loop is captured from inside the thread via a
    threading.Event + captured reference, set just before uvicorn starts serving.

    Yields a ``SimpleNamespace`` with:
    - ``url``  — base URL string (e.g. ``http://127.0.0.1:<port>``)
    - ``broadcast_sync(msg)``  — synchronously pushes ``msg`` to WS clients
    """
    # Capture the server's event loop via serve_ws's on_startup hook.
    loop_ready = threading.Event()
    _captured: list[asyncio.AbstractEventLoop] = []

    def _capture_loop() -> None:
        _captured.append(asyncio.get_running_loop())
        loop_ready.set()

    with serve_ws(fastapi_app, runtime_query_service, on_startup=_capture_loop) as url:
        if not loop_ready.wait(timeout=5):
            raise RuntimeError("uvicorn server loop did not become available within 5s")
        loop = _captured[0]

        def broadcast_sync(msg: dict) -> None:
            """Push msg to all connected WS clients synchronously from the test thread."""

            async def put() -> None:
                runtime_query_service.put_to_clients(msg)

            future = asyncio.run_coroutine_threadsafe(put(), loop)
            future.result(timeout=5)

        yield SimpleNamespace(url=url, broadcast_sync=broadcast_sync)
