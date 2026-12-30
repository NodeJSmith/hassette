"""E2E tests for the Diagnostics page.

They use the WebSocket server: without a WebSocket the page rightly says it can't reach Hassette.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.sync_api import Page, expect

from hassette.exceptions import TelemetryUnavailableError

pytestmark = pytest.mark.e2e


def test_says_hassette_is_working(page: Page, live_server_ws: str) -> None:
    page.goto(live_server_ws + "/diagnostics")

    expect(page.get_by_role("heading", level=1)).to_have_text("Hassette is working normally.")
    expect(page.get_by_role("tab", name="Overview")).to_have_attribute("aria-selected", "true")


def test_details_tab_has_its_own_address(page: Page, live_server_ws: str) -> None:
    page.goto(live_server_ws + "/diagnostics")

    page.get_by_role("tab", name="Details").click()

    expect(page).to_have_url(live_server_ws + "/diagnostics?tab=details")
    expect(page.get_by_text("Amber means something was lost or failed.")).to_be_visible()


def test_says_what_is_wrong_when_the_database_cannot_be_read(
    page: Page, live_server_ws: str, mock_hassette: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = AsyncMock(side_effect=TelemetryUnavailableError("file is not a database"))
    monkeypatch.setattr(mock_hassette.telemetry_query_service, "get_restarts", broken)
    monkeypatch.setattr(mock_hassette.telemetry_query_service, "get_freezes", broken)

    page.goto(live_server_ws + "/diagnostics")

    expect(page.get_by_role("heading", level=1)).to_contain_text("read its history.")
    expect(page.get_by_text("be read from the database.")).to_be_visible()
