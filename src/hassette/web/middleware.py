"""Default-deny ASGI middleware for the Hassette Web API.

A single :class:`DefaultDenyMiddleware` gates every route under the ``/api/`` prefix. It delegates
the auth decision itself to :func:`~hassette.web.auth.resolve_auth_outcome`, shared with
:func:`~hassette.web.auth.authorize_ws` so the HTTP and WebSocket halves of the gate cannot drift:
a presented ``Authorization`` header is validated and fails closed, and trusted-peer match
(:func:`~hassette.web.auth.trusted_proxies.is_trusted_peer`) then session cookie
(:class:`~hassette.web.auth.store.AuthStore`) apply only when no header was presented.

:data:`EXEMPT_ROUTES` bypass the auth decision entirely. Two response-side behaviors apply
regardless of which branch let a request through: sliding session-cookie renewal and coalesced
failed-auth counting — this is why the middleware is a
:class:`~starlette.middleware.base.BaseHTTPMiddleware` rather than a raw ASGI middleware, per
design.md's Architecture → Middleware and routing.

See ``design/specs/091-web-api-auth/design.md`` (Architecture → Middleware and routing) for the gate, and
``design/specs/193-login-and-api-tokens/design.md`` for the account, sessions and tokens it checks.
"""

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from logging import getLogger

from hassette_wire import ProblemCode
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response

from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.web.auth import TRUSTED, resolve_auth_outcome
from hassette.web.auth.service import get_web_auth
from hassette.web.auth.session import SESSION_COOKIE_NAME, set_session_cookie, sets_session_cookie
from hassette.web.auth.trusted_proxies import get_trusted_proxies
from hassette.web.errors import auth_store_unavailable_response, problem_response
from hassette.web.utils import peer_address_or_unknown

LOGGER = getLogger(__name__)

API_PREFIX = "/api"
"""URL prefix every API router is mounted under.

Defined here, next to the default-deny gate that enforces it, so :data:`GATED_PREFIX` and
:data:`EXEMPT_ROUTES` cannot drift from the mount point; ``hassette.web.app`` imports it to mount
the routers and derive ``SpaPathConvertor.regex``.
"""

GATED_PREFIX = f"{API_PREFIX}/"
"""Only requests whose path starts with this prefix are subject to default-deny.

Everything else — the SPA shell, ``/assets`` — is served by the same app but stays
reachable with no credential, because the login view lives in that bundle. See design.md's
Architecture → Middleware and routing for why this is load-bearing, not an optimization.
"""

EXEMPT_ROUTES = frozenset(
    {
        ("GET", f"{API_PREFIX}/health/live"),
        ("GET", f"{API_PREFIX}/health/ready"),
        ("GET", f"{API_PREFIX}/auth/status"),
        ("POST", f"{API_PREFIX}/auth/setup"),
        ("POST", f"{API_PREFIX}/auth/session"),
    }
)
"""The only routes that bypass the trusted-peer/bearer/cookie checks entirely.

Deliberately excludes ``/api/docs`` and ``/api/openapi.json``, so the API schema is not readable without auth.
"""

FAILED_AUTH_THRESHOLD = 10
"""Number of failed-auth (401) responses from one source within the window that triggers one
coalesced WARN."""

FAILED_AUTH_WINDOW_SECONDS = 300
"""Sliding window, in seconds, over which :data:`FAILED_AUTH_THRESHOLD` is evaluated (5 minutes)."""

MAX_TRACKED_SOURCES = 1024
"""Upper bound on distinct source addresses held by :class:`FailedAuthTracker` at once.

The tracker is a logging aid, not a control (``PasswordGate`` is what limits wrong passwords), so
discarding the least-recently-touched source under pressure is preferable to unbounded growth driven
by an unauthenticated peer that varies its source address across requests (e.g. sweeping an IPv6 /64).
"""


@dataclass
class _SourceAttempts:
    """Bounded record of one source's recent failed-auth attempts.

    ``timestamps`` is a ring buffer capped at :data:`FAILED_AUTH_THRESHOLD` entries. The tracker
    only ever asks "did the last ``FAILED_AUTH_THRESHOLD`` attempts all land inside the window?",
    so a timestamp older than that is unreachable by any question the tracker can pose and the
    deque drops it for free. This cap is what keeps both retained memory and per-request work
    constant for a source under sustained load — an unbounded list makes each
    :meth:`FailedAuthTracker.record` O(attempts so far) and a burst O(n^2) overall, which one
    unauthenticated peer can aim at the shared event loop.

    Mutated in place rather than replaced. The whole point of a fixed-size ring buffer is to avoid
    the per-request copy, so the usual copy-on-write preference is inverted here deliberately.
    """

    timestamps: deque[float] = field(default_factory=lambda: deque(maxlen=FAILED_AUTH_THRESHOLD))
    warned: bool = False
    """Whether the WARN has already fired for the burst currently in progress.

    Re-armed as soon as the in-window count falls back below the threshold, so a peer that goes
    quiet and later resumes gets a fresh warning rather than permanent silence. See
    :meth:`FailedAuthTracker.record` for where the re-arm check actually happens — it must run
    before the current attempt is appended, not after.
    """


class FailedAuthTracker:
    """Coalesced failed-auth counter, keyed by source peer address.

    Bounded on both axes an unauthenticated peer controls:

    - **Across sources** — the number of distinct addresses held at once is capped at
      :data:`MAX_TRACKED_SOURCES` via least-recently-touched eviction, and any source whose most
      recent attempt has aged out of the window is dropped entirely. A peer varying its address
      per request (cheap over an IPv6 /64) cannot grow the dict without bound.
    - **Within one source** — see :class:`_SourceAttempts`. Constant memory and constant work per
      request regardless of how many attempts that source has already made.

    Emits exactly one WARN the moment a source's in-window attempt count *reaches* the threshold —
    not one per attempt, and not a repeat for every attempt past it. The counter never rejects or
    throttles anything; ``PasswordGate`` limits wrong passwords.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._attempts: OrderedDict[str, _SourceAttempts] = OrderedDict()
        self._clock = clock

    def record(self, source: str) -> None:
        """Count one failed auth attempt from ``source``, warning if it brings the burst to the threshold."""
        now = self._clock()
        window_start = now - FAILED_AUTH_WINDOW_SECONDS

        state = self._touch_source(source, window_start)

        # Re-arm while the *pre-attempt* survivor count is still below threshold — this must
        # happen before the append below. ``timestamps`` is a ``maxlen``-bounded deque, so once a
        # source has ever made FAILED_AUTH_THRESHOLD attempts, its length pins at exactly that
        # value after every future append. Checking post-append length can therefore never observe
        # a dip below threshold; it would only ever see 0 survivors (full staleness) or the cap.
        if len(state.timestamps) < FAILED_AUTH_THRESHOLD:
            state.warned = False

        state.timestamps.append(now)
        self._enforce_source_bounds(window_start)

        if len(state.timestamps) >= FAILED_AUTH_THRESHOLD and not state.warned:
            state.warned = True
            LOGGER.warning(
                "%d failed auth attempts from %s in the last %d seconds",
                FAILED_AUTH_THRESHOLD,
                source,
                FAILED_AUTH_WINDOW_SECONDS,
            )

    def _touch_source(self, source: str, window_start: float) -> _SourceAttempts:
        """Return ``source``'s state, moved to the LRU end, with attempts older than ``window_start`` dropped.

        Also moves ``source`` to the end of ``_attempts``, which is what makes the dict
        LRU-ordered. :meth:`_evict_stale_sources` depends on that ordering — do not drop the
        ``move_to_end`` call without reading its docstring first.

        Deliberately does not append the new attempt — the caller needs the survivor count in
        this pre-append state to decide whether to re-arm the warning latch.
        """
        state = self._attempts.get(source)
        if state is None:
            state = _SourceAttempts()
            self._attempts[source] = state  # a fresh key lands at the end already
        else:
            self._attempts.move_to_end(source)

        # Drop attempts that have aged out of the window. This is a *time* bound and is separate
        # from the deque's own maxlen, which is a *count* bound — the deque cannot know that an
        # entry it still has room for is too old to count toward the threshold.
        while state.timestamps and state.timestamps[0] < window_start:
            state.timestamps.popleft()
        return state

    def _enforce_source_bounds(self, window_start: float) -> None:
        """Keep the number of tracked sources bounded: drop aged-out ones, then cap the rest."""
        self._evict_stale_sources(window_start)
        while len(self._attempts) > MAX_TRACKED_SOURCES:
            self._attempts.popitem(last=False)

    def _evict_stale_sources(self, window_start: float) -> None:
        """Drop every source whose most recent attempt has aged out of the window.

        The dict is LRU-ordered — :meth:`_touch_source` moves each touched source to the end — so stale
        sources cluster at the front and the scan can stop at the first live one. That makes this
        O(1) amortized instead of the full walk of up to :data:`MAX_TRACKED_SOURCES` entries that
        a per-request comprehension over the whole dict would cost.

        The just-touched source is safe: it sits at the end with a timestamp of ``now``, so the
        loop stops before reaching it (and stops immediately when it is the only entry).
        """
        while self._attempts:
            oldest = next(iter(self._attempts))
            state = self._attempts[oldest]
            if state.timestamps and state.timestamps[-1] >= window_start:
                return
            del self._attempts[oldest]


def failed_auth_tracker(connection: HTTPConnection) -> FailedAuthTracker:
    """The app's one ``FailedAuthTracker``, which ``create_fastapi_app`` stores on ``app.state``.

    The HTTP gate and the ``/ws`` handshake feed this one tally, so a browser's rejected reconnect counts twice:
    the handshake, then the web UI's confirming REST request.
    """
    return connection.app.state.failed_auth


def unauthorized_response() -> JSONResponse:
    """The 401 ``NOT_AUTHENTICATED`` problem response, shared by the HTTP gate and the ``/ws`` handshake."""
    return problem_response(ProblemCode.NOT_AUTHENTICATED, "Not authenticated")


class DefaultDenyMiddleware(BaseHTTPMiddleware):
    """Default-deny gate for every route under :data:`GATED_PREFIX`.

    See the module docstring and spec 091's Architecture → Middleware and routing for the full
    mechanism. Registered in ``web/app.py`` — see that module for the registration-order rationale
    (CORS must wrap this middleware so a preflight is answered before it can 401).
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Authenticate a gated request before passing it on, or reject it.

        Paths outside :data:`GATED_PREFIX`, and every path when auth is disabled, pass straight
        through. Exempt routes skip the credential checks but still count failed auth. A request
        authenticated by session cookie may get a renewed cookie on its response.

        Returns:
            The downstream response, a 401 problem response when authentication fails, or a 503 one when the account
            database can't be used.
        """
        if not request.url.path.startswith(GATED_PREFIX):
            return await call_next(request)

        hassette = request.app.state.hassette
        web_api_config = hassette.config.web_api

        # Auth disabled: every request passes through with no side effects (no failure counting, no cookie renewal).
        if not web_api_config.auth_enabled:
            request.state.auth_outcome = TRUSTED
            return await call_next(request)

        route_key = (request.method, request.url.path)
        if route_key in EXEMPT_ROUTES:
            # Reachable with zero prior credential, so there's no session to renew either. Failed-auth counting still
            # applies to the outgoing status, which is what counts a sign-in's or setup's own 401.
            return self._count_failed_auth(request, await call_next(request))

        try:
            outcome = await resolve_auth_outcome(request)
        except AuthStoreUnavailableError:
            return auth_store_unavailable_response()

        if not outcome.authenticated:
            failed_auth_tracker(request).record(peer_address_or_unknown(request))
            return unauthorized_response()
        request.state.auth_outcome = outcome

        # Saved before the route runs, since the route may be the one that ends this credential.
        credential = outcome.credential
        saved_use = credential is not None and await get_web_auth(request.app.state).store.save_last_used(credential)

        response = await call_next(request)

        # The browser drops the cookie a fixed time after it was set, so each saved use sets it again. A route that
        # signs out has already cleared it.
        if saved_use and credential is not None and credential.kind == "session" and not sets_session_cookie(response):
            set_session_cookie(
                response, request, request.cookies[SESSION_COOKIE_NAME], get_trusted_proxies(request.app.state)
            )

        return self._count_failed_auth(request, response)

    def _count_failed_auth(self, request: Request, response: Response) -> Response:
        """Record a failed-auth attempt when the outgoing ``response`` is a 401, then return it.

        Counting keys off the outgoing status, not off the middleware's own reject branch (that
        path records directly) — a route the middleware let through can still have its own handler
        issue a 401.
        """
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            failed_auth_tracker(request).record(peer_address_or_unknown(request))
        return response
