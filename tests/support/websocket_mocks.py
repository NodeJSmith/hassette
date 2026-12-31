"""WebsocketService test-double helpers."""

from collections.abc import Coroutine
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock

from aiohttp import ClientWebSocketResponse

if TYPE_CHECKING:
    import asyncio

    from hassette.core.websocket.service import WebsocketService


def build_fake_ws(*, is_closed: bool = False, close_code: int | None = None) -> ClientWebSocketResponse:
    """Return a lightweight websocket stub with adjustable state and no Home Assistant protocol knowledge.

    A test that needs protocol behaviour (``authenticate``, ``subscribe_events``) stubs those separately.

    Args:
        is_closed: Whether the stub reports itself as closed via `.closed`.
        close_code: The value the stub reports via `.close_code`.

    Returns:
        A `ClientWebSocketResponse` stub whose `send_json`, `receive_json`,
        `receive`, and `close` methods are `AsyncMock` instances.
    """
    fake_ws = SimpleNamespace()
    fake_ws.closed = is_closed
    fake_ws.send_json = AsyncMock()
    fake_ws.receive_json = AsyncMock()
    fake_ws.receive = AsyncMock()
    fake_ws.close = AsyncMock()
    fake_ws.close_code = close_code
    return cast("ClientWebSocketResponse", fake_ws)


def make_task_bucket_spawn_stub() -> tuple[list[Coroutine], Mock]:
    """Build a ``task_bucket.spawn`` stub that records coroutines without running them.

    Returns the list that gets populated with each spawned coroutine (callers close()
    them after the test to suppress ResourceWarning) and the ``Mock`` to assign as
    ``websocket_service.task_bucket.spawn``. The stub returns a plain ``Mock`` in place of
    the real ``asyncio.Task`` -- callers only ``.cancel()``, ``.add_done_callback()`` or ``.done()``
    it (reporting not done), never await its completion, so no real task needs to be scheduled.
    """
    spawned_coros: list[Coroutine] = []

    def _spawn_side_effect(coro, *, name=None):  # noqa: ARG001
        spawned_coros.append(coro)
        task = Mock()
        task.done.return_value = False
        return task

    return spawned_coros, Mock(side_effect=_spawn_side_effect)


def stub_connect_sequence(websocket_service: "WebsocketService") -> list[Coroutine]:
    """Stub the task bucket and event subscription so the real connect sequence can run.

    Replaces ``task_bucket`` with a mock whose ``spawn`` records coroutines instead of running them,
    and ``subscribe_events`` with a mock returning subscription id 42. Returns the recorded
    coroutines, which ``run_connect_sequence`` closes. A test that needs a different subscription
    outcome assigns its own ``subscribe_events`` afterwards.
    """
    spawned_coros, spawn_stub = make_task_bucket_spawn_stub()
    websocket_service.task_bucket = MagicMock()  # pyright: ignore[reportAttributeAccessIssue]
    websocket_service.task_bucket.spawn = spawn_stub
    websocket_service.subscribe_events = AsyncMock(return_value=42)  # pyright: ignore[reportAttributeAccessIssue]
    return spawned_coros


async def run_connect_sequence(websocket_service: "WebsocketService", spawned_coros: list[Coroutine]) -> None:
    """Run ``start_recv_and_subscribe()`` then ``mark_connected()``, and dispose of what they started.

    This is ``run_connection()``'s path to CONNECTED without the handshake or the RUNNING gate.
    Pair with ``make_task_bucket_spawn_stub``, whose recorded coroutine list is what
    ``spawned_coros`` expects. Closes each recorded coroutine (the stub never ran them, so
    leaving them open raises ResourceWarning) and cancels the recv task stand-in.
    """
    recv_task = await websocket_service.start_recv_and_subscribe()
    await websocket_service.mark_connected(recv_task)
    for coro in spawned_coros:
        coro.close()
    recv_task.cancel()


def awaited_future(websocket_service: "WebsocketService", msg_id: int) -> "asyncio.Future[Any]":
    """The response future a caller awaits for ``msg_id``, for a test standing in for Home Assistant's reply.

    Fails the test if the entry is a fire-and-forget write, which has no future.
    """
    fut = websocket_service._pending.entries[msg_id].future  # pyright: ignore[reportPrivateUsage]
    assert fut is not None, f"message {msg_id} has no awaited future"
    return fut
