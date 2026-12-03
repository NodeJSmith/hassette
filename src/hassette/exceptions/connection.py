"""Errors from talking to Home Assistant over the WebSocket and REST APIs, and from Hassette's web API server."""

from pathlib import Path

from hassette.exceptions.base import HassetteError

WS_NOT_CONNECTED_MESSAGE = "WebSocket connection is not established"
"""Shared message for the various ways a caller can observe an unestablished WebSocket connection."""


class WebsocketClosedError(HassetteError):
    """Internal signal that the WebSocket closed. ``Api`` calls raise :class:`ResponseLostError` instead."""

    def __init__(self, msg: str, *, close_code: int | None = None) -> None:
        super().__init__(msg)
        self.close_code = close_code


class CommandNotSentError(HassetteError):
    """The command never reached Home Assistant, so it did not apply (one edge case below).

    Raised when the WebSocket isn't connected or the socket write failed, and when a REST request couldn't connect
    (refused, DNS, TLS) or the REST session is closed; a REST connect that times out raises
    :class:`ResponseTimeoutError`. A write whose required read before it (the lookup ``HelperClient.update`` or
    ``Api.set_state`` makes) gets no answer also raises it: the write itself never went out, and the read's error is
    the ``__cause__``. Catch ``(CommandNotSentError, OutcomeUnknownError)`` for "unreachable or no answer".

    Edge case: a connection lost while the socket waits for its send buffer to drain is reported as not sent, although
    the frame may have gone out. That wait needs Home Assistant to have stopped reading a full socket, so it is rare.
    """


class CommandRejectedError(HassetteError):
    """Home Assistant answered a WebSocket command with an error; a service or script may have partly run first.

    Exposes HA's structured error surface as instance attributes so callers can react programmatically::

        try:
            await api.helpers.update("vacation_mode", UpdateInputBooleanParams(initial=False))
        except CommandRejectedError as exc:
            if exc.code == "not_found":
                # Helper was deleted between list and update — recreate it
                ...

    ``code`` is HA's error code (``None`` if the reply carried none). ``original_data`` is the HA error envelope. A
    REST status error is :class:`HttpRequestError` or :class:`EntityNotFoundError` instead.
    """

    def __init__(self, msg: str, *, code: str | None = None, original_data: dict | None = None) -> None:
        super().__init__(msg)
        self.code = code
        self.original_data = original_data

    @classmethod
    def from_error_response(
        cls,
        error: str | None = None,
        code: str | None = None,
        original_data: dict | None = None,
    ) -> "CommandRejectedError":
        """Build the error from an HA error response, folding the error text and payload into the message.

        Returns:
            A new instance carrying ``code`` and ``original_data``.
        """
        msg = f"WebSocket message failed with response '{error}' (data={original_data})"
        return cls(msg, code=code, original_data=original_data)


class OutcomeUnknownError(HassetteError):
    """A command was sent, but no response arrived, so it may or may not have applied.

    Catch this to handle both ways it happens, on either transport: :class:`ResponseTimeoutError` (no response within
    the timeout) and :class:`ResponseLostError` (the connection dropped while waiting).

    Don't blindly re-send a write after this error: if it already applied, a re-send applies it twice. Check state
    instead. After a helper ``create``/``update``/``delete``, call ``api.helpers.list(domain)`` to see whether it
    landed (the "Managing helpers" docs page shows the pattern). After ``fire_event`` or ``call_service``, check the
    side effect yourself, for example by reading the target entity's state.

    On REST, a connect, DNS lookup or connection-pool wait that times out also raises :class:`ResponseTimeoutError`,
    even though nothing was sent.
    """


class ResponseTimeoutError(OutcomeUnknownError):
    """No response arrived within the response timeout, so the command may or may not have applied.

    On REST it also covers a connect, DNS lookup or pooled-connection wait that never finished, though nothing was sent.
    ``original_data`` is the outgoing WebSocket payload (``None`` for REST). The message names the command ``type``
    and id (or the REST method and URL) and the deadline, never payload values.
    """

    def __init__(self, msg: str, *, original_data: dict | None = None) -> None:
        super().__init__(msg)
        self.original_data = original_data


class ResponseLostError(OutcomeUnknownError):
    """The connection dropped while waiting for a response, so the command may or may not have applied.

    ``close_code`` is the WebSocket close code when known (``None`` for REST).
    """

    def __init__(self, msg: str, *, close_code: int | None = None) -> None:
        super().__init__(msg)
        self.close_code = close_code


class InvalidAuthError(HassetteError):
    """Home Assistant rejected the access token.

    Not fatal: an expired or not-yet-valid token can recover, so on the WebSocket ``WebsocketService``
    retries ``AUTH_RETRIES`` times (``hassette.core.websocket_reconnect``) and then stays up without
    reconnecting until the process restarts.
    """

    suggestion = "Verify your long-lived access token in Home Assistant under Profile -> Security."


class AuthTokenWriteError(HassetteError):
    """Raised when a freshly generated web API auth token could not be persisted to disk.

    Deliberately a plain :class:`HassetteError`, not :class:`FatalError` — an auth failure must not crash
    ``WebApiService``. Startup fails loudly here rather than silently falling back to an ephemeral in-memory token:
    every process restart would otherwise mint a fresh token and invalidate whatever credential the operator was just
    given.

    Attributes:
        path: The token file path that could not be written.
        original_error: The underlying ``OSError`` that caused the failure.
    """

    def __init__(self, path: Path, original_error: OSError) -> None:
        self.path = path
        self.original_error = original_error
        super().__init__(f"Could not write web API auth token to {path}: {original_error}")


class TrustedProxyConfigError(HassetteError):
    """Raised when a ``trusted_proxies`` entry is invalid config.

    Covers two failure modes, both fail-loud at startup rather than silently skipping the bad entry: an entry that is
    neither a valid IP/CIDR literal nor a name any DNS lookup could resolve (empty, a mistyped literal like
    ``10.0.0.300`` or one containing ``/`` or ``:``, an empty or over-long label), and a literal that matches the entire
    IPv4/IPv6 address space (``0.0.0.0/0``, ``::/0`` — an auth *bypass*, not an additive check). A hostname that doesn't
    resolve right now is not a config error and never raises this; it trusts no peer until the periodic refresh resolves
    it. Deliberately a plain :class:`HassetteError`, not :class:`FatalError` — the caller
    (``WebApiService.on_initialize()``) decides how to surface it at startup.
    """


class EntityNotFoundError(ValueError, HassetteError):
    """Raised when a Home Assistant REST request returns 404, whatever the request was for.

    Other HTTP failures raise :class:`HttpRequestError`.
    """


class HttpRequestError(HassetteError):
    """Raised when a Home Assistant REST request fails with a non-404 HTTP status.

    A 404 raises :class:`EntityNotFoundError` instead. The original
    ``aiohttp.ClientResponseError`` is chained as ``__cause__``.

    Attributes:
        status: The HTTP status code Home Assistant returned.
        message: The HTTP reason phrase from the response.
        method: The HTTP method of the failed request.
        url: The request URL, relative to the REST API base.
    """

    def __init__(self, status: int, message: str, *, method: str, url: str) -> None:
        self.status = status
        self.message = message
        self.method = method
        self.url = url
        super().__init__(f"{method} {url} failed with HTTP {status}: {message}")
