"""E2E tests for the Apps list page."""

import re

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def test_apps_list_renders_all_apps(page: Page, base_url: str) -> None:
    """All configured apps should be visible on the apps list page."""
    page.goto(base_url + "/apps")
    body = page.locator("[data-testid='apps-page']")
    expect(body).to_contain_text("My App")
    expect(body).to_contain_text("Other App")
    expect(body).to_contain_text("Broken App")
    expect(body).to_contain_text("Disabled App")


def test_headline_names_the_apps_with_problems(page: Page, base_url: str) -> None:
    """The failed app is named in the headline, and stays in its place in the list."""
    page.goto(base_url + "/apps")
    expect(page.get_by_role("heading", level=1)).to_contain_text("problems.")
    expect(page.locator("[data-testid='apps-problems']")).to_contain_text("Broken App")
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-broken_app']")).to_be_visible()


def test_app_row_links_to_detail(page: Page, base_url: str) -> None:
    """Clicking an app row should navigate to the App Detail page."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='app-row-my_app']").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app"))
    expect(page.locator("[data-testid='app-title']")).to_contain_text("My App")


def test_sort_dropdown_puts_problems_first(page: Page, base_url: str) -> None:
    """Picking "Status" writes it to the URL and moves the failed app above the running ones."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='apps-sort']").click()
    page.get_by_role("menuitemradio", name="Status").click()
    expect(page).to_have_url(re.compile(r"sort=status"))
    expect(page.locator("[data-testid='apps-list'] tbody tr").first).to_contain_text("Broken App")


def test_status_dropdown_filters_the_list(page: Page, base_url: str) -> None:
    """Picking "Problems" writes it to the URL and leaves out the apps without any."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='apps-status']").click()
    page.get_by_role("menuitemradio", name="Problems").click()
    expect(page).to_have_url(re.compile(r"status=problems"))
    expect(page.locator("[data-testid='app-row-broken_app']")).to_be_visible()
    expect(page.locator("[data-testid='app-row-disabled_app']")).to_have_count(0)


def test_search_narrows_the_list(page: Page, base_url: str) -> None:
    """Typing in the search box hides the apps that don't match."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='apps-search']").fill("Other App")
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-other_app']")).to_be_visible()
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-my_app']")).to_have_count(0)
