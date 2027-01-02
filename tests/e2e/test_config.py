"""E2E tests for the Config page."""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def open_config(page: Page, base_url: str) -> None:
    page.goto(base_url + "/config")
    expect(page.get_by_test_id("config-in-use")).to_be_visible()


def test_config_page_title(page: Page, base_url: str) -> None:
    open_config(page, base_url)
    expect(page).to_have_title("Config - Hassette")


def test_says_the_latest_settings_are_in_use_above_both_lists(page: Page, base_url: str) -> None:
    open_config(page, base_url)
    expect(page.get_by_test_id("config-in-use")).to_contain_text("settings are overridden")
    expect(page.get_by_test_id("config-overrides")).to_be_visible()
    expect(page.get_by_test_id("config-groups")).to_contain_text("Web UI and API")


def test_group_opens_to_its_settings_and_a_setting_to_its_description(page: Page, base_url: str) -> None:
    open_config(page, base_url)
    group = page.get_by_test_id("config-group-Scheduler")
    group.get_by_role("button").first.click()
    setting = group.get_by_test_id("setting-scheduler.behind_schedule_threshold_seconds")
    expect(setting).to_contain_text("Late job warning after")
    setting.get_by_role("button").click()
    expect(setting).to_contain_text("scheduler.behind_schedule_threshold_seconds")


def test_search_covers_every_setting(page: Page, base_url: str) -> None:
    open_config(page, base_url)
    search = page.get_by_test_id("config-search")
    search.press_sequentially("behind_schedule")
    expect(search).to_be_focused()
    expect(page.get_by_test_id("setting-scheduler.behind_schedule_threshold_seconds")).to_be_visible()
    expect(page.get_by_test_id("config-overrides")).to_have_count(0)
