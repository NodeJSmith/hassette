"""E2E tests for "Jump to"."""

import re

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import DATA_LOAD_TIMEOUT_MS, MOBILE_VIEWPORT

pytestmark = pytest.mark.e2e


def _dialog(page: Page) -> Locator:
    return page.get_by_role("dialog", name="Jump to")


def open_jump(page: Page) -> Locator:
    """Open "Jump to" with Ctrl+K, once the page is up and the shortcut is listening."""
    expect(page.locator("[data-testid='apps-page']")).to_be_visible()
    page.keyboard.press("Control+k")
    expect(_dialog(page)).to_be_visible()
    return page.locator("[data-testid='jump-input']")


@pytest.mark.parametrize("shortcut", ["Control+k", "Meta+k"])
def test_shortcut_opens_with_the_search_focused(page: Page, base_url: str, shortcut: str) -> None:
    page.goto(base_url + "/")
    expect(page.locator("[data-testid='apps-page']")).to_be_visible()
    page.keyboard.press(shortcut)
    expect(page.locator("[data-testid='jump-input']")).to_be_focused()


def test_lists_pages_and_actions_before_anything_is_typed(page: Page, base_url: str) -> None:
    page.goto(base_url + "/")
    open_jump(page)
    expect(_dialog(page)).to_contain_text("Logs")
    expect(_dialog(page)).to_contain_text("Reload changed apps")


def test_search_finds_an_app_and_opens_it(page: Page, base_url: str) -> None:
    page.goto(base_url + "/")
    open_jump(page).fill("My App")
    result = page.locator("[data-testid='jump-result-app-my_app']")
    expect(result).to_be_visible(timeout=DATA_LOAD_TIMEOUT_MS)
    result.click()
    expect(page).to_have_url(re.compile(r"/apps/my_app"))
    expect(_dialog(page)).to_have_count(0)


def test_nothing_matches(page: Page, base_url: str) -> None:
    # The mock server has no recorded calls to search.
    page.route("**/api/calls/targets*", lambda route: route.fulfill(json=[]))
    page.goto(base_url + "/")
    open_jump(page).fill("zzzznonexistentxxx")
    expect(_dialog(page)).to_contain_text("Nothing matches", timeout=DATA_LOAD_TIMEOUT_MS)


def test_enter_picks_the_first_match(page: Page, base_url: str) -> None:
    page.goto(base_url + "/")
    open_jump(page).fill("diagnostics")
    expect(page.locator("[data-testid='jump-result-page-Diagnostics']")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/diagnostics"))


def test_escape_closes(page: Page, base_url: str) -> None:
    page.goto(base_url + "/")
    open_jump(page)
    page.keyboard.press("Escape")
    expect(_dialog(page)).to_have_count(0)


def test_backdrop_click_closes(page: Page, base_url: str) -> None:
    page.goto(base_url + "/")
    open_jump(page)
    page.locator("[data-slot='dialog-overlay']").click(position={"x": 10, "y": 10})
    expect(_dialog(page)).to_have_count(0)


def test_phone_header_has_a_search_icon(page: Page, base_url: str) -> None:
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(base_url + "/")
    page.locator("[data-testid='jump-to-icon']").click()
    expect(_dialog(page)).to_be_visible()
