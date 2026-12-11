"""Comprehensive tests for URL utility functions."""

import pytest
from pydantic import SecretStr

from hassette.config.config import HassetteConfig
from hassette.exceptions import BaseUrlRequiredError, IPV6NotSupportedError, SchemeRequiredInBaseUrlError
from hassette.testing.config import TEST_TOKEN
from hassette.utils.url_utils import _parse_and_normalize_url, build_rest_url, build_ws_url, resolve_rest_path


def make_config(base_url: str) -> HassetteConfig:
    """Create a test configuration with the given base_url."""
    config = HassetteConfig.model_construct(_fields_set=set())
    config.token = SecretStr(TEST_TOKEN)
    config.base_url = base_url
    return config


def test_basic_http_with_explicit_port():
    """Test URL construction with explicit HTTP scheme and port."""
    config = make_config("http://localhost:8123")

    assert build_ws_url(config) == "ws://localhost:8123/api/websocket"
    assert build_rest_url(config) == "http://localhost:8123/api/"


def test_https_scheme_conversion():
    """Test that HTTPS scheme correctly converts to WSS for WebSocket URLs."""
    config = make_config("https://example.com")

    assert build_ws_url(config) == "wss://example.com/api/websocket"
    assert build_rest_url(config) == "https://example.com/api/"


def test_custom_port_in_url_is_used():
    """Test that a port specified in the URL is used for both URLs."""
    config = make_config("http://example.com:9000")

    assert build_ws_url(config) == "ws://example.com:9000/api/websocket"
    assert build_rest_url(config) == "http://example.com:9000/api/"


def test_https_with_custom_port():
    """Test HTTPS URL with custom port."""
    config = make_config("https://hass.example.com:8443")

    assert build_ws_url(config) == "wss://hass.example.com:8443/api/websocket"
    assert build_rest_url(config) == "https://hass.example.com:8443/api/"


@pytest.mark.parametrize(
    ("input_url", "expected_rest", "expected_ws"),
    [
        ("http://ha.local:8123/", "http://ha.local:8123/api/", "ws://ha.local:8123/api/websocket"),
        ("http://supervisor/core", "http://supervisor/core/api/", "ws://supervisor/core/api/websocket"),
        ("http://supervisor/core/", "http://supervisor/core/api/", "ws://supervisor/core/api/websocket"),
        (
            "https://example.com/ha/proxy",
            "https://example.com/ha/proxy/api/",
            "wss://example.com/ha/proxy/api/websocket",
        ),
        (
            "https://example.com:8443/ha//",
            "https://example.com:8443/ha/api/",
            "wss://example.com:8443/ha/api/websocket",
        ),
        ("http://h/my%20ha", "http://h/my%20ha/api/", "ws://h/my%20ha/api/websocket"),
        ("http://h/tenant%2Fblue", "http://h/tenant%2Fblue/api/", "ws://h/tenant%2Fblue/api/websocket"),
        ("http://h/tenant%2Fblue%2F", "http://h/tenant%2Fblue%2F/api/", "ws://h/tenant%2Fblue%2F/api/websocket"),
        ("http://supervisor/core?x=1#frag", "http://supervisor/core/api/", "ws://supervisor/core/api/websocket"),
    ],
)
def test_base_url_path_becomes_endpoint_prefix(input_url: str, expected_rest: str, expected_ws: str):
    """A path in base_url prefixes both endpoints; a lone or trailing slash adds nothing."""
    config = make_config(input_url)

    assert build_rest_url(config) == expected_rest
    assert build_ws_url(config) == expected_ws


@pytest.mark.parametrize(
    ("input_url", "expected_port"),
    [
        ("http://test.local", None),
        ("https://test.local", None),
        ("http://192.168.1.1", None),
        ("http://localhost:8000", 8000),
        ("http://127.0.0.1:8000", 8000),
    ],
)
def test_no_port_added_if_not_provided(input_url: str, expected_port: int | None):
    """Test that no port is added if not provided in the URL."""
    config = make_config(input_url)

    assert _parse_and_normalize_url(config).port == expected_port


@pytest.mark.parametrize(
    ("input_url", "expected_ws_scheme", "expected_rest_scheme"),
    [
        ("http://test.local", "ws", "http"),
        ("https://test.local", "wss", "https"),
    ],
)
def test_scheme_conversion_parametrized(input_url: str, expected_ws_scheme: str, expected_rest_scheme: str):
    """Test scheme conversion with various input schemes."""
    config = make_config(input_url)

    ws_url = build_ws_url(config)
    rest_url = build_rest_url(config)

    assert ws_url.startswith(f"{expected_ws_scheme}://")
    assert rest_url.startswith(f"{expected_rest_scheme}://")


@pytest.mark.parametrize(("func"), [build_ws_url, build_rest_url])
def test_config_with_empty_base_url_raises(func):
    """Test that an exception is raised for URLs without schemes."""
    config = make_config("")

    with pytest.raises(BaseUrlRequiredError):
        func(config)


@pytest.mark.parametrize(("func"), [build_ws_url, build_rest_url])
@pytest.mark.parametrize(
    "ipv6_url",
    ["http://[::1]:8123", "http://[2001:db8:0:0:1:0:0:1]:8123", "'http://[2001:db8::1]'"],
    ids=["compressed", "uncompressed", "quoted"],
)
def test_ipv6_address(func, ipv6_url):
    """Every IPv6 host is rejected, compressed or not."""
    config = make_config(ipv6_url)

    with pytest.raises(IPV6NotSupportedError):
        func(config)


def test_double_colon_outside_host_is_accepted():
    """A "::" in the path or query is not mistaken for an IPv6 address."""
    config = make_config("http://homeassistant:8123/ha::proxy?x=::")

    assert build_rest_url(config) == "http://homeassistant:8123/ha::proxy/api/"


@pytest.mark.parametrize(("func"), [build_ws_url, build_rest_url])
@pytest.mark.parametrize(
    "input_url",
    ["example.com", "homeassistant.local:8123", "wss://ha.example.com", "ws://ha:8123", "ftp://ha:8123"],
    ids=["no-scheme", "host-port-no-scheme", "wss", "ws", "ftp"],
)
def test_missing_or_non_http_scheme_raises_exception(func, input_url: str):
    """A base_url without an http or https scheme is rejected instead of building a plaintext WebSocket URL."""
    config = make_config(input_url)

    with pytest.raises(SchemeRequiredInBaseUrlError):
        func(config)


@pytest.mark.parametrize(
    ("input_url", "expected_scheme", "expected_host", "expected_port"),
    [
        ('"http://homeassistant:8123"', "http", "homeassistant", 8123),
        ("'http://homeassistant:8123'", "http", "homeassistant", 8123),
        ('" http://homeassistant:8123 "', "http", "homeassistant", 8123),
        ("' http://homeassistant:8123 '", "http", "homeassistant", 8123),
        ('"https://example.com"', "https", "example.com", None),
        ("'https://example.com'", "https", "example.com", None),
    ],
)
def test_quoted_urls_are_stripped(input_url: str, expected_scheme: str, expected_host: str, expected_port: int | None):
    """Test that literal quote characters wrapping a URL are stripped before parsing."""
    config = make_config(input_url)

    parts = _parse_and_normalize_url(config)

    assert parts.scheme == expected_scheme
    assert parts.host == expected_host
    assert parts.port == expected_port


@pytest.mark.parametrize(
    ("rest_url", "path", "expected"),
    [
        ("http://ha:8123/api/", "/api/thing", "/api/thing"),
        ("http://ha:8123/api/", "states/x", "states/x"),
        ("https://example.com/ha/api/", "/api/thing", "https://example.com/ha/api/thing"),
        ("https://example.com/ha/api/", "/api/thing?a=1", "https://example.com/ha/api/thing?a=1"),
        ("https://example.com/ha/api/", "states/x", "states/x"),
        ("https://example.com:8443/t%2Fb/api/", "/local/x", "https://example.com:8443/t%2Fb/local/x"),
        ("https://example.com/ha/api/", "https://other.test/api/x", "https://other.test/api/x"),
    ],
)
def test_resolve_rest_path_keeps_root_relative_paths_under_prefix(rest_url: str, path: str, expected: str):
    """A root-relative raw REST path stays under the base_url prefix; other forms pass through."""
    assert resolve_rest_path(rest_url, path) == expected
