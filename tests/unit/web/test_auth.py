"""Unit tests for the web API's default-deny auth gate composition: ``authorize_ws``'s
precedence between a presented bearer token, trusted-peer match, and a session cookie.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from starlette.datastructures import Headers

from hassette.testing.config import WEB_API_TEST_TOKEN
from hassette.web.auth import authorize_ws
from hassette.web.auth.service import WebAuth
from hassette.web.auth.session import SESSION_COOKIE_NAME
from hassette.web.auth.store import LAST_USED_SAVE_SECONDS
from hassette.web.auth.trusted_proxies import EMPTY_TRUSTED_PROXY_SET, TrustedProxySet
from tests.support.web_auth import open_web_auth, patch_now, start_session
from tests.support.web_mocks import trusted_proxy_set

_WS_TRUSTED_PEER_IP = "203.0.113.5"
_WS_UNTRUSTED_PEER_IP = "198.51.100.9"
_WS_TRUSTED_SET = trusted_proxy_set(_WS_TRUSTED_PEER_IP)


@pytest.fixture
async def auth(tmp_path: Path) -> AsyncIterator[WebAuth]:
    web_auth = await open_web_auth(tmp_path)
    yield web_auth
    await web_auth.store.close()


def _make_websocket(
    auth: WebAuth,
    *,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    client_host: str | None = None,
    trusted: TrustedProxySet = EMPTY_TRUSTED_PROXY_SET,
    auth_enabled: bool = True,
) -> MagicMock:
    """Build the minimal WebSocket stand-in ``authorize_ws`` reads.

    ``trusted_proxies`` and ``auth`` are set explicitly rather than left to the MagicMock, whose
    auto-generated attributes are truthy and would silently stand in for a real trusted set.
    """
    ws = MagicMock()
    ws.app.state.trusted_proxies = trusted
    ws.app.state.auth = auth
    ws.app.state.hassette.config.web_api.auth_enabled = auth_enabled
    ws.headers = Headers(headers or {})
    ws.cookies = cookies or {}
    ws.client = SimpleNamespace(host=client_host) if client_host is not None else None
    return ws


class TestAuthorizeWsPrecedence:
    """`authorize_ws` applies the identical precedence `DefaultDenyMiddleware` applies to HTTP:
    a presented `Authorization` header is always validated and fails closed, and peer trust
    covers only a handshake that presents no header at all.

    Non-browser clients (CLI, scripts) attach `Authorization: Bearer <token>` at WebSocket connect
    time, so the same forward-auth-proxy deployment that motivates the HTTP ordering reaches this
    function too. Divergence between the two would leave the WS handshake as the bypass.
    """

    async def test_correct_bearer_token_from_trusted_peer_accepts(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth,
            headers={"authorization": f"Bearer {WEB_API_TEST_TOKEN}"},
            client_host=_WS_TRUSTED_PEER_IP,
            trusted=_WS_TRUSTED_SET,
        )

        assert (await authorize_ws(ws)).authenticated

    async def test_wrong_bearer_token_from_trusted_peer_rejects(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth,
            headers={"authorization": "Bearer wrong-token"},
            client_host=_WS_TRUSTED_PEER_IP,
            trusted=_WS_TRUSTED_SET,
        )

        assert not (await authorize_ws(ws)).authenticated

    async def test_unrecognized_scheme_from_trusted_peer_rejects(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth,
            headers={"authorization": f"Basic {WEB_API_TEST_TOKEN}"},
            client_host=_WS_TRUSTED_PEER_IP,
            trusted=_WS_TRUSTED_SET,
        )

        assert not (await authorize_ws(ws)).authenticated

    async def test_empty_bearer_value_from_trusted_peer_rejects(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth,
            headers={"authorization": "Bearer "},
            client_host=_WS_TRUSTED_PEER_IP,
            trusted=_WS_TRUSTED_SET,
        )

        assert not (await authorize_ws(ws)).authenticated

    async def test_no_authorization_header_from_trusted_peer_accepts(self, auth: WebAuth) -> None:
        ws = _make_websocket(auth, client_host=_WS_TRUSTED_PEER_IP, trusted=_WS_TRUSTED_SET)

        assert (await authorize_ws(ws)).authenticated

    async def test_untrusted_peer_with_correct_bearer_token_accepts(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth, headers={"authorization": f"Bearer {WEB_API_TEST_TOKEN}"}, client_host=_WS_UNTRUSTED_PEER_IP
        )

        assert (await authorize_ws(ws)).authenticated

    async def test_untrusted_peer_with_valid_cookie_accepts(self, auth: WebAuth) -> None:
        """The browser path: no `Authorization` header, no peer match, valid session cookie."""
        ws = _make_websocket(
            auth,
            cookies={SESSION_COOKIE_NAME: await start_session(auth)},
            client_host=_WS_UNTRUSTED_PEER_IP,
        )

        assert (await authorize_ws(ws)).authenticated

    async def test_wrong_bearer_token_does_not_fall_back_to_valid_cookie(self, auth: WebAuth) -> None:
        ws = _make_websocket(
            auth,
            headers={"authorization": "Bearer wrong-token"},
            cookies={SESSION_COOKIE_NAME: await start_session(auth)},
            client_host=_WS_UNTRUSTED_PEER_IP,
        )

        assert not (await authorize_ws(ws)).authenticated

    async def test_untrusted_peer_with_no_credential_rejects(self, auth: WebAuth) -> None:
        ws = _make_websocket(auth, client_host=_WS_UNTRUSTED_PEER_IP)

        assert not (await authorize_ws(ws)).authenticated

    async def test_auth_disabled_accepts_a_wrong_bearer_token(self, auth: WebAuth) -> None:
        """`auth_enabled=False` short-circuits before any of the above, unchanged."""
        ws = _make_websocket(
            auth,
            headers={"authorization": "Bearer wrong-token"},
            client_host=_WS_UNTRUSTED_PEER_IP,
            auth_enabled=False,
        )

        assert (await authorize_ws(ws)).authenticated

    async def test_only_a_tokens_use_is_saved(self, auth: WebAuth) -> None:
        """Saving a session's use is what renews its cookie, which a handshake can't carry. If the handshake saved it,
        a browser whose first request is always the WebSocket would be signed out 30 days after signing in.
        """
        with patch_now(offset=-LAST_USED_SAVE_SECONDS):
            session_id = await start_session(auth)
        await authorize_ws(_make_websocket(auth, cookies={SESSION_COOKIE_NAME: session_id}))
        await authorize_ws(_make_websocket(auth, headers={"authorization": f"Bearer {WEB_API_TEST_TOKEN}"}))

        session = await auth.store.find_session(session_id)
        assert session is not None
        assert await auth.store.save_last_used(session), "still due"
        [token] = await auth.store.list_tokens()
        assert token.last_used_at is not None
