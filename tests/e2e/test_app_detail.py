"""E2E tests for the App Detail page.

The headline, one line per handler or job, the Activity list, the header's actions, and the Code, Logs and Config tabs.
"""

import time

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import DATA_LOAD_TIMEOUT_MS, EXTENDED_SETTLE_MS
from tests.e2e.mock_fixtures import MANUAL_JOB_ID

pytestmark = pytest.mark.e2e


def line(page: Page, name: str) -> Locator:
    return page.locator(f"[data-testid='handler-line-{name}']")


def test_headline_names_the_failed_handler_and_opens_its_run(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/my_app")
    expect(page.locator("[data-testid='headline']")).to_contain_text("on_light_change failed")
    opened = page.locator("[data-testid='opened-run']")
    expect(opened).to_contain_text("ValueError", timeout=DATA_LOAD_TIMEOUT_MS)


def test_each_handler_and_job_has_a_line(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/my_app")
    lines = page.locator("[data-testid='handler-lines']")
    for name in ("on_light_change", "on_temp_update", "check_lights", "morning_routine", "send_notification"):
        expect(lines).to_contain_text(name)


def test_picking_a_line_shows_its_details_and_filters_activity(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/my_app")
    line(page, "on_light_change").locator("button").first.click()
    details = page.locator("[data-testid='handler-details']")
    expect(details).to_contain_text("Waits for")
    expect(page.locator("[data-testid='activity-handler']")).to_contain_text("on_light_change")


def test_activity_lists_runs_and_opens_one(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/my_app")
    runs = page.locator("[data-testid='activity-run']")
    expect(runs.first).to_be_visible()
    runs.first.locator("button").first.click()
    expect(runs.first.locator("[data-testid='opened-run']")).to_contain_text("Calls to Home Assistant")


def test_running_app_shows_stop_and_reload_buttons(page: Page, base_url: str) -> None:
    """Running app shows Stop and Reload buttons."""
    page.goto(base_url + "/apps/my_app")
    expect(page.get_by_label("Stop app")).to_be_visible()
    expect(page.get_by_label("Reload app")).to_be_visible()


def test_failed_app_shows_start_button(page: Page, base_url: str) -> None:
    """Failed app shows Start button."""
    page.goto(base_url + "/apps/broken_app")
    expect(page.get_by_label("Start app")).to_be_visible()


def test_stop_button_shows_confirm_dialog(page: Page, base_url: str) -> None:
    """Clicking Stop opens a confirmation dialog."""
    page.goto(base_url + "/apps/my_app")
    stop_btn = page.get_by_label("Stop app")
    expect(stop_btn).to_be_visible()
    stop_btn.click()
    # Confirm dialog should appear
    dialog = page.locator("[role='alertdialog'], [role='dialog']")
    expect(dialog.first).to_be_visible()
    expect(dialog.first).to_contain_text("Stop")


def test_failed_app_shows_error_message(page: Page, base_url: str) -> None:
    """Failed app detail shows its error message."""
    page.goto(base_url + "/apps/broken_app")
    expect(page.locator("body")).to_contain_text("Init error: bad config")


def test_code_tab_renders_source(page: Page, base_url: str) -> None:
    """Code tab renders the source file content."""
    page.goto(base_url + "/apps/my_app")
    # Click Code tab
    code_tab_btn = page.locator("[role='tab']", has_text="Code")
    expect(code_tab_btn).to_be_visible()
    code_tab_btn.click()
    page.wait_for_timeout(EXTENDED_SETTLE_MS)
    # Code tab content should be visible
    code_content = page.locator("[data-testid='code-tab-content']")
    expect(code_content).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    # Filename shown in header
    expect(code_content).to_contain_text("my_app.py")


def test_code_tab_nosource_shows_not_found(page: Page, base_url: str) -> None:
    """Code tab for app with missing source file shows 'not found' message."""
    page.goto(base_url + "/apps/nosource_app")
    code_tab_btn = page.locator("[role='tab']", has_text="Code")
    expect(code_tab_btn).to_be_visible()
    code_tab_btn.click()
    page.wait_for_timeout(EXTENDED_SETTLE_MS)
    # Should show error, not content
    error_display = page.locator("[data-testid='code-tab-error']")
    expect(error_display).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    expect(error_display).to_contain_text("not found")


def test_config_tab_renders(page: Page, base_url: str) -> None:
    """Config tab renders app configuration values."""
    page.goto(base_url + "/apps/my_app")
    config_tab_btn = page.locator("[role='tab']", has_text="Config")
    expect(config_tab_btn).to_be_visible()
    config_tab_btn.click()
    config_content = page.locator("[data-testid='config-values-table']")
    expect(config_content).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_config_tab_shows_config_source(page: Page, base_url: str) -> None:
    """Config tab shows the config source path (hassette.toml → apps.<key>.config)."""
    page.goto(base_url + "/apps/my_app")
    config_tab_btn = page.locator("[role='tab']", has_text="Config")
    config_tab_btn.click()
    config_content = page.locator("#tabpanel-config")
    expect(config_content).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    expect(config_content).to_contain_text("hassette.toml → apps.my_app.config")


def test_app_detail_logs_tab(page: Page, base_url: str) -> None:
    """Logs tab renders log entries filtered to the app."""
    page.goto(base_url + "/apps/my_app")
    logs_tab_btn = page.locator("[role='tab']", has_text="Logs")
    expect(logs_tab_btn).to_be_visible()
    logs_tab_btn.click()
    page.wait_for_timeout(EXTENDED_SETTLE_MS)
    logs_section = page.locator("[data-testid='logs-section']")
    expect(logs_section).to_be_visible()
    # App-specific log messages should be present
    entries_badge = page.locator("text=/\\d+ entries/")
    expect(entries_badge).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    body = page.locator("body")
    expect(body).to_contain_text("MyApp initialized")
    # Core-only messages should NOT appear (filtered by app_key)
    expect(body).not_to_contain_text("Hassette started successfully")


def test_stopped_app_renders_without_error(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/other_app")
    expect(page.locator("[data-testid='app-title']")).to_be_visible()


def test_multi_instance_app_is_one_page_with_an_instance_picker(page: Page, base_url: str) -> None:
    page.goto(base_url + "/apps/multi_app")
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("All")
    for name in ("Activity", "Logs", "Code", "Config"):
        expect(page.get_by_role("tab", name=name)).to_be_visible()


def test_instance_action_button_fires_instance_scoped_route(page: Page, base_url: str) -> None:
    """Reloading with an instance picked hits the instance-scoped route, never the app-wide one."""
    reload_requests: list[str] = []

    def _capture(request) -> None:
        if "/reload" in request.url and "/apps/multi_app" in request.url:
            reload_requests.append(request.url)

    page.on("request", _capture)
    page.goto(base_url + "/apps/multi_app")
    page.locator("[data-testid='instance-picker']").click()
    page.get_by_role("menuitemradio", name="multiapp_1").click()

    reload_btn = page.get_by_label("Reload instance 'multiapp_1'")
    with page.expect_request(lambda r: "/apps/multi_app/instances/multiapp_1/reload" in r.url):
        reload_btn.click()

    assert reload_requests, "No /reload request was captured"
    assert all("/instances/multiapp_1/reload" in url for url in reload_requests), reload_requests


def test_manual_job_run_now_shows_execution_activity(page: Page, live_server_ws_inject) -> None:
    """A manual-only job's line offers "Run now", and the run's completion is announced."""
    base = live_server_ws_inject.url
    broadcast_sync = live_server_ws_inject.broadcast_sync

    page.goto(base + "/apps/my_app")
    # useRunNowFeedback hears the completion over the WebSocket, so wait for it to connect.
    expect(page.locator("[data-testid='ws-indicator']").first).to_have_text("Connected", timeout=10000)

    job_line = line(page, "send_notification")
    expect(job_line).to_contain_text("by hand")
    job_line.locator("button").first.click()
    job_line.locator(f"[data-testid='run-now-{MANUAL_JOB_ID}']").click()

    # Give the POST /trigger request time to land before injecting the WS event.
    page.wait_for_timeout(500)
    broadcast_sync(
        {
            "type": "execution_completed",
            "data": [
                {
                    "kind": "job",
                    "app_key": "my_app",
                    "status": "success",
                    "duration_ms": 8.0,
                    "error_type": None,
                    "listener_id": None,
                    "job_id": MANUAL_JOB_ID,
                }
            ],
            "timestamp": time.time(),
        }
    )

    expect(page.get_by_text("Execution recorded")).to_be_visible(timeout=5000)
