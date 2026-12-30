"""E2E tests for WebSocket infrastructure: connection indicator and SPA
rendering stability when WS is unavailable, and the WS uptime-scoped fetch path.
"""

import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import DATA_LOAD_TIMEOUT_MS, DESKTOP_VIEWPORT, MOBILE_VIEWPORT
from tests.support.web_manifest_helpers import STUB_BOOT_ID, STUB_STATUS_REVISION

INJECTED_STATUS_REVISION = STUB_STATUS_REVISION + 1
"""Newer than every mock app row, so an injected ``app_status_changed`` applies over the snapshot."""

pytestmark = pytest.mark.e2e

# Any of the indicator's not-connected labels. Which one shows depends on how many attempts have
# failed by the time the assertion runs, so the tests accept all of them.
NOT_CONNECTED_LABEL = re.compile(r"Not connected to Hassette|Can't reach Hassette")


def test_ws_connection_indicator_renders(page: Page, base_url: str) -> None:
    """The connection bar renders without JS errors even without a WS server.

    The e2e test server starts with ws='none', so the Preact WS hook
    will fail to connect. The page should still render fully.
    """
    page.goto(base_url + "/apps")
    # Core page structure should render even without a WS connection
    expect(page.locator("[data-testid='apps-page']")).to_be_visible()


def test_top_bar_shows_disconnected_state_at_desktop(page: Page, base_url: str) -> None:
    """The top bar says the browser has no connection to Hassette.

    With ws='none' in the test server, the WebSocket never connects,
    so the indicator shows a not-connected state.
    """
    page.set_viewport_size(DESKTOP_VIEWPORT)
    page.goto(base_url + "/")
    indicator = page.locator("[data-testid='top-bar'] [data-testid='ws-indicator']")
    expect(indicator).to_be_visible()
    expect(indicator).to_contain_text(NOT_CONNECTED_LABEL)


def test_header_shows_disconnected_state_at_mobile(page: Page, base_url: str) -> None:
    """On a phone the sidebar is a header, and the state stays on screen."""
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(base_url + "/")
    indicator = page.locator("[data-testid='sidebar'] [data-testid='ws-indicator']")
    expect(indicator).to_be_visible()
    expect(indicator).to_contain_text(NOT_CONNECTED_LABEL)


def test_apps_page_renders_without_ws(page: Page, base_url: str) -> None:
    """Apps page renders from REST API without WS."""
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")

    # Apps page should be visible
    expect(page.locator("[data-testid='apps-page']")).to_be_visible()


def test_app_detail_renders_without_ws(page: Page, base_url: str) -> None:
    """App detail page renders its handler lines from the REST API."""
    page.goto(base_url + "/apps/my_app")
    expect(page.locator("[data-testid='handler-lines']")).to_contain_text("on_light_change")


def test_handler_line_opens_without_ws(page: Page, base_url: str) -> None:
    """A handler line opens in place, which needs no WS connection."""
    page.goto(base_url + "/apps/my_app")
    page.get_by_test_id("handler-line-on_light_change").get_by_role("button").first.click()
    expect(page.locator("[data-testid='handler-details']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_websocket_connected_message_has_uptime(page: Page, live_server_ws: str) -> None:
    """The WS connected message includes uptime_seconds (no session_id).

    Uses live_server_ws (WebSocket enabled, ws='websockets-sansio').

    Verifies:
    - The connection line transitions to 'Connected' (WS handshake completes)
    - The Apps page is still shown once the WS is connected
    """
    page.goto(live_server_ws + "/apps")

    # The connection line should reach 'Connected' once the WS handshake completes
    # and the server sends the 'connected' message with uptime_seconds.
    top_bar = page.locator("[data-testid='top-bar']")
    expect(top_bar).to_be_visible()
    ws_indicator = page.locator("[data-testid='ws-indicator']")
    expect(ws_indicator.first).to_have_text("Connected", timeout=10000)

    # The Apps page doesn't wait for the WS; it refetches with the restart epoch once it connects.
    expect(page.locator("[data-testid='apps-page']")).to_be_visible(timeout=10000)


def test_websocket_no_session_id_in_requests(page: Page, live_server_ws: str) -> None:
    """Telemetry API requests do NOT include session_id parameter.

    The UI scopes requests by the restart time it derives from the WS connected
    message's uptime_seconds, but never passes session_id to API calls.
    """
    api_requests: list[str] = []

    def _capture(request) -> None:
        if "/api/telemetry/" in request.url:
            api_requests.append(request.url)

    page.on("request", _capture)
    page.goto(live_server_ws + "/apps")

    # Wait for WS to connect and data to load
    ws_indicator = page.locator("[data-testid='ws-indicator']")
    expect(ws_indicator.first).to_have_text("Connected", timeout=10000)
    expect(page.locator("[data-testid='apps-page']")).to_be_visible(timeout=10000)

    # At least one dashboard telemetry request must have been made
    assert len(api_requests) > 0, "No /api/telemetry/ requests were captured"

    # None of the requests should include session_id
    session_id_requests = [u for u in api_requests if "session_id" in u]
    assert session_id_requests == [], f"Unexpected session_id in telemetry requests: {session_id_requests}"


def test_execution_completed_ws_message_triggers_timeline_refetch(page: Page, live_server_ws_inject) -> None:
    """An execution_completed message for this app refetches its timeline."""
    base = live_server_ws_inject.url
    broadcast_sync = live_server_ws_inject.broadcast_sync

    # Capture all /activity requests from page load onward.
    all_activity_requests: list[str] = []

    def _capture_all(request) -> None:
        if "/api/timeline?" in request.url and "app_key=my_app" in request.url:
            all_activity_requests.append(request.url)

    page.on("request", _capture_all)

    page.goto(base + "/apps/my_app")

    # Wait for WS to connect — the restart epoch it sets unblocks useScopedQuery.
    ws_indicator = page.locator("[data-testid='ws-indicator']")
    expect(ws_indicator.first).to_have_text("Connected", timeout=10000)

    expect(page.locator("[data-testid='activity']")).to_be_visible(timeout=10000)

    # Wait for the initial activity fetch to complete before broadcasting.
    # Poll until the activity endpoint has been called at least once.
    deadline_initial = time.monotonic() + 10
    while time.monotonic() < deadline_initial:
        if all_activity_requests:
            break
        time.sleep(0.1)

    assert all_activity_requests, "Initial timeline fetch never fired"

    initial_count = len(all_activity_requests)

    # Inject a unified execution_completed WS message with kind='handler'.
    broadcast_sync(
        {
            "type": "execution_completed",
            "data": [
                {
                    "kind": "handler",
                    "app_key": "my_app",
                    "status": "success",
                    "duration_ms": 12.3,
                    "error_type": None,
                    "listener_id": 1,
                    "job_id": None,
                }
            ],
            "timestamp": time.time(),
        }
    )

    # Allow debounce (2s) + network round-trip to complete.
    page.wait_for_timeout(2500)

    # Poll for 5s total to accommodate slower CI environments.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if len(all_activity_requests) > initial_count:
            break
        time.sleep(0.1)

    assert len(all_activity_requests) > initial_count, (
        "Expected a GET /api/timeline refetch after "
        "execution_completed WS message, but none arrived within 6.5s "
        f"(initial fetches: {initial_count}, total after wait: {len(all_activity_requests)})"
    )


def test_stopped_app_status_survives_back_navigation(page: Page, live_server_ws_inject) -> None:
    """Stopping an app from its detail page shows 'stopped' in the apps grid after going back.

    Reproduces a stale-status report: stop a running app from its detail page, navigate
    back to the apps grid via the browser back button (client-side popstate, not a full
    reload), and confirm the grid reflects 'stopped' rather than the pre-stop 'running'
    snapshot. The apps grid overlays live status from the Zustand appStatus store (see
    appLiveStatus() in utils/app-data.ts), which is populated by the app_status_changed WS
    message a real backend publishes from set_app_status (RuntimeQueryService.publish_app_status) —
    this test injects that message directly via broadcast_sync, the same way
    test_execution_completed_ws_message_triggers_timeline_refetch injects execution_completed,
    since the mock backend's stop_app() is a no-op MagicMock with no event-bus wiring.
    """
    base = live_server_ws_inject.url
    broadcast_sync = live_server_ws_inject.broadcast_sync

    page.goto(base + "/apps")
    ws_indicator = page.locator("[data-testid='ws-indicator']")
    expect(ws_indicator.first).to_have_text("Connected", timeout=10000)

    my_app_row = page.locator("[data-testid='app-row-my_app']")
    expect(my_app_row).to_be_visible(timeout=10000)
    expect(my_app_row).not_to_contain_text("Stopped")

    my_app_row.click()
    expect(page).to_have_url(re.compile(re.escape(base) + "/apps/my_app"))

    page.get_by_label("Stop app").click()
    page.get_by_test_id("confirm-btn-danger").click()

    # The confirm click fires the real POST /apps/my_app/stop (202, no-op on the mock
    # backend). Simulate the app_status_changed broadcast a real backend would send once
    # the stop actually completes.
    broadcast_sync(
        {
            "type": "app_status_changed",
            "data": {
                "app_key": "my_app",
                "instance_name": "myapp_0",
                "status": "stopped",
                "status_revision": INJECTED_STATUS_REVISION,
                "boot_id": STUB_BOOT_ID,
                "app_status": "stopped",
            },
            "timestamp": time.time(),
        }
    )

    page.go_back()
    expect(page).to_have_url(base + "/apps")
    expect(my_app_row).to_contain_text("Stopped", timeout=5000)


def test_picked_instance_shows_live_status_after_stop(page: Page, live_server_ws_inject) -> None:
    """Stopping the picked instance updates the header without a reload."""
    base = live_server_ws_inject.url
    broadcast_sync = live_server_ws_inject.broadcast_sync

    page.goto(base + "/apps/multi_app?instance=multiapp_0")
    expect(page.locator("[data-testid='ws-indicator']").first).to_have_text("Connected", timeout=10000)
    status = page.locator("[data-testid='app-status']")
    expect(status).to_contain_text("Running", timeout=10000)

    page.get_by_test_id("btn-stop-multi_app-multiapp_0").click()
    page.get_by_test_id("confirm-btn-danger").click()

    broadcast_sync(
        {
            "type": "app_status_changed",
            "data": {
                "app_key": "multi_app",
                "instance_name": "multiapp_0",
                "status": "stopped",
                "status_revision": INJECTED_STATUS_REVISION,
                "boot_id": STUB_BOOT_ID,
                "app_status": "degraded",
            },
            "timestamp": time.time(),
        }
    )

    expect(status).to_contain_text("Stopped", timeout=5000)
