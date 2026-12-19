"""EventStreamService — owns the anyio memory channel for event routing."""

import typing
from enum import Enum

from anyio import create_memory_object_stream
from hassette_wire import LogLevel

from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready

if typing.TYPE_CHECKING:
    from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream

    from hassette import Hassette
    from hassette.events import AnyEvent


class ChannelState(Enum):
    """Where the single-use event channel is in its life: it only ever moves forward."""

    UNOPENED = "unopened"
    """Built but not opened: the root hasn't run. Sends are dropped."""
    OPEN = "open"
    """Opened and not yet closed: sends are delivered."""
    CLOSED = "closed"
    """Closed for good, after the bus stopped draining or the root shut down. Sends are dropped."""


class EventStreamService(Resource):
    """Owns the anyio memory channel that routes events from producers to the bus.

    This is a Resource (no background task). Building it allocates nothing: the root opens the
    streams with ``open_streams()`` as the first step of running, before any status event can be
    sent, and they are closed on shutdown. The channel is single-use, so it is unopened, open, or
    closed, and never reopened.
    """

    _streams: "tuple[MemoryObjectSendStream[AnyEvent], MemoryObjectReceiveStream[AnyEvent]] | None"
    """The channel's send and receive ends; ``None`` until ``open_streams()``."""

    def __init__(self, hassette: "Hassette", *, parent: "Resource | None" = None) -> None:
        super().__init__(hassette, parent=parent)
        self._streams = None

    async def on_initialize(self) -> None:
        """Signal readiness — the root opened the streams before any resource started."""
        mark_ready(self, reason="EventStreamService initialized")

    @property
    def config_log_level(self) -> LogLevel:
        """Log level for this service, shared with the bus via ``logging.bus_service`` in the config."""
        return self.hassette.config.logging.bus_service

    def open_streams(self) -> None:
        """Create the channel's send and receive streams, sized by ``hassette_event_buffer_size``.

        Raises:
            RuntimeError: The streams were already opened. The channel is single-use, so a second
                open would replace the pair a bus may still be draining.
        """
        if self._streams is not None:
            raise RuntimeError(f"{type(self).__name__}: event streams were already opened; they are single-use")
        buffer_size = self.hassette.config.hassette_event_buffer_size
        self._streams = create_memory_object_stream["AnyEvent"](buffer_size)

    def require_open_streams(self) -> "tuple[MemoryObjectSendStream[AnyEvent], MemoryObjectReceiveStream[AnyEvent]]":
        """The opened stream pair. Raises ``RuntimeError`` if the streams haven't been opened."""
        if self._streams is None:
            raise RuntimeError(f"{type(self).__name__}: event streams are not open; call open_streams() first")
        return self._streams

    @property
    def receive_stream(self) -> "MemoryObjectReceiveStream[AnyEvent]":
        """The receive end of the event stream, for BusService to clone.

        Raises:
            RuntimeError: The streams haven't been opened.
        """
        _, receive = self.require_open_streams()
        return receive

    @property
    def channel_state(self) -> ChannelState:
        """The channel's state, read from the stream pair itself rather than kept in a separate field.

        CLOSED once both of the channel's own streams are closed; ``close_streams()`` is the only thing that
        closes them, and it closes both. Reads anyio's private ``_closed`` flag because the public streams
        expose no closed-state check.
        """
        if self._streams is None:
            return ChannelState.UNOPENED
        send, receive = self._streams
        if send._closed and receive._closed:  # pyright: ignore[reportPrivateUsage]
            return ChannelState.CLOSED
        return ChannelState.OPEN

    async def send_event(self, event: "AnyEvent") -> None:
        """Send an event to the bus via the memory channel.

        Raises:
            RuntimeError: The streams haven't been opened.
            ClosedResourceError: The streams are already closed.
            BrokenResourceError: The streams closed while this send waited on a full channel.
        """
        send, _ = self.require_open_streams()
        await send.send(event)

    async def close_streams(self) -> None:
        """Close both streams, ending the channel for good: from then on every send is dropped.

        A sender blocked on a full channel is released once every receive stream is closed: the bus's receive
        clone closes as its drain loop exits, and this closes the channel's own pair. anyio's memory-stream
        closes complete without yielding, so this runs to completion on a cancelled task. Idempotent, and a
        no-op while the streams are unopened.
        """
        if self._streams is None or self.channel_state is ChannelState.CLOSED:
            return
        send, receive = self._streams
        await send.aclose()
        await receive.aclose()
