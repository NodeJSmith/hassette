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


def test_headline_leads_with_apps_that_need_a_look(page: Page, base_url: str) -> None:
    """The failed app is listed under the headline, ahead of the rest."""
    page.goto(base_url + "/apps")
    expect(page.get_by_role("heading", level=1)).to_contain_text("a look")
    expect(page.locator("[data-testid='apps-problems']")).to_contain_text("Broken App")


def test_app_row_links_to_detail(page: Page, base_url: str) -> None:
    """Clicking an app row should navigate to the App Detail page."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='app-row-my_app']").click()
    expect(page).to_have_url(re.compile(r"/apps/my_app"))
    expect(page.locator("[data-testid='app-title']")).to_contain_text("my_app")


def test_sort_dropdown_lists_every_app_a_to_z(page: Page, base_url: str) -> None:
    """Picking "A to Z" writes it to the URL and drops the day groups."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='apps-sort']").click()
    page.get_by_role("menuitemradio", name="A to Z").click()
    expect(page).to_have_url(re.compile(r"sort=name"))
    expect(page.locator("[data-testid='apps-list'] h3")).to_have_count(0)
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-broken_app']")).to_be_visible()


def test_search_narrows_the_list(page: Page, base_url: str) -> None:
    """Typing in the search box hides the apps that don't match."""
    page.goto(base_url + "/apps")
    page.locator("[data-testid='apps-search']").fill("Other App")
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-other_app']")).to_be_visible()
    expect(page.locator("[data-testid='apps-list'] [data-testid='app-row-my_app']")).to_have_count(0)
