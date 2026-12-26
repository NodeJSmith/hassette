"""Shared fixtures for websocket service integration tests.

Complements test_connection.py, test_dispatch.py, test_reconnect.py, test_reconnect_loop.py, and
test_subscribe_events_retry.py.
"""

from typing import TYPE_CHECKING

import pytest

from hassette.core.websocket.service import WebsocketService

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness


@pytest.fixture
def websocket_service(running_harness: "HassetteHarness") -> WebsocketService:
    """Create a fresh websocket service instance for each test."""
    hassette = running_harness.hassette
    return WebsocketService(hassette, parent=hassette)
