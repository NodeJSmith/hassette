"""CLI target and credential resolution.

Decides *where* the CLI connects (:func:`resolve_server_target`), *which* bearer credential, if any, it may
attach (:func:`resolve_cli_auth_token`), and whether it checks TLS certificates (:func:`resolve_connection`,
which puts all three together). Kept out of ``cli/client.py`` because that module already mixes transport,
error rendering, and app-routing concerns. Resolution reads the config and the saved logins, never the
network, so it's testable without an HTTP client.

Nothing here takes ``CLIContext``: it is a cyclopts-only carrier type built by the meta launcher, and taking it
here would make these functions untestable without fabricating one.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from yarl import URL

from hassette.cli.exceptions import (
    CredentialResolutionError,
    ServerUrlApiSuffixError,
    ServerUrlHostRequiredError,
    ServerUrlParseError,
    ServerUrlSchemeRequiredError,
)
from hassette.cli.logins import load_logins, logins_path
from hassette.config.config import HassetteConfig
from hassette.utils.net_utils import format_host, is_loopback_host, substitute_host

ALLOWED_SCHEMES = ("http", "https")
"""URL schemes an explicit ``server_url`` may use."""

API_PATH_SUFFIX = "/api"
"""Path suffix a ``server_url`` must not carry, since every command path already starts with it."""

CLI_AUTH_TOKEN_ENV = "HASSETTE__CLI__AUTH_TOKEN"  # noqa: S105 — an env var name, not a hardcoded credential
"""Environment spelling of ``cli.auth_token``, named once because two modules print it."""

# Setting identifiers for the credential chain, one constant per source. Each name is read from
# two places that must agree: the resolver builds it into the ResolvedCredential source string
# via _format_source(), and the matching CredentialSource entry exposes it to
# credential_source_names(). Spelling it once means renaming a setting is a single edit rather
# than two lines that can drift apart — the same guarantee credential_source_names() gives the
# aggregate message. The noqa markers below are S105 false positives: these are setting names,
# not credential values.
SOURCE_CLI_AUTH_TOKEN = "cli.auth_token"  # noqa: S105
SAVED_LOGIN_SOURCE = "hassette login"

AUTHORIZATION_CONFLICT_MESSAGE = (
    "server_url carries user:password credentials and a hassette token is also configured; "
    "a request can carry only one Authorization header. Remove one of them."
)
"""Raised when a server URL's userinfo (sent as Basic auth) would collide with a bearer token."""


@dataclass(frozen=True)
class ServerTarget:
    """The resolved connect target for a single CLI invocation."""

    base_url: str
    is_loopback: bool
    verify_ssl: bool

    @property
    def display_url(self) -> str:
        """``base_url`` with any ``user:password@`` userinfo removed, for printing.

        ``base_url`` keeps the userinfo because httpx sends it as Basic auth. Anything the CLI
        prints (stderr diagnostics, the JSON error envelope) uses this form instead, since that
        output is routinely captured in CI and service logs.
        """
        return str(URL(self.base_url).with_user(None))

    def without_tls_check(self) -> "ServerTarget":
        """A copy that skips TLS certificate checks."""
        return replace(self, verify_ssl=False)


@dataclass(frozen=True)
class CredentialInputs:
    """Everything a :class:`CredentialSource` resolver needs to attempt resolution."""

    config: HassetteConfig
    target: ServerTarget


@dataclass(frozen=True)
class ResolvedCredential:
    """A credential plus the human-facing name of the source it came from.

    ``source`` exists so an auth failure can say *which* credential was sent, not just that one
    was. It is built by the resolver that produced the value, so it can say more than the
    generic setting name.

    Every entry in :data:`CREDENTIAL_SOURCES` names itself as ``<setting> (<qualifier>)`` via
    :func:`_format_source`, so the strings read the same when spliced mid-sentence into an
    auth-failure message. The qualifier carries whatever the setting name alone leaves
    out: the file a saved login is in, or the equivalent environment variable.
    """

    # repr=False keeps the plaintext credential out of any traceback or debugger frame dump that
    # renders this object; only ``source`` is ever safe to display.
    token: str = field(repr=False)
    source: str
    verify_ssl: bool = True
    """False for a login saved with ``--no-verify-ssl``, whose commands skip TLS certificate checks too."""


@dataclass(frozen=True)
class CredentialSource:
    """One entry in the credential precedence chain.

    ``name`` is the bare setting identifier with no qualifier. The resolved-credential strings
    built by :func:`_format_source` name one concrete source, whereas a message that reports
    *nothing* resolved has to list the whole chain. Deriving that list from this field (see
    :func:`credential_source_names`) keeps it from drifting when a source is added, renamed,
    or reordered here.
    """

    name: str
    resolve: Callable[[CredentialInputs], ResolvedCredential | None]


def _blank_to_none(value: str | None) -> str | None:
    """Treat a blank/whitespace-only string the same as unset."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize(url: URL, path: str) -> URL:
    """Strip query/fragment and set ``path``, without forcing an explicit '/' onto a bare origin.

    Calling ``URL.with_path("/")`` on a URL that never had an explicit path (e.g. ``http://h:8126``)
    forces a trailing slash to render that wasn't there before. Only calling ``with_path`` when the
    target path actually differs avoids that — a no-op comparison is cheap and keeps a bare origin
    bare.
    """
    normalized = url.with_query(None).with_fragment(None)
    if normalized.path != path:
        normalized = normalized.with_path(path)
    return normalized


def _resolve_explicit_target(raw_url: str, *, verify_ssl: bool) -> ServerTarget:
    """Parse and normalize an explicitly supplied server URL (flag or config)."""
    cleaned = raw_url.strip().strip("'\"")
    try:
        yurl = URL(cleaned)
    except ValueError as exc:
        raise ServerUrlParseError(f"server_url could not be parsed: {cleaned} ({exc})") from exc

    if not yurl.scheme:
        raise ServerUrlSchemeRequiredError(f"server_url must include a scheme (http:// or https://), got: {cleaned}")
    if yurl.scheme not in ALLOWED_SCHEMES:
        raise ServerUrlSchemeRequiredError(
            f"server_url scheme must be http:// or https://, got {yurl.scheme!r} in: {cleaned}"
        )

    if not yurl.host:
        raise ServerUrlHostRequiredError(f"server_url must include a host, got: {cleaned}")

    stripped_path = yurl.path.rstrip("/")

    if stripped_path.endswith(API_PATH_SUFFIX):
        corrected_path = stripped_path.removesuffix(API_PATH_SUFFIX)
        corrected = str(_normalize(yurl, corrected_path))
        raise ServerUrlApiSuffixError(
            "server_url must not end in '/api' — command paths already start with /api "
            f"(e.g. {corrected}/api/health). Use {corrected!r} instead of {cleaned!r}."
        )

    normalized = _normalize(yurl, stripped_path)
    is_loopback = is_loopback_host(yurl.host)
    return ServerTarget(base_url=str(normalized), is_loopback=is_loopback, verify_ssl=verify_ssl)


def _resolve_derived_target(config: HassetteConfig, *, verify_ssl: bool) -> ServerTarget:
    """Derive the connect target from the server's own bind settings.

    Zero-config local path: always ``http://{host}:{port}`` built from the server's own bind settings.
    """
    host = format_host(config.web_api.host)
    port = config.web_api.port
    base_url = f"http://{host}:{port}"
    is_loopback = is_loopback_host(substitute_host(config.web_api.host))
    return ServerTarget(base_url=base_url, is_loopback=is_loopback, verify_ssl=verify_ssl)


def resolve_server_target(
    config: HassetteConfig, *, server_url_flag: str | None = None, verify_ssl_flag: bool | None = None
) -> ServerTarget:
    """Resolve the CLI's connect target.

    Precedence: ``server_url_flag`` -> ``config.cli.server_url`` -> the last server logged in to
    -> derived from ``web_api.host``/``web_api.port``. A blank/whitespace-only value at either of
    the first two tiers is treated as unset and falls through to the next.

    Raises:
        ServerUrlParseError: An explicit URL fails to parse (e.g. a non-numeric port or
            malformed IPv6 brackets).
        ServerUrlSchemeRequiredError: An explicit URL has no scheme, or a scheme other than
            ``http``/``https``.
        ServerUrlHostRequiredError: An explicit URL has an http/https scheme but no host
            (e.g. ``https:///foo``).
        ServerUrlApiSuffixError: An explicit URL's path ends in ``/api``.
        SavedLoginsError: The saved logins were needed and couldn't be read.
    """
    verify_ssl = verify_ssl_flag if verify_ssl_flag is not None else config.cli.verify_ssl

    raw_url = _blank_to_none(server_url_flag) or _blank_to_none(config.cli.server_url) or load_logins().default
    if raw_url is not None:
        return _resolve_explicit_target(raw_url, verify_ssl=verify_ssl)

    return _resolve_derived_target(config, verify_ssl=verify_ssl)


def _format_source(setting: str, qualifier: str) -> str:
    """Render a credential source as ``<setting> (<qualifier>)``.

    Every :data:`CREDENTIAL_SOURCES` resolver must build its source through this function, because sources are spliced
    mid-sentence into the auth-failure message and have to read the same way.

    Args:
        setting: The flag, config key, or path template; matches the :class:`CredentialSource` ``name``.
        qualifier: What the setting name leaves out, e.g. the file read or the env var alternative.
    """
    return f"{setting} ({qualifier})"


def header_safe_credential(value: str, source: str) -> ResolvedCredential:
    """Reject a credential value that is not safe for use as an HTTP header value.

    ``httpx.Client(headers={...})`` raises ``UnicodeEncodeError`` deep inside its constructor for
    a non-ASCII header value, before any of the CLI's error handling runs — a bare traceback for
    what is almost always a copy-paste mistake (a smart quote, an accented character) or the wrong
    file. Checking here, at the point a value is resolved, turns that into a clear usage error
    naming the offending source.
    """
    if not value.isascii() or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise CredentialResolutionError(
            f"Credential from {source} is not safe for use as an HTTP header value "
            "(must be ASCII with no control characters)."
        )
    return ResolvedCredential(token=value, source=source)


def _credential_from(value: str, source: str) -> ResolvedCredential | None:
    """Strip ``value``; blank means no credential, otherwise header-check it as coming from ``source``."""
    stripped = value.strip()
    if not stripped:
        return None
    return header_safe_credential(stripped, source)


def configured_credential(config: HassetteConfig) -> ResolvedCredential | None:
    """``cli.auth_token`` (or ``HASSETTE__CLI__AUTH_TOKEN``), which goes to whatever server a command targets."""
    token = config.cli.auth_token
    if token is None:
        return None
    return _credential_from(token.get_secret_value(), _format_source(SOURCE_CLI_AUTH_TOKEN, f"or {CLI_AUTH_TOKEN_ENV}"))


def _resolve_configured_token(inputs: CredentialInputs) -> ResolvedCredential | None:
    """The configured token, whatever the target."""
    return configured_credential(inputs.config)


def _resolve_saved_login(inputs: CredentialInputs) -> ResolvedCredential | None:
    """The login ``hassette login`` saved for this server. Never one saved for another server."""
    login = load_logins().get(inputs.target.base_url)
    if login is None:
        return None
    source = _format_source(SAVED_LOGIN_SOURCE, f"saved in {logins_path()}")
    return replace(header_safe_credential(login.token, source), verify_ssl=login.verify_ssl)


CREDENTIAL_SOURCES: tuple[CredentialSource, ...] = (
    CredentialSource(name=SOURCE_CLI_AUTH_TOKEN, resolve=_resolve_configured_token),
    CredentialSource(name=SAVED_LOGIN_SOURCE, resolve=_resolve_saved_login),
)
"""Credential precedence chain: a configured token wins, so setting one is never silently ignored.

``hassette login`` refuses while one is set, so a login never appears to work and then loses to it."""


def credential_source_names() -> str:
    """The credential sources' names in precedence order, comma-joined for use in a message.

    An auth failure that reports *nothing* resolved has to name the chain it walked, and that
    list is only useful if it matches the chain that actually ran. Deriving it here means a
    source added, renamed, or reordered in :data:`CREDENTIAL_SOURCES` updates every message
    that lists it, rather than leaving a hand-typed copy in another module to go stale.
    """
    return ", ".join(source.name for source in CREDENTIAL_SOURCES)


def resolve_cli_auth_token(config: HassetteConfig, target: ServerTarget) -> ResolvedCredential | None:
    """Resolve the bearer credential the CLI should attach to outgoing requests.

    Walks :data:`CREDENTIAL_SOURCES` in precedence order and returns the first that resolves.

    Returns:
        The resolved credential and the name of the source it came from, or ``None`` if no
        source has one. The CLI never generates a token itself, and a target with no credential
        still issues the request rather than failing before the network call
        (``trusted_proxies`` deployments need no bearer token at all).

    Raises:
        SavedLoginsError: The saved logins were needed and couldn't be read.
        CredentialResolutionError: A resolved credential value is not safe for use as an HTTP header (non-ASCII or
            containing control characters), or a credential resolved while ``target.base_url``
            carries ``user:password@`` userinfo (both would claim the single ``Authorization``
            header).
    """
    inputs = CredentialInputs(config=config, target=target)
    for source in CREDENTIAL_SOURCES:
        credential = source.resolve(inputs)
        if credential is not None:
            url = URL(target.base_url)
            if url.user is not None or url.password is not None:
                raise CredentialResolutionError(AUTHORIZATION_CONFLICT_MESSAGE)
            return credential
    return None


@dataclass(frozen=True)
class Connection:
    """Which server a client talks to, and what it sends to get in."""

    target: ServerTarget
    credential: ResolvedCredential | None
    insecure_source: str | None = None
    """What turned TLS certificate checks off, for a warning. ``None`` when they're on, or a flag on this command
    turned them off."""


def resolve_connection(
    config: HassetteConfig, *, server_url_flag: str | None = None, verify_ssl_flag: bool | None = None
) -> Connection:
    """Work out the server and credential for a command from its flags, the config and the saved logins.

    Raises:
        FatalError: The server's URL, the credential, or the file of saved logins can't be used.
    """
    target = resolve_server_target(config, server_url_flag=server_url_flag, verify_ssl_flag=verify_ssl_flag)
    return connection_with(target, resolve_cli_auth_token(config, target), verify_ssl_flag=verify_ssl_flag)


def connection_with(
    target: ServerTarget, credential: ResolvedCredential | None, *, verify_ssl_flag: bool | None = None
) -> Connection:
    """The connection for a credential, with certificate checks off if its login was saved that way.

    ``--verify-ssl`` or ``--no-verify-ssl`` on the command decides instead when given.
    """
    if verify_ssl_flag is not None:
        return Connection(target, credential)
    if not target.verify_ssl:
        return Connection(target, credential, "cli.verify_ssl = false in config")
    if credential is not None and not credential.verify_ssl:
        return Connection(target.without_tls_check(), credential, "saved by `hassette login --no-verify-ssl`")
    return Connection(target, credential)
