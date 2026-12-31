"""The ``[hassette.web_api]`` and ``[hassette.cli]`` settings: serving the web API, and reaching it."""

from pathlib import Path

from hassette_wire import HassettePart
from pydantic import BaseModel, Field, SecretStr, field_validator

from hassette.config.classes import ExcludeExtrasMixin
from hassette.config.models import DEFAULT_WEB_API_PORT
from hassette.config.setting_ui import setting_ui


class WebApiConfig(ExcludeExtrasMixin, BaseModel):
    """Web API and UI server host, port, buffer, and feature-flag settings."""

    run: bool = Field(default=True, json_schema_extra=setting_ui(HassettePart.WEB, "Run the web server"))
    """Whether Hassette serves its web API, which the health check and web UI need."""

    run_ui: bool = Field(default=True, json_schema_extra=setting_ui(HassettePart.WEB, "Serve the web UI"))
    """Whether the web server also serves the web UI.

    Only used when run is True.
    """

    ui_hot_reload: bool = Field(
        default=False, json_schema_extra=setting_ui(HassettePart.WEB, "Reload the UI when its files change")
    )
    """Whether open pages reload when the web UI's files change, for people working on Hassette itself."""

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
    """Whether the web API needs a token or a signed-in browser.

    A valid ``Authorization: Bearer <token>`` header, a valid session cookie, or a request whose
    peer matches ``trusted_proxies`` all satisfy this check. ``GET /api/health/live``,
    ``GET /api/health/ready``, and ``POST /api/auth/session`` are always reachable regardless of
    this setting. Defaults to ``True`` so a fresh install is protected with zero configuration.

    Disabling this requires ``host`` to be a loopback address — Hassette refuses to start with
    ``auth_enabled=False`` on a non-loopback ``host``, since that combination would serve an
    unauthenticated API to any network peer that can reach the port.
    """

    auth_token: SecretStr | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.WEB, "Web sign-in token", unset="Not set")
    )
    """The token that signs a browser or a script in.

    Stored as a :class:`~pydantic.SecretStr` so the value is masked in logs, string
    representations, and the ``GET /api/config`` response. Unwrap with
    ``auth_token.get_secret_value()`` only at the point of use (comparing the ``Authorization``
    header, minting a session cookie).

    When ``None`` at startup, ``WebApiService`` resolves one in this order: an existing token file
    at ``token_file``, or a freshly generated ``secrets.token_urlsafe(32)`` value written there.
    This field carries either an explicit operator-configured value or the value resolved during
    startup — it is not itself responsible for token generation.
    """

    token_file: Path | None = Field(
        default=None,
        json_schema_extra=setting_ui(HassettePart.WEB, "Web sign-in token file", unset="In the data folder"),
    )
    """The file where Hassette keeps the token it makes when you don't set one.

    Absolute, or relative to the config file that sets it.
    Defaults to ``<data_dir>/.web_api_token``.

    Ignored when ``auth_token`` is configured, which wins over the file; Hassette logs a warning
    when both are set. Not to be confused with ``cli.token_file``, the credential the CLI *sends*
    to a target.
    """

    trusted_proxies: tuple[str, ...] = Field(
        default=(), json_schema_extra=setting_ui(HassettePart.WEB, "Addresses that skip sign-in", unset="None")
    )
    """Addresses that can open the web UI without a token, such as a proxy with its own sign-in.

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
    ``Authorization`` header. A request carrying that header is validated against ``auth_token``
    regardless of its peer, and a wrong or malformed header is rejected rather than falling back to
    this list — so one host can serve gateway-authenticated browsers and token-authenticated API
    clients at the same time.
    """

    session_ttl: int = Field(
        default=3600, gt=0, json_schema_extra=setting_ui(HassettePart.WEB, "Sign-in length", unit="seconds")
    )
    """How long one sign-in cookie lasts, renewed while you keep using the web UI.

    A cookie whose remaining lifetime has fallen below half of this TTL is replaced with a freshly minted cookie
    on the next request it authenticates (sliding renewal), so an actively used dashboard is never interrupted
    mid-session. This is the only revocation lever in the design: a leaked cookie stops working within
    ``session_ttl`` seconds of the moment it was minted, without requiring the operator to rotate ``auth_token``
    (which would invalidate every session and script at once).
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
        default=None, json_schema_extra=setting_ui(HassettePart.CLI, "Server address", unset="This computer")
    )
    """The address of the Hassette that the hassette command talks to.

    A full base URL: scheme, host, port, and optional path prefix. When unset, the CLI derives its target from
    ``web_api.host``/``web_api.port``.
    """

    verify_ssl: bool = Field(
        default=True, json_schema_extra=setting_ui(HassettePart.CLI, "Check the server's certificate")
    )
    """Whether the hassette command checks an https server's certificate.

    Disable for a self-signed deployment.
    """

    token_file: Path | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.CLI, "Command line token file", unset="Not set")
    )
    """A file holding the token the hassette command sends.

    Absolute, or relative to the config file that sets it. Applies to any target. To query the instance on
    this machine, point it at that server's ``web_api.token_file``
    (default ``<data_dir>/.web_api_token``); the CLI never reads that setting itself. A server with
    ``web_api.auth_token`` set never writes that file, so put that value in ``auth_token`` instead.
    """

    auth_token: SecretStr | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.CLI, "Command line token", unset="Not set")
    )
    """The token the hassette command sends.

    Stored as a :class:`~pydantic.SecretStr` so the value is masked in logs, string representations, and the ``GET
    /api/config`` response. Unwrap with ``auth_token.get_secret_value()`` only at the point of use. Applies to any
    target; the CLI never sends ``web_api.auth_token``.
    """
