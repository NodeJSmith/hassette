"""Items carried on a ``/ws`` client queue, shared by RuntimeQueryService (producer) and the WS route (consumer)."""

import asyncio
from enum import Enum
from typing import Any


class WsClientSignal(Enum):
    """A control item on a WS client queue, telling the client's send loop to stop."""

    SHUTDOWN = "shutdown"
    """The service is shutting down."""

    TOO_SLOW = "too_slow"
    """The client fell a full queue behind and must reconnect to resync."""

    REVOKED = "revoked"
    """The token or session that opened the connection no longer works."""


WsQueueItem = dict[str, Any] | WsClientSignal
"""What a WS client queue carries: a pre-serialized broadcast message, or a signal to stop."""


def replace_backlog(queue: asyncio.Queue[WsQueueItem], signal: WsClientSignal) -> None:
    """Discard everything waiting in ``queue`` and leave ``signal`` as its only item.

    Emptying the queue first is what guarantees the signal fits, so it arrives even when the queue was full.
    """
    while True:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            break
    queue.put_nowait(signal)
