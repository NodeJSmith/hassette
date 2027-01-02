"""E2E tests: signing in works end-to-end against a real running stack.

The cookie test injects a valid session cookie with ``context.add_cookies``. Its job is to prove that a cookie which
works in isolation (``tests/integration/web_api/test_auth.py``) is actually sent by the browser and accepted by the real
serving origin for both a REST call and the WebSocket handshake: a ``SameSite``/``Secure`` mismatch or a
middleware-ordering bug would pass every lower-level test and only show up here. The other test drives the login page.

Requires the WebSocket-capable backend (``ws='websockets-sansio'``), because the shared ``live_server`` fixture starts
uvicorn with ``ws='none'`` (see ``conftest.py``'s fixture-selection comment block). This file builds its own
auth-enabled fixtures rather than reusing ``live_server_ws``, whose app has ``auth_enabled=False`` and no account.
"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from playwright.sync_api import Page, expect

from hassette.core.runtime_query_service import RuntimeQueryService
from hassette.web.app import create_fastapi_app
from hassette.web.auth.service import WebAuth
from hassette.web.auth.session import SESSION_COOKIE_NAME
from tests.e2e.conftest import build_mock_hassette, serve_ws
from tests.support.web_auth import TEST_PASSWORD, TEST_USERNAME, make_session, make_web_auth
from tests.support.web_mocks import create_mock_runtime_query_service

pytestmark = pytest.mark.e2e

WS_CONNECT_TIMEOUT_MS = 10000


@pytest.fixture
def mock_hassette_auth(ensure_spa_built: None) -> MagicMock:  # noqa: ARG001
    """A mock Hassette with auth enabled.

    Kept separate from the module's shared ``mock_hassette`` (``auth_enabled=False`` there) so
    this test's auth-enabled server cannot bleed into the happy-path fixtures every other e2e
    test relies on.
    """
    return build_mock_hassette(is_ready=True, auth_enabled=True)


@pytest.fixture
def runtime_query_service_auth(mock_hassette_auth: MagicMock) -> RuntimeQueryService:
    """Built with a mock lock -- ``conftest.serve_ws`` swaps in a real ``asyncio.Lock`` right before
    the server starts (see its docstring for why the swap happens that late rather than up front).
    """
    return create_mock_runtime_query_service(mock_hassette_auth, use_real_lock=False)


@pytest.fixture
def web_auth(tmp_path: Path) -> Iterator[WebAuth]:
    auth = make_web_auth(tmp_path)
    yield auth
    auth.store.force_close()


@pytest.fixture
def fastapi_app_auth(
    mock_hassette_auth: MagicMock,
    web_auth: WebAuth,
    runtime_query_service_auth: RuntimeQueryService,  # noqa: ARG001
) -> FastAPI:
    """FastAPI app that checks sign-ins against ``web_auth``."""
    return create_fastapi_app(mock_hassette_auth, auth=web_auth)


@pytest.fixture
def live_server_ws_auth(fastapi_app_auth: FastAPI, runtime_query_service_auth: RuntimeQueryService) -> Iterator[str]:
    """WebSocket-enabled uvicorn server backed by an auth-enabled app (see ``conftest.serve_ws``).

    The WS half of this test needs the real backend and its real ``websockets-sansio`` handshake, not the
    in-process ASGI transport the integration suite uses.
    """
    with serve_ws(fastapi_app_auth, runtime_query_service_auth) as url:
        yield url


def test_cookie_authenticates_rest_and_websocket(page: Page, live_server_ws_auth: str, web_auth: WebAuth) -> None:
    """A session cookie injected via ``context.add_cookies`` authenticates both the dashboard's
    initial REST load and the WebSocket handshake -- without driving the login form.
    """
    cookie_value = make_session(web_auth)
    page.context.add_cookies(
        [
            {
                "name": SESSION_COOKIE_NAME,
                "value": cookie_value,
                "url": live_server_ws_auth,
                "httpOnly": True,
                "secure": False,
                "sameSite": "Strict",
            }
        ]
    )

    page.goto(live_server_ws_auth + "/apps")

    # REST: the apps page renders from data fetched with the injected cookie
    # (frontend/src/api/client.ts sends `credentials: "same-origin"`). An unauthenticated request
    # would 401 and the frontend's QueryCache.onError redirects to /login instead
    # (frontend/src/lib/query-client.ts) -- reaching "apps-page" at all proves the cookie
    # authenticated the initial REST calls.
    expect(page.locator("[data-testid='apps-page']")).to_be_visible(timeout=WS_CONNECT_TIMEOUT_MS)
    expect(page.locator("[data-testid='login-page']")).not_to_be_visible()

    # WebSocket: the connection indicator reaches "Connected" only once the WS handshake
    # (authorize_ws() in web/auth.py, gated pre-accept() on the same cookie) succeeds and the
    # server sends its 'connected' message (web/routes/ws.py).
    ws_indicator = page.locator("[data-testid='ws-indicator']")
    expect(ws_indicator.first).to_have_text("Connected", timeout=WS_CONNECT_TIMEOUT_MS)


def test_log_in_and_out_through_the_pages(page: Page, live_server_ws_auth: str) -> None:
    """A signed-out browser is sent to the login page, gets in with the password, and logs out again."""
    page.goto(live_server_ws_auth + "/apps")
    page.get_by_label("Username").fill(TEST_USERNAME)
    page.get_by_label("Password").fill(TEST_PASSWORD)
    page.get_by_role("button", name="Log in").click()
    expect(page.locator("[data-testid='apps-page']")).to_be_visible(timeout=WS_CONNECT_TIMEOUT_MS)

    page.get_by_test_id("nav-account").click()
    expect(page.get_by_role("heading", level=1)).to_have_text(f"Logged in as {TEST_USERNAME}")
    page.get_by_test_id("btn-log-out").click()
    expect(page.get_by_test_id("login-page")).to_be_visible()

    page.goto(live_server_ws_auth + "/apps")
    expect(page.get_by_test_id("login-page")).to_be_visible(timeout=WS_CONNECT_TIMEOUT_MS)
