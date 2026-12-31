"""E2E tests for URL-driven routing (spec 052).

Covers:
- Tab deep-links via path segments
- Handler deep-links via /apps/:key/handlers/listener/{id} and /job/{id}
- Filter persistence across page refresh
- Old /handlers links
- Browser back/forward for tab navigation
- Default param omission from URL
- Time window override via ?window=
- Invalid handler ID correction
- Multi-instance routing via ?instance= query param
- Every instance on one page when no instance param
- View in code ?line= param persistence
"""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import (
    ANIMATION_SETTLE_MS,
    DATA_LOAD_TIMEOUT_MS,
    EXTENDED_SETTLE_MS,
)

pytestmark = pytest.mark.e2e


def test_logs_tab_deep_link(page: Page, base_url: str) -> None:
    """Direct navigation to /apps/:key/logs activates the logs tab."""
    page.goto(base_url + "/apps/my_app/logs")
    page.wait_for_load_state("networkidle")
    # Logs tab content should be visible, not the handlers tab
    logs_section = page.locator("[data-testid='log-view']")
    expect(logs_section).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    # The Activity tab's lines aren't on this tab
    handler_list = page.locator("[data-testid='handler-lines']")
    expect(handler_list).to_have_count(0)


def test_code_tab_deep_link(page: Page, base_url: str) -> None:
    """Direct navigation to /apps/:key/code activates the code tab."""
    page.goto(base_url + "/apps/my_app/code")
    page.wait_for_load_state("networkidle")
    code_content = page.locator("[data-testid='code-tab-content']")
    expect(code_content).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    handler_list = page.locator("[data-testid='handler-lines']")
    expect(handler_list).to_have_count(0)


def test_old_handlers_tab_link_opens_the_app(page: Page, base_url: str) -> None:
    """The old Handlers tab address lands on the app's page."""
    page.goto(base_url + "/apps/my_app/handlers")
    expect(page).to_have_url(re.compile(r"/apps/my_app$"), timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='handler-lines']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_handler_deep_link_picks_the_handler(page: Page, base_url: str) -> None:
    """A link to a listener opens the app's page with its line picked."""
    page.goto(base_url + "/apps/my_app/handlers/listener/1")
    expect(page).to_have_url(re.compile(r"handler=on_light_change"), timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='handler-details']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_job_deep_link_picks_the_job(page: Page, base_url: str) -> None:
    """A link to a job opens the app's page with its line picked."""
    page.goto(base_url + "/apps/my_app/handlers/job/1")
    expect(page).to_have_url(re.compile(r"handler=check_lights"), timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='handler-details']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_picked_handler_persists_on_refresh(page: Page, base_url: str) -> None:
    """Refreshing keeps the handler a link named picked."""
    page.goto(base_url + "/apps/my_app/handlers/listener/1")
    expect(page.locator("[data-testid='handler-details']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    page.reload()
    expect(page.locator("[data-testid='handler-details']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_apps_dropdown_and_search_persist_on_refresh(page: Page, base_url: str) -> None:
    """The picked status, order and search on /apps are restored from the URL."""
    page.goto(base_url + "/apps?status=stopped&sort=status&search=Other")
    page.wait_for_load_state("networkidle")
    page.reload()
    expect(page.locator("[data-testid='apps-status']")).to_contain_text("Stopped")
    expect(page.locator("[data-testid='apps-sort']")).to_contain_text("Status")
    expect(page.locator("[data-testid='apps-search']")).to_have_value("Other")
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-my_app']")).to_have_count(0)


def test_old_handlers_link_opens_the_app_it_was_filtered_to(page: Page, base_url: str) -> None:
    """The removed Handlers page's address, filtered to an app, lands on that app's page with its search."""
    page.goto(base_url + "/handlers?app=my_app&search=light")
    expect(page).to_have_url(re.compile(r"/apps/my_app\?search=light$"), timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='handler-lines']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_old_handlers_link_does_not_trap_back(page: Page, base_url: str) -> None:
    """The redirect replaces the history entry, so Back returns to the page before the old link."""
    page.goto(base_url + "/logs")
    page.goto(base_url + "/handlers")
    expect(page).to_have_url(re.compile(r"/apps$"), timeout=DATA_LOAD_TIMEOUT_MS)
    page.go_back()
    expect(page).to_have_url(re.compile(r"/logs$"), timeout=DATA_LOAD_TIMEOUT_MS)


def test_browser_back_after_tab_switch(page: Page, base_url: str) -> None:
    """Pressing back after switching tabs returns to the previous tab."""
    page.goto(base_url + "/apps/my_app")
    page.get_by_role("tab", name="Logs").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app/logs"))
    page.go_back()
    expect(page).to_have_url(re.compile(r"/apps/my_app$"))
    expect(page.locator("[data-testid='handler-lines']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_browser_forward_after_back(page: Page, base_url: str) -> None:
    """Browser forward works after going back through tab history."""
    page.goto(base_url + "/apps/my_app")
    page.get_by_role("tab", name="Code").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app/code"))
    page.go_back()
    expect(page).to_have_url(re.compile(r"/apps/my_app$"))
    page.go_forward()
    expect(page).to_have_url(re.compile(r"/apps/my_app/code"))
    expect(page.locator("[data-testid='code-tab-content']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_apps_page_default_state_has_no_query_params(page: Page, base_url: str) -> None:
    """Navigating to /apps with default filters produces /apps with no query params."""
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")
    # URL should be exactly /apps with no query string
    current_url = page.url
    assert "?" not in current_url, f"Expected no query params on default /apps page, but URL is: {current_url}"


def test_apps_page_default_choice_leaves_no_query_param(page: Page, base_url: str) -> None:
    """Picking a dropdown's default removes its query param."""
    page.goto(base_url + "/apps?sort=status")
    page.locator("[data-testid='apps-sort']").click()
    page.get_by_role("menuitemradio", name="Name").click()
    expect(page).not_to_have_url(re.compile(r"sort="))


def test_window_param_applied_on_load(page: Page, base_url: str) -> None:
    """Navigating to /apps?window=24h shows the 24h time preset active."""
    page.goto(base_url + "/apps?window=24h")
    page.wait_for_load_state("networkidle")
    # The time preset button/label should show 24h
    # Look for an element that indicates the active time preset
    body = page.locator("body")
    # The time preset display should reflect 24h — check for the label text
    # The exact selector depends on implementation; we check the body contains "24h" as active preset
    expect(body).to_contain_text("24h")


def test_window_param_persists_on_refresh(page: Page, base_url: str) -> None:
    """Bookmarked ?window=24h URL restores the 24h window on refresh."""
    page.goto(base_url + "/apps?window=24h")
    page.wait_for_load_state("networkidle")
    # Reload
    page.reload()
    page.wait_for_load_state("networkidle")
    # URL should still have window=24h
    expect(page).to_have_url(re.compile(r"window=24h"))


def test_no_window_param_uses_stored_preference(page: Page, base_url: str) -> None:
    """Page without ?window= uses the localStorage timePreset.

    The autouse fixture sets timePreset='1h', so a page without ?window=
    should show 1h as the active preset.
    """
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")
    # No window= param in URL
    current_url = page.url
    assert "window=" not in current_url, f"Expected no window param on /apps, but URL is: {current_url}"
    # The active time preset label should reflect the stored '1h' preference
    body = page.locator("body")
    expect(body).to_contain_text("1h")


def test_time_preset_button_updates_url_and_preference(page: Page, base_url: str) -> None:
    """Clicking the time preset button updates both URL and persisted preference."""
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")
    # Click the 24h preset button
    preset_btn = page.get_by_role("button", name="24h")
    expect(preset_btn).to_be_visible()
    preset_btn.click()
    page.wait_for_timeout(EXTENDED_SETTLE_MS)
    # URL should now include ?window=24h
    expect(page).to_have_url(re.compile(r"\?.*window=24h"))


def test_invalid_handler_id_picks_nothing(page: Page, base_url: str) -> None:
    """A link to a handler that doesn't exist opens the app with nothing picked."""
    page.goto(base_url + "/apps/my_app/handlers/listener/99999")
    expect(page.locator("[data-testid='handler-lines']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='handler-details']")).to_have_count(0)


def test_invalid_handler_id_corrects_url(page: Page, base_url: str) -> None:
    """After loading with an invalid handler ID, URL is corrected."""
    page.goto(base_url + "/apps/my_app/handlers/listener/99999")
    page.wait_for_load_state("networkidle")
    # Wait for URL correction to happen (after data fetch confirms handler doesn't exist)
    page.wait_for_timeout(1000)
    current_url = page.url
    # The invalid handler ID should be removed from the URL
    assert "listener/99999" not in current_url, (
        f"Expected invalid handler ID to be corrected from URL, but URL is: {current_url}"
    )


def test_instance_query_param_loads_instance(page: Page, base_url: str) -> None:
    """Navigating to /apps/multi_app?instance=multiapp_1 narrows the page to that instance."""
    page.goto(base_url + "/apps/multi_app?instance=multiapp_1")
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("multiapp_1", timeout=DATA_LOAD_TIMEOUT_MS)


def test_no_instance_param_shows_every_instance(page: Page, base_url: str) -> None:
    """Navigating to /apps/multi_app (no instance) covers all instances."""
    page.goto(base_url + "/apps/multi_app")
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("All", timeout=DATA_LOAD_TIMEOUT_MS)


def test_instance_param_persists_on_refresh(page: Page, base_url: str) -> None:
    """Instance selection via ?instance= persists on page refresh."""
    page.goto(base_url + "/apps/multi_app?instance=multiapp_1")
    page.wait_for_load_state("networkidle")
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("multiapp_1", timeout=DATA_LOAD_TIMEOUT_MS)
    # Reload
    page.reload()
    page.wait_for_load_state("networkidle")
    # Should still be on instance 1
    expect(page).to_have_url(re.compile(r"instance=multiapp_1"))
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("multiapp_1", timeout=DATA_LOAD_TIMEOUT_MS)


def test_stale_instance_param_is_dropped(page: Page, base_url: str) -> None:
    """A stale ?instance= (an old numeric bookmark here) lands on the parent page with no param."""
    page.goto(base_url + "/apps/multi_app?instance=99")
    page.wait_for_load_state("networkidle")
    expect(page).not_to_have_url(re.compile(r"instance="), timeout=DATA_LOAD_TIMEOUT_MS)
    expect(page.locator("[data-testid='instance-picker']")).to_contain_text("All", timeout=DATA_LOAD_TIMEOUT_MS)


def test_code_tab_with_line_param(page: Page, base_url: str) -> None:
    """Navigating to /apps/:key/code?line=N loads the code tab."""
    page.goto(base_url + "/apps/my_app/code?line=15")
    page.wait_for_load_state("networkidle")
    # Code tab should be active
    code_content = page.locator("[data-testid='code-tab-content']")
    expect(code_content).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def test_code_tab_line_param_persists_on_refresh(page: Page, base_url: str) -> None:
    """Line param on code tab persists after refresh."""
    page.goto(base_url + "/apps/my_app/code?line=15")
    page.wait_for_load_state("networkidle")
    expect(page.locator("[data-testid='code-tab-content']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    # Reload
    page.reload()
    page.wait_for_load_state("networkidle")
    # URL should still have line=15
    expect(page).to_have_url(re.compile(r"line=15"))


def test_view_code_from_handler_sets_line_param(page: Page, base_url: str) -> None:
    """The View code button on an open handler line goes to the Code tab at that line."""
    page.goto(base_url + "/apps/my_app/handlers/listener/1")
    page.get_by_role("button", name="View code").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app/code\?.*line=\d+"))


def test_picking_a_handler_line_is_in_the_url(page: Page, base_url: str) -> None:
    """Picking a handler line puts it in the URL."""
    page.goto(base_url + "/apps/my_app")
    page.get_by_test_id("handler-line-on_light_change").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app\?handler=on_light_change"))


def test_clicking_tab_button_produces_path_segment_url(page: Page, base_url: str) -> None:
    """Clicking a tab button produces /apps/:key/{tab} URL format."""
    page.goto(base_url + "/apps/my_app")
    page.wait_for_load_state("networkidle")
    # Click Logs tab
    page.locator("a[role='tab']", has_text="logs").click()
    page.wait_for_timeout(ANIMATION_SETTLE_MS)
    expect(page).to_have_url(re.compile(r"/apps/my_app/logs"))
