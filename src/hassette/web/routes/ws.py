"""WebSocket endpoint for real-time updates."""

import asyncio
import time
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from logging import getLogger

import anyio
from fastapi import APIRouter
from starlette.websockets import WebSocket, WebSocketDisconnect

from hassette.exceptions.storage import AuthStoreUnavailableError
from hassette.schemas.ws_queue import WsClientSignal, WsQueueItem, replace_backlog
from hassette.web.auth import authorize_ws
from hassette.web.auth.service import get_web_auth
from hassette.web.auth.store import Credential
from hassette.web.errors import auth_store_unavailable_response
from hassette.web.mappers import connected_data_from
from hassette.web.middleware import failed_auth_tracker, unauthorized_response
from hassette.web.utils import peer_address_or_unknown

router = APIRouter(tags=["websocket"])
LOGGER = getLogger(__name__)

WS_TRY_AGAIN_LATER_CLOSE_CODE = 1013
"""RFC 6455 "Try Again Later": sent to a client that fell too far behind, which should reconnect and refetch."""

WS_TOO_SLOW_CLOSE_REASON = "client too slow"
"""Close reason sent with ``WS_TRY_AGAIN_LATER_CLOSE_CODE``."""

WS_POLICY_VIOLATION_CLOSE_CODE = 1008
"""RFC 6455 "Policy Violation": sent when the token or session that opened the connection no longer lets it
in: it was revoked, or the account database can no longer confirm it."""

WS_REVOKED_CLOSE_REASON = "access revoked"
"""Close reason sent with ``WS_POLICY_VIOLATION_CLOSE_CODE``."""

WS_SEND_TIMEOUT_SECONDS = 5.0
"""How long one frame, including the close frame, may wait on a client that stopped reading."""

# Exception types that indicate a normal client disconnect.
_DISCONNECT_ERRORS = (
    WebSocketDisconnect,
    anyio.ClosedResourceError,
    ConnectionResetError,
    BrokenPipeError,
)


@dataclass
class WsConnectionState:
    """Per-connection state shared by the reader and sender tasks."""

    subscribe_logs: bool = False


def _is_disconnect(exc: BaseException) -> bool:
    """Check if an exception represents a normal WebSocket disconnect.

    Covers typed disconnect exceptions plus the RuntimeError that Starlette/ASGI
    raises when sending on a socket whose close frame has already been processed.
    """
    if isinstance(exc, _DISCONNECT_ERRORS):
        return True
    if isinstance(exc, RuntimeError):
        msg = str(exc)
        return "websocket.send" in msg or "websocket.close" in msg
    return False


async def _read_client(websocket: WebSocket, state: WsConnectionState, scope: anyio.CancelScope) -> None:
    """Read messages from the client and handle ping/pong and subscriptions.

    Cancels ``scope`` when reading stops for any reason, so a client disconnect ends the whole
    connection instead of leaving the sender blocked on its queue.
    """
    try:
        while True:
            data = await websocket.receive_json()
            if not isinstance(data, dict):
                continue
            msg_type = data.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
            elif msg_type == "subscribe":
                sub_data = data.get("data", {})
                if not isinstance(sub_data, dict):
                    sub_data = {}
                state.subscribe_logs = bool(sub_data.get("logs", False))
    except Exception as exc:
        if _is_disconnect(exc):
            return
        LOGGER.debug("WebSocket read error", exc_info=True)
        raise
    finally:
        scope.cancel()


async def _send_from_queue(
    websocket: WebSocket, queue: asyncio.Queue[WsQueueItem], state: WsConnectionState, scope: anyio.CancelScope
) -> None:
    """Send messages from the broadcast queue to the client, cancelling ``scope`` when sending stops.

    Stops on ``WsClientSignal.SHUTDOWN``. A client that falls behind is closed with
    ``WS_TRY_AGAIN_LATER_CLOSE_CODE``: either its queue overflowed (``WsClientSignal.TOO_SLOW``) or
    a send waited longer than ``WS_SEND_TIMEOUT_SECONDS`` because it stopped reading. One whose token or
    session was revoked is closed with ``WS_POLICY_VIOLATION_CLOSE_CODE`` (``WsClientSignal.REVOKED``).
    """
    try:
        while True:
            message = await queue.get()
            if message is WsClientSignal.SHUTDOWN:
                scope.cancel()
                return
            if message is WsClientSignal.TOO_SLOW:
                await close_too_slow(websocket, scope)
                return
            if message is WsClientSignal.REVOKED:
                await close_client(websocket, scope, WS_POLICY_VIOLATION_CLOSE_CODE, WS_REVOKED_CLOSE_REASON)
                return
            # log_hint carries no level; clients filter by level after the /logs/recent refetch it triggers.
            msg_type = message.get("type")
            if msg_type == "log_hint" and not state.subscribe_logs:
                continue
            with anyio.move_on_after(WS_SEND_TIMEOUT_SECONDS) as send_scope:
                await websocket.send_json(message)
            if send_scope.cancelled_caught:
                LOGGER.warning(
                    "Closing a WebSocket client that accepted no data for %.0f s; it will reconnect",
                    WS_SEND_TIMEOUT_SECONDS,
                )
                await close_too_slow(websocket, scope)
                return
    except Exception as exc:
        if _is_disconnect(exc):
            return
        LOGGER.debug("WebSocket send error", exc_info=True)
        raise


async def close_too_slow(websocket: WebSocket, scope: anyio.CancelScope) -> None:
    """Close a client that fell behind with ``WS_TRY_AGAIN_LATER_CLOSE_CODE``."""
    await close_client(websocket, scope, WS_TRY_AGAIN_LATER_CLOSE_CODE, WS_TOO_SLOW_CLOSE_REASON)


async def close_client(websocket: WebSocket, scope: anyio.CancelScope, code: int, reason: str) -> None:
    """Close a connection from the server's side.

    Cancels ``scope`` first, so the reader stops before Starlette marks the socket closed and never
    fails against it mid-close. The close itself is shielded from that cancellation, and bounded,
    because a client that stopped reading may never take the close frame either.
    """
    scope.cancel()
    with anyio.move_on_after(WS_SEND_TIMEOUT_SECONDS, shield=True):
        await websocket.close(code=code, reason=reason)


async def signal_if_already_revoked(
    websocket: WebSocket, credential: Credential, queue: asyncio.Queue[WsQueueItem]
) -> None:
    """Have the send loop close a connection whose token or session was revoked between its handshake and being tracked.

    One the account database can't confirm is closed too. Reconnecting gets the client a 503 that says why.
    """
    try:
        valid = await get_web_auth(websocket.app.state).store.still_valid(credential)
    except AuthStoreUnavailableError:
        valid = False
    if not valid:
        replace_backlog(queue, WsClientSignal.REVOKED)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    """Stream runtime events to an authorized client until it disconnects.

    An unauthorized handshake gets the same 401 problem response REST sends and counts as a failed auth
    attempt; one the account database couldn't check gets the same 503. Sending either needs the ASGI
    WebSocket Denial Response extension, which the uvicorn hassette runs provides; without it Starlette
    raises ``RuntimeError``. Accepted clients receive a ``connected`` message first, then queued events;
    clients can subscribe to log records. A client that falls behind is closed with
    ``WS_TRY_AGAIN_LATER_CLOSE_CODE``, and one whose token or session is revoked with
    ``WS_POLICY_VIOLATION_CLOSE_CODE`` (see ``_send_from_queue``).
    """
    try:
        outcome = await authorize_ws(websocket)
    except AuthStoreUnavailableError:
        await websocket.send_denial_response(auth_store_unavailable_response())
        return
    if not outcome.authenticated:
        failed_auth_tracker(websocket).record(peer_address_or_unknown(websocket))
        await websocket.send_denial_response(unauthorized_response())
        return
    await websocket.accept()
    hassette = websocket.app.state.hassette
    runtime = hassette.runtime_query_service
    queue = await runtime.register_ws_client()
    state = WsConnectionState()
    credential = outcome.credential
    tracked = (
        get_web_auth(websocket.app.state).connections.track(
            credential, partial(replace_backlog, queue, WsClientSignal.REVOKED)
        )
        if credential is not None
        else nullcontext()
    )
    try:
        # Send initial connection info (includes started_at for time-window filtering)
        status = runtime.get_system_status()
        connected = connected_data_from(status, started_at=hassette.session_manager.started_at)
        await websocket.send_json({"type": "connected", "data": connected.model_dump(), "timestamp": time.time()})
        with tracked:
            if credential is not None:
                await signal_if_already_revoked(websocket, credential, queue)
            async with anyio.create_task_group() as tg:
                tg.start_soon(_read_client, websocket, state, tg.cancel_scope)
                tg.start_soon(_send_from_queue, websocket, queue, state, tg.cancel_scope)
    except BaseException as exc:  # noqa: ASYNC103 — disconnect errors are intentionally suppressed below
        if isinstance(exc, asyncio.CancelledError):
            raise
        if isinstance(exc, BaseExceptionGroup):
            _, rest = exc.split(_is_disconnect)
            if rest is not None:
                LOGGER.warning("WebSocket connection error", exc_info=rest)
        elif not _is_disconnect(exc):
            LOGGER.warning("WebSocket connection error", exc_info=True)
    finally:
        await runtime.unregister_ws_client(queue)
