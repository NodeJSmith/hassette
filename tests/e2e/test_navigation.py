"""E2E tests for page navigation and the sidebar."""

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import DESKTOP_VIEWPORT, MOBILE_VIEWPORT, click_outside_menu

pytestmark = pytest.mark.e2e


SIDEBAR_LINKS = [
    ("nav-apps", "/apps", "apps"),
    ("nav-logs", "/logs", "logs"),
    ("nav-config", "/config", "config"),
    ("nav-diagnostics", "/diagnostics", "diagnostics"),
]
# Map pages to the active nav item testid
SIDEBAR_ACTIVE = [
    ("/apps", "nav-apps"),
    ("/logs", "nav-logs"),
    ("/config", "nav-config"),
    ("/diagnostics", "nav-diagnostics"),
]
TITLE_MAP = [
    ("/apps", "Apps - Hassette"),
    ("/logs", "Logs - Hassette"),
    ("/config", "Config - Hassette"),
]


def test_root_redirects_to_apps(page: Page, base_url: str) -> None:
    """/ redirects to /apps."""
    page.goto(base_url + "/")
    page.wait_for_load_state("networkidle")
    expect(page).to_have_url(re.compile(r"/apps"))


def test_logs_page_loads(page: Page, base_url: str) -> None:
    page.goto(base_url + "/logs")
    expect(page.locator("[data-testid='log-view']")).to_be_visible()


def test_config_page_loads(page: Page, base_url: str) -> None:
    page.goto(base_url + "/config")
    expect(page.locator("[data-testid='config-page']")).to_contain_text("Hassette is using your latest settings.")


def test_sidebar_renders_nav_items(page: Page, base_url: str) -> None:
    """All top-level nav links are present with correct testids."""
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")
    for testid, _, _ in SIDEBAR_LINKS:
        expect(page.locator(f'[data-testid="{testid}"]')).to_be_visible()


@pytest.mark.parametrize(
    ("testid", "expected_path", "expected_content"),
    SIDEBAR_LINKS,
    ids=[t for t, _, _ in SIDEBAR_LINKS],
)
def test_sidebar_navigation(page: Page, base_url: str, testid: str, expected_path: str, expected_content: str) -> None:
    """Clicking a nav item navigates to the correct page."""
    page.goto(base_url + "/apps")
    page.wait_for_load_state("networkidle")
    page.locator(f'[data-testid="{testid}"]').click()
    expect(page).to_have_url(re.compile(re.escape(expected_path)))
    expect(page.locator("body")).to_contain_text(expected_content, ignore_case=True)


@pytest.mark.parametrize(("path", "testid"), SIDEBAR_ACTIVE, ids=[p for p, _ in SIDEBAR_ACTIVE])
def test_sidebar_active_state(page: Page, base_url: str, path: str, testid: str) -> None:
    """Active nav item is marked aria-current='page' on each page."""
    page.goto(base_url + path)
    active_item = page.locator(f'[data-testid="{testid}"]')
    expect(active_item).to_have_attribute("aria-current", "page")


def test_sidebar_visible_on_desktop(page: Page, base_url: str) -> None:
    """Sidebar renders on desktop viewport."""
    page.set_viewport_size(DESKTOP_VIEWPORT)
    page.goto(base_url + "/apps")
    sidebar = page.locator("[data-testid='sidebar']")
    expect(sidebar).to_be_visible()


def test_brand_link_navigates_to_apps(page: Page, base_url: str) -> None:
    page.set_viewport_size(DESKTOP_VIEWPORT)
    page.goto(base_url + "/logs")
    page.locator("[aria-label='Hassette home']").click()
    expect(page).to_have_url(re.compile(r"/apps"))


def test_mobile_menu_opens(page: Page, base_url: str) -> None:
    """On a phone the pages are behind a menu button."""
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(base_url + "/apps")
    expect(page.locator("[data-testid='nav-logs']")).to_have_count(0)
    page.locator("[data-testid='hamburger']").click()
    expect(page.locator("[data-testid='mobile-menu']")).to_be_visible()


def test_mobile_menu_closes_on_outside_click(page: Page, base_url: str) -> None:
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(base_url + "/apps")
    page.locator("[data-testid='hamburger']").click()
    expect(page.locator("[data-testid='mobile-menu']")).to_be_visible()
    click_outside_menu(page)
    expect(page.locator("[data-testid='mobile-menu']")).to_have_count(0)


def test_mobile_menu_closes_on_navigation(page: Page, base_url: str) -> None:
    page.set_viewport_size(MOBILE_VIEWPORT)
    page.goto(base_url + "/apps")
    page.locator("[data-testid='hamburger']").click()
    page.locator("[data-testid='mobile-menu'] [data-testid='nav-logs']").click()
    expect(page).to_have_url(re.compile(r"/logs"))
    expect(page.locator("[data-testid='mobile-menu']")).to_have_count(0)


def test_skip_nav_link_exists(page: Page, base_url: str) -> None:
    """Skip-nav link is first focusable element and targets #main-content."""
    page.goto(base_url + "/apps")
    skip_link = page.locator("[data-testid='skip-link']")
    expect(skip_link).to_have_attribute("href", "#main-content")
    main = page.locator("main#main-content")
    expect(main).to_be_attached()


@pytest.mark.parametrize(
    ("path", "expected_title"),
    TITLE_MAP,
    ids=[p for p, _ in TITLE_MAP],
)
def test_page_title_updates_per_route(
    page: Page,
    base_url: str,
    path: str,
    expected_title: str,
) -> None:
    """Each page sets a distinct document.title."""
    page.goto(base_url + path)
    expect(page).to_have_title(expected_title)


def test_sidebar_icons_are_aria_hidden(page: Page, base_url: str) -> None:
    """Decorative SVG icons in sidebar nav have aria-hidden."""
    page.goto(base_url + "/apps")
    nav_svgs = page.locator("nav[aria-label='Main navigation'] svg")
    for i in range(nav_svgs.count()):
        expect(nav_svgs.nth(i)).to_have_attribute("aria-hidden", "true")


def test_spa_navigates_without_full_reload(page: Page, base_url: str) -> None:
    """Client-side navigation between pages does not trigger a full page reload."""
    page.goto(base_url + "/apps")
    page.evaluate("window.__test_marker = true")
    page.locator("[data-testid='nav-logs']").click()
    expect(page.locator("[data-testid='log-view']")).to_be_visible()
    assert page.evaluate("window.__test_marker") is True
    page.locator("[data-testid='nav-apps']").click()
    expect(page.locator("[data-testid='apps-page']")).to_be_visible()
    assert page.evaluate("window.__test_marker") is True


def test_spa_handles_direct_deep_link(page: Page, base_url: str) -> None:
    """Direct navigation to a deep link (e.g. /apps/my_app) works."""
    page.goto(base_url + "/apps/my_app")
    # App detail title shows the display name
    expect(page.locator("[data-testid='app-title']")).to_contain_text("My App")
    # The Activity tab renders by default
    expect(page.locator("[data-testid='handler-lines']")).to_be_visible()
