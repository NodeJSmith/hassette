"""URL utilities for constructing Home Assistant API endpoints."""

import typing
from typing import NamedTuple

from yarl import URL

from hassette.exceptions import BaseUrlRequiredError, IPV6NotSupportedError, SchemeRequiredInBaseUrlError

if typing.TYPE_CHECKING:
    from hassette.config.config import HassetteConfig


class BaseUrlParts(NamedTuple):
    """The parts of ``base_url`` that Home Assistant endpoint URLs are built from."""

    scheme: str
    host: str
    port: int | None
    path_prefix: str
    """Percent-encoded path with no trailing literal slash; ``""`` when base_url has no path or a lone ``/``.

    Kept encoded so a ``%2F`` inside a segment is not turned into a path separator.
    """


def _parse_and_normalize_url(config: "HassetteConfig") -> BaseUrlParts:
    """Parse base_url into the parts endpoint URLs are built from.

    Args:
        config: Hassette configuration containing base_url

    Returns:
        The scheme, host, explicit port, and path prefix. Query string and fragment are dropped.

    Raises:
        BaseUrlRequiredError: If base_url is not set in the configuration.
        IPV6NotSupportedError: If base_url contains an IPv6 address.
        SchemeRequiredInBaseUrlError: If base_url's scheme is missing, or not ``http`` or ``https``.
    """
    if not config.base_url:
        raise BaseUrlRequiredError(f"base_url must be set in the configuration, got: {config.base_url}")

    cleaned_url = config.base_url.strip().strip("'\"")
    yurl = URL(cleaned_url)

    # Checked before the host: yarl parses "homeassistant.local:8123" as scheme "homeassistant.local" with no host.
    if yurl.scheme not in ("http", "https"):
        raise SchemeRequiredInBaseUrlError(f"base_url must start with http:// or https://, got: {cleaned_url}")

    if yurl.host is None:
        raise BaseUrlRequiredError(f"base_url must include a valid hostname, got: {cleaned_url}")

    # yarl returns an IPv6 host without brackets; hostnames and IPv4 addresses never contain ":".
    if ":" in yurl.host:
        raise IPV6NotSupportedError(f"IPv6 addresses are not supported in base_url, got: {cleaned_url}")

    return BaseUrlParts(yurl.scheme, yurl.host, yurl.explicit_port, yurl.raw_path.rstrip("/"))


def _build_ha_url(config: "HassetteConfig", *, ws: bool = False) -> str:
    """Construct a Home Assistant API URL (REST or WebSocket)."""
    parts = _parse_and_normalize_url(config)
    scheme = parts.scheme
    if ws:
        scheme = "wss" if scheme == "https" else "ws"
    path = f"{parts.path_prefix}/api/websocket" if ws else f"{parts.path_prefix}/api/"
    return str(URL.build(scheme=scheme, host=parts.host, port=parts.port, path=path, encoded=True))


def build_ws_url(config: "HassetteConfig") -> str:
    """Construct the WebSocket URL for Home Assistant."""
    return _build_ha_url(config, ws=True)


def build_rest_url(config: "HassetteConfig") -> str:
    """Construct the REST API URL for Home Assistant."""
    return _build_ha_url(config)


def resolve_rest_path(rest_url: str, path: str) -> str:
    """Keep a root-relative raw REST path (``/api/...``) beneath the ``base_url`` path prefix.

    aiohttp resolves a root-relative path against the origin, which drops the prefix that
    ``rest_url`` carries. Relative and absolute URLs are returned unchanged, as is any path when
    there is no prefix.
    """
    if not path.startswith("/") or path.startswith("//"):
        return path

    base = URL(rest_url)
    prefix = base.raw_path.removesuffix("api/").rstrip("/")
    if not prefix:
        return path

    return f"{base.origin()}{prefix}{path}"
