"""The session cookie, and reading a caller's bearer token.

The cookie holds a random session id; ``AuthStore`` keeps its hash and decides whether it still works. Nothing is
signed, because an id nobody can guess needs no signature.
"""

from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import Response

from hassette.web.auth.store import SESSION_LIFETIME_SECONDS
from hassette.web.auth.trusted_proxies import TrustedProxySet, is_trusted_peer
from hassette.web.utils import peer_address

SESSION_COOKIE_NAME = "hassette_session"
"""Name of the ``HttpOnly`` session cookie ``POST /api/auth/session`` sets."""


def extract_bearer_token(headers: Headers) -> str | None:
    """Parse an ``Authorization: Bearer <token>`` header out of ``headers``.

    Takes Starlette :class:`~starlette.datastructures.Headers`, the type of both ``Request.headers``
    and ``WebSocket.headers``.

    Args:
        headers: The incoming request's or WebSocket's headers.

    Returns:
        The token value if the ``Authorization`` header is present and shaped
        ``"Bearer <token>"`` with a non-empty token; ``None`` if the header is absent, uses a
        different scheme, or the token portion is empty.
    """
    header = headers.get("authorization")
    if header is None:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value:
        return None
    return value


def set_session_cookie(
    response: Response, connection: HTTPConnection, session_id: str, trusted: TrustedProxySet
) -> None:
    """Write the session cookie onto ``response``, good for ``SESSION_LIFETIME_SECONDS`` from now.

    The single writer of the session cookie: signing in and the middleware's renewal both call it, so its attributes
    can't drift between the two. The ``Secure`` flag comes from :func:`should_set_secure_cookie_flag`, fed the raw peer
    address and ``X-Forwarded-Proto`` of ``connection``.
    """
    secure = should_set_secure_cookie_flag(
        peer_address(connection), connection.headers.get("x-forwarded-proto"), trusted
    )
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_id,
        max_age=SESSION_LIFETIME_SECONDS,
        httponly=True,
        samesite="strict",
        secure=secure,
    )


def clear_session_cookie(response: Response) -> None:
    """Tell the browser to forget its session cookie."""
    response.delete_cookie(SESSION_COOKIE_NAME, httponly=True, samesite="strict")


def sets_session_cookie(response: Response) -> bool:
    """Whether ``response`` already sets or clears the session cookie."""
    return any(value.startswith(f"{SESSION_COOKIE_NAME}=") for value in response.headers.getlist("set-cookie"))


def should_set_secure_cookie_flag(
    client_address: str | None,
    forwarded_proto: str | None,
    trusted: TrustedProxySet,
) -> bool:
    """Decide whether a minted session cookie should carry the ``Secure`` flag.

    Calls :func:`~hassette.web.auth.trusted_proxies.is_trusted_peer` on the raw peer address first —
    the identical trusted-peer check the auth-bypass decision already performs, reused here rather
    than duplicated. Only when that peer is trusted does this function even look at
    ``forwarded_proto``; an untrusted peer's ``X-Forwarded-Proto`` is never consulted for anything,
    since it is a client-suppliable header value uvicorn never verifies.

    Args:
        client_address: The raw ASGI peer address (``scope["client"][0]`` /
            ``Request.client.host``), or ``None`` if unavailable.
        forwarded_proto: The request's ``X-Forwarded-Proto`` header value, or ``None`` if absent.
        trusted: The current resolved trusted-proxy set (see
            :func:`~hassette.web.auth.trusted_proxies.resolve_trusted_proxies`).

    Returns:
        ``True`` only when ``client_address`` matches ``trusted`` AND ``forwarded_proto`` is
        ``"https"`` (case-insensitive); ``False`` in every other case, including an untrusted
        peer regardless of ``forwarded_proto``'s value.
    """
    if client_address is None:
        return False
    if not is_trusted_peer(client_address, trusted):
        return False
    return forwarded_proto is not None and forwarded_proto.lower() == "https"
