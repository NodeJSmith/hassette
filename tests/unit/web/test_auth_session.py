"""Unit tests for the session cookie's ``Secure`` flag and for reading a bearer token."""

from unittest.mock import patch

from starlette.datastructures import Headers

from hassette.web.auth.session import extract_bearer_token, should_set_secure_cookie_flag
from hassette.web.auth.trusted_proxies import resolve_trusted_proxies


class TestExtractBearerToken:
    """Shared by DefaultDenyMiddleware (request.headers) and authorize_ws (websocket.headers) —
    both are the same Starlette Headers type, so one parser serves both call sites.
    """

    def test_valid_bearer_header_extracts_token(self) -> None:
        headers = Headers({"authorization": "Bearer the-real-token"})
        assert extract_bearer_token(headers) == "the-real-token"

    def test_missing_header_returns_none(self) -> None:
        assert extract_bearer_token(Headers({})) is None

    def test_wrong_scheme_returns_none(self) -> None:
        headers = Headers({"authorization": "Basic the-real-token"})
        assert extract_bearer_token(headers) is None

    def test_empty_token_returns_none(self) -> None:
        headers = Headers({"authorization": "Bearer "})
        assert extract_bearer_token(headers) is None

    def test_scheme_match_is_case_insensitive(self) -> None:
        headers = Headers({"authorization": "bearer the-real-token"})
        assert extract_bearer_token(headers) == "the-real-token"


class TestShouldSetSecureCookieFlag:
    async def test_trusted_peer_with_https_forwarded_proto_returns_true(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag("192.168.1.10", "https", trusted) is True

    async def test_trusted_peer_with_http_forwarded_proto_returns_false(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag("192.168.1.10", "http", trusted) is False

    async def test_trusted_peer_with_no_forwarded_proto_returns_false(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag("192.168.1.10", None, trusted) is False

    async def test_untrusted_peer_returns_false_regardless_of_forwarded_proto(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag("203.0.113.4", "https", trusted) is False

    async def test_forwarded_proto_check_is_case_insensitive(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag("192.168.1.10", "HTTPS", trusted) is True

    async def test_none_client_address_returns_false(self) -> None:
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        assert should_set_secure_cookie_flag(None, "https", trusted) is False

    async def test_calls_is_trusted_peer_rather_than_reimplementing_peer_matching(self) -> None:
        """Confirm the Secure-flag decision delegates to the shared trusted-peer matcher
        instead of a second, parallel IP/CIDR comparison.
        """
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        with patch("hassette.web.auth.session.is_trusted_peer", return_value=True) as mock_is_trusted:
            should_set_secure_cookie_flag("203.0.113.4", "https", trusted)

        mock_is_trusted.assert_called_once_with("203.0.113.4", trusted)

    async def test_untrusted_peer_forwarded_proto_header_value_never_consulted(self) -> None:
        """An untrusted peer's X-Forwarded-Proto must not even be read -- confirmed here by
        patching is_trusted_peer to return False and asserting the outcome is False regardless
        of how "convincing" the header value is.
        """
        trusted = await resolve_trusted_proxies(("192.168.1.10",))

        with patch("hassette.web.auth.session.is_trusted_peer", return_value=False):
            assert should_set_secure_cookie_flag("203.0.113.4", "https", trusted) is False
