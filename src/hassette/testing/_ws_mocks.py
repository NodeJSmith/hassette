"""Helpers that make the test harness's websocket service look connected to Home Assistant."""

import asyncio
import time
from logging import getLogger
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

from hassette.core.observer_list import ObserverList
from hassette.resources.lifecycle import mark_ready
from hassette.types.enums import ConnectionState

LOGGER = getLogger(__name__)

if TYPE_CHECKING:
    from hassette.core.websocket.service import WebsocketService


def _configure_websocket_external_readiness_primitives(target: Any, *, generation: int = 1) -> None:
    """Stamp the common externally-ready websocket primitives on a real service or test double."""
    send_ready_event = getattr(target, "_send_ready_event", None)
    if not isinstance(send_ready_event, asyncio.Event):
        send_ready_event = asyncio.Event()
        target._send_ready_event = send_ready_event
    send_ready_event.set()

    target._connected_generation = generation
    target._connected_at = time.monotonic()
    target._observers_announced = True
    target._bus_announced = True


def configure_ready_websocket_mock(websocket_service: Mock, *, generation: int = 1) -> None:
    """Configure a websocket-service mock to look externally ready.

    Also wires real ``ObserverList`` instances onto ``connected_observers`` and
    ``disconnected_observers``. Both are instance-only attributes on the real
    ``WebsocketService`` (assigned in ``__init__``, not declared on the class), so a
    ``Mock(spec=WebsocketService)`` doesn't expose them and ``StateProxy.start_event_intake()``
    raises ``AttributeError`` calling ``.add()`` on either one without this.
    """
    websocket_service.ready_event = asyncio.Event()
    websocket_service.ready_event.set()
    _configure_websocket_external_readiness_primitives(websocket_service, generation=generation)
    websocket_service.is_connected = True
    websocket_service.has_ever_connected = True
    websocket_service.get_connected_generation = Mock(return_value=generation)
    websocket_service.connected_observers = ObserverList(LOGGER, "Connected")
    websocket_service.disconnected_observers = ObserverList(LOGGER, "Disconnected")


def mark_websocket_service_connected(websocket_service: "WebsocketService", *, reason: str) -> None:
    """Mark a WebsocketService externally ready for tests.

    Expects a fresh service, in DISCONNECTED or CONNECTING. From AUTH_FAILED the setter's
    invalid-transition warning fires; from WAITING_FOR_CORE (a valid edge) or CONNECTED (a
    same-state no-op) nothing reports the misuse.

    For a heavier-weight alternative that fires a real event through the bus, see
    ``AppTestHarness.simulate_websocket_connected()`` in ``hassette.testing._simulation``.
    """
    mark_ready(websocket_service, reason=reason)
    # Through the setter, so the ever-connected latch and transition checks run as in production.
    # DISCONNECTED → CONNECTED isn't a valid edge, so step through CONNECTING. Entering CONNECTING
    # clears the connected event and generation, so the readiness primitives are configured after.
    if websocket_service.connection_state == ConnectionState.DISCONNECTED:
        websocket_service.set_connection_state(ConnectionState.CONNECTING)
    websocket_service.set_connection_state(ConnectionState.CONNECTED)
    _configure_websocket_external_readiness_primitives(websocket_service)
