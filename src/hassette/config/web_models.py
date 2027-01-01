"""The ``[hassette.web_api]`` and ``[hassette.cli]`` settings: serving the web API, and reaching it."""

from hassette_wire import HassettePart
from pydantic import BaseModel, Field, SecretStr, field_validator

from hassette.config.classes import ExcludeExtrasMixin
from hassette.config.models import DEFAULT_WEB_API_PORT
from hassette.config.setting_ui import setting_ui


class WebApiConfig(ExcludeExtrasMixin, BaseModel):
    """Settings for the web server behind the web API and web UI, which always runs."""

    host: str = Field(default="0.0.0.0", json_schema_extra=setting_ui(HassettePart.WEB, "Listen address"))
    """The network address the web server listens on."""

    port: int = Field(
        default=DEFAULT_WEB_API_PORT, ge=1, le=65535, json_schema_extra=setting_ui(HassettePart.WEB, "Port")
    )
    """The port the web server listens on."""

    cors_origins: tuple[str, ...] = Field(
        default=("http://localhost:3000", "http://localhost:5173"),
        json_schema_extra=setting_ui(HassettePart.WEB, "Other sites allowed to call the API", unset="None"),
    )
    """Web addresses, other than the web UI's own, whose pages can call the API from a browser.

    Typically the UI dev server."""

    auth_enabled: bool = Field(default=True, json_schema_extra=setting_ui(HassettePart.WEB, "Require sign-in"))
    """Whether the web API needs a signed-in browser or an API token.

    A valid ``Authorization: Bearer <token>`` header, a valid session cookie, or a request whose
    peer matches ``trusted_proxies`` all satisfy this check. The two health probes, signing in,
    creating the account, and asking whether there is one are always reachable regardless of this
    setting. Defaults to ``True`` so a fresh install is protected with zero configuration.

    Disabling this requires ``host`` to be a loopback address — Hassette refuses to start with
    ``auth_enabled=False`` on a non-loopback ``host``, since that combination would serve an
    unauthenticated API to any network peer that can reach the port.
    """

    trusted_proxies: tuple[str, ...] = Field(
        default=(), json_schema_extra=setting_ui(HassettePart.WEB, "Addresses that skip sign-in", unset="None")
    )
    """Addresses that can open the web UI without signing in, such as a proxy with its own sign-in.

    Each entry is an IP, CIDR, or hostname compared against the raw ASGI ``scope["client"]`` peer
    address — never ``X-Forwarded-For`` or any other client-suppliable header. Intended for a
    forward-auth gateway sitting in front of Hassette (a Home Assistant add-on's ingress, or a
    self-managed reverse proxy with its own login) so that gateway's own authentication can stand
    in for Hassette's. Hostname entries are resolved via DNS at startup and re-resolved
    periodically. A hostname that doesn't resolve yet (a Compose sibling that hasn't started)
    doesn't block startup: it trusts no peer until a later refresh resolves it. A malformed entry
    or one matching the entire address space (``0.0.0.0/0``, ``::/0``) fails startup. Entry parsing
    and matching are implemented separately from this field declaration.

    A matching peer skips the bearer-token/session-cookie check only for requests that send no
    ``Authorization`` header. A request carrying that header is checked as an API token
    regardless of its peer, and a wrong or malformed header is rejected rather than falling back to
    this list — so one host can serve gateway-authenticated browsers and token-authenticated API
    clients at the same time.

    A matching peer also controls the account: it can create it, change its password, and make API tokens.
    """

    @field_validator("cors_origins")
    @classmethod
    def reject_wildcard_cors_origin(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject a wildcard CORS origin.

        ``CORSMiddleware`` is registered with ``allow_credentials=True`` as a hardcoded argument
        (``web/app.py``), not a configurable field. Combined with ``cors_origins=("*",)``, that
        would let any site make credentialed requests against the web API. This validator closes
        that misconfiguration at config load rather than leaving Starlette to reject it at
        request time with a confusing error.
        """
        if "*" in value:
            raise ValueError(
                'cors_origins may not contain "*" — combined with allow_credentials=True '
                "(hardcoded in web/app.py), a wildcard origin would allow any site to make "
                "credentialed requests against the web API."
            )
        return value


class CliConfig(ExcludeExtrasMixin, BaseModel):
    """CLI client connect target, TLS, and credential settings."""

    server_url: str | None = Field(
        default=None,
        json_schema_extra=setting_ui(HassettePart.CLI, "Server address", unset="Last hassette login, or this computer"),
    )
    """The address of the Hassette that the hassette command talks to.

    A full base URL: scheme, host, port, and optional path prefix. When unset, the CLI uses the server of
    the last ``hassette login``, or derives its target from ``web_api.host``/``web_api.port`` when there is none.
    """

    verify_ssl: bool = Field(
        default=True, json_schema_extra=setting_ui(HassettePart.CLI, "Check the server's certificate")
    )
    """Whether the hassette command checks an https server's certificate.

    Disable for a self-signed deployment.
    """

    auth_token: SecretStr | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.CLI, "Command line token", unset="Not set")
    )
    """The API token the hassette command sends, for scripts and containers.

    A person at a terminal runs ``hassette login`` instead, which refuses while this is set.

    Stored as a :class:`~pydantic.SecretStr` so the value is masked in logs, string representations, and the ``GET
    /api/config`` response. Unwrap with ``auth_token.get_secret_value()`` only at the point of use. Applies to any
    target.
    """
