"""Default-deny authentication gate for the web API.

Composes the auth pieces into the one precedence decision both halves of the gate use, the HTTP middleware and the
WebSocket handshake:

- :mod:`hassette.web.auth.store` - the account, sessions and API tokens on disk.
- :mod:`hassette.web.auth.service` - signing in, setting up and ending access.
- :mod:`hassette.web.auth.trusted_proxies` - ``trusted_proxies`` peer matching.
- :mod:`hassette.web.auth.session` - the session cookie, and bearer-header parsing.

:func:`resolve_auth_outcome` is the composition: a presented ``Authorization`` header is authoritative and fails closed
on any invalid form; peer trust and the session cookie apply only to a caller that presents no header at all. See
``design/specs/091-web-api-auth/design.md`` for the gate and ``design/specs/193-login-and-api-tokens/design.md`` for the
account, sessions and tokens.
"""

from dataclasses import dataclass

from starlette.requests import HTTPConnection
from starlette.websockets import WebSocket

from hassette.web.auth.service import get_web_auth
from hassette.web.auth.session import SESSION_COOKIE_NAME, extract_bearer_token
from hassette.web.auth.store import Credential
from hassette.web.auth.trusted_proxies import get_trusted_proxies, is_trusted_peer
from hassette.web.utils import peer_address


@dataclass(frozen=True)
class AuthOutcome:
    """Whether the caller is in, and how."""

    authenticated: bool

    credential: Credential | None = None
    """The session or API token that let the caller in."""

    trusted: bool = False
    """Whether the caller is in with no credential: through a trusted proxy, or because sign-in is off."""


REJECTED = AuthOutcome(authenticated=False)
TRUSTED = AuthOutcome(authenticated=True, trusted=True)


async def resolve_auth_outcome(connection: HTTPConnection) -> AuthOutcome:
    """Decide whether ``connection`` is authenticated, and by which mechanism.

    The single precedence decision behind both halves of the default-deny gate:
    :class:`~hassette.web.middleware.DefaultDenyMiddleware` for HTTP and :func:`authorize_ws` for the WebSocket
    handshake. ``BaseHTTPMiddleware`` only ever sees ``http``-scope requests and never runs for a WebSocket upgrade, so
    without one shared function the two would each carry their own copy of this ordering and could drift apart.

    **A presented credential is authoritative.** When an ``Authorization`` header is present at
    all, the bearer token decides the outcome on its own: a wrong token, an unrecognized scheme,
    and an empty value all fail closed, with no fall-through to peer trust or to a session cookie.
    Failing closed on a *malformed* header, not only a wrong one, is deliberate — a surprising 401
    to a misconfigured client beats a bypass a trusted peer could exploit, and the caller who sent
    the bad header is the one who can see the failure.

    **Ambient peer trust covers only callers presenting nothing.** With no ``Authorization``
    header, :func:`~hassette.web.auth.trusted_proxies.is_trusted_peer` runs first and the session
    cookie second. This is what lets one host serve both mechanisms at once: a browser behind a
    forward-auth proxy sends no ``Authorization`` header and is admitted by peer match with no
    Hassette login, while the CLI presents an API token that Hassette validates itself.

    Only a well-formed token or a session cookie needs the auth store, so a trusted proxy still gets in while the store
    can't be used.

    Args:
        connection: The incoming request or WebSocket. Only its peer address, headers, and cookies
            are read — never a client-suppliable forwarding header (see
            :func:`~hassette.web.auth.trusted_proxies.is_trusted_peer`).

    Raises:
        AuthStoreUnavailableError: The caller presented a token or a session, and the auth store can't check it.
    """
    # Header *presence*, not token validity, is what diverts away from the fallbacks below.
    # `extract_bearer_token` returns None for a missing header and for a malformed one alike, so
    # swapping this for `extract_bearer_token(...) is not None` would send exactly the malformed
    # cases back down to peer trust — reintroducing the bypass this ordering exists to close.
    if "authorization" in connection.headers:
        presented = extract_bearer_token(connection.headers)
        if presented is None:
            return REJECTED
        return outcome_for(await get_web_auth(connection.app.state).store.find_token(presented))

    if is_trusted_caller(connection):
        return TRUSTED

    session_id = connection.cookies.get(SESSION_COOKIE_NAME)
    if not session_id:
        return REJECTED
    return outcome_for(await get_web_auth(connection.app.state).store.find_session(session_id))


def outcome_for(credential: Credential | None) -> AuthOutcome:
    """The outcome of looking up a presented credential."""
    return REJECTED if credential is None else AuthOutcome(authenticated=True, credential=credential)


def is_trusted_caller(connection: HTTPConnection) -> bool:
    """Whether the caller is in with no credential: sign-in is off, or its peer is a trusted proxy.

    While sign-in is on, a caller that presents an ``Authorization`` header is judged on that alone, so it isn't
    trusted.
    """
    if not connection.app.state.hassette.config.web_api.auth_enabled:
        return True
    if "authorization" in connection.headers:
        return False
    client_address = peer_address(connection)
    return client_address is not None and is_trusted_peer(client_address, get_trusted_proxies(connection.app.state))


async def authorize_ws(websocket: WebSocket) -> AuthOutcome:
    """Authorization check for the WebSocket handshake, before ``accept()``.

    The WebSocket half of the default-deny gate. Delegates the precedence decision to :func:`resolve_auth_outcome`, the
    function :class:`~hassette.web.middleware.DefaultDenyMiddleware` calls for HTTP requests. With ``auth_enabled``
    off, every handshake is accepted, matching the HTTP middleware.

    An API token's use is recorded here. A session's isn't: that save is also what renews the browser's cookie, and a
    handshake can't carry the new cookie, so it's left for the browser's next request.

    Raises:
        AuthStoreUnavailableError: The caller presented a token or a session, and the auth store can't check it.
    """
    if not websocket.app.state.hassette.config.web_api.auth_enabled:
        return TRUSTED
    outcome = await resolve_auth_outcome(websocket)
    if outcome.credential is not None and outcome.credential.kind == "token":
        await get_web_auth(websocket.app.state).store.save_last_used(outcome.credential)
    return outcome
