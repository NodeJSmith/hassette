"""E2E tests for the Logs page."""

import re

import pytest
from playwright.sync_api import Page, ViewportSize, expect

from tests.e2e.conftest import DATA_LOAD_TIMEOUT_MS

pytestmark = pytest.mark.e2e


def open_logs(page: Page, base_url: str, query: str = "") -> None:
    page.goto(f"{base_url}/logs{query}")
    expect(page.locator("[data-testid='log-line']").first).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


def lines(page: Page):
    return page.locator("[data-testid='log-view']")


def test_headline_counts_the_errors(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    expect(page.get_by_role("heading", level=1)).to_contain_text("1 error")


def test_hassette_info_lines_are_counted_until_asked_for(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    expect(lines(page)).to_contain_text("MyApp initialized")
    expect(page.locator("[data-testid='log-line']", has_text="Hassette started successfully")).to_have_count(0)

    page.get_by_role("button", name=re.compile("from Hassette itself")).click()
    expect(page.locator("[data-testid='log-line']", has_text="Hassette started successfully")).to_be_visible()
    expect(page).to_have_url(re.compile("app=__hassette__"))


def test_level_filter_to_error_hides_info(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    page.locator("[data-testid='logs-level']").click()
    page.get_by_role("menuitemcheckbox", name=re.compile("Error")).click()
    page.keyboard.press("Escape")
    expect(page.locator("[data-testid='log-line']", has_text="MyApp initialized")).to_have_count(0)
    expect(lines(page)).to_contain_text("Failed to call service")
    expect(page).to_have_url(re.compile("level=error"))


def test_level_filter_comes_from_the_address(page: Page, base_url: str) -> None:
    open_logs(page, base_url, "?level=error")
    expect(page.locator("[data-testid='logs-level']")).to_contain_text("Level: Error")
    expect(page.locator("[data-testid='log-line']")).to_have_count(1)


def test_search_narrows_the_lines(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    page.get_by_role("searchbox", name="Search logs").fill("unresponsive")
    expect(page.locator("[data-testid='log-line']", has_text="MyApp initialized")).to_have_count(0)
    expect(lines(page)).to_contain_text("Light kitchen unresponsive")


def test_line_opens_in_place(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    line = page.locator("[data-testid='log-line']", has_text="Failed to call service")
    line.get_by_role("button").first.click()
    expect(line.locator("[data-testid='log-line-detail']")).to_contain_text("Logs around this time")


def test_logs_around_a_line_shows_that_moment(page: Page, base_url: str) -> None:
    open_logs(page, base_url)
    line = page.locator("[data-testid='log-line']", has_text="Failed to call service")
    line.get_by_role("button").first.click()
    line.get_by_role("link", name="Logs around this time").click()

    expect(page.get_by_role("heading", level=1)).to_contain_text("Around")
    expect(page.locator("[data-marked]")).to_contain_text("Failed to call service")
    # Quiet lines are listed around a moment.
    expect(lines(page)).to_contain_text("WebSocket heartbeat sent")
    page.get_by_role("link", name="Go to the latest logs").click()
    expect(page).to_have_url(re.compile(r"/logs$"))


def test_error_loading_is_said_on_the_page(page: Page, base_url: str) -> None:
    page.route("**/api/logs?*", lambda route: route.fulfill(status=500, body="Internal Server Error"))
    page.goto(base_url + "/logs")
    expect(page.locator("[data-testid='logs-load-error']")).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)


@pytest.mark.parametrize("viewport", [{"width": 390, "height": 844}, {"width": 1200, "height": 800}])
def test_long_lines_wrap_instead_of_scrolling(page: Page, base_url: str, viewport: ViewportSize) -> None:
    page.set_viewport_size(viewport)
    open_logs(page, base_url)
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0, f"The page scrolls sideways by {overflow}px"
