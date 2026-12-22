"""Unit tests for BusService public accessor properties.

Tests cover:

- ``is_dispatch_idle`` — reports the bus's ``DispatchTracker`` idle state.
- ``dispatch_pending_count`` — reports the tracker's pending handler-task count.
- ``dispatch_inbound_count`` — reports the tracker's count of events in transit.

These properties are the recommended public surface for drain helpers and test
infrastructure. The counting itself is covered in ``test_dispatch_tracker.py``.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.core.bus_service import BusService
from tests.support.mock_hassette import make_mock_hassette


@pytest.fixture
def bus_service() -> BusService:
    """Construct a BusService backed by mocks, ready for accessor tests."""
    hassette = make_mock_hassette()
    executor = MagicMock()
    executor.execute = AsyncMock()
    return BusService(hassette, executor=executor)


def test_fresh_service_is_idle_with_nothing_pending(bus_service: BusService) -> None:
    """A freshly constructed BusService reports idle with no pending dispatch tasks."""
    assert bus_service.is_dispatch_idle is True
    assert bus_service.dispatch_pending_count == 0
    assert bus_service.dispatch_inbound_count == 0


def test_accessors_report_the_dispatch_tracker(bus_service: BusService) -> None:
    """is_dispatch_idle and dispatch_pending_count follow the tracker as tasks start and finish."""
    tracker = bus_service.dispatch_tracker
    tracker.task_started()
    tracker.task_started()
    assert bus_service.is_dispatch_idle is False
    assert bus_service.dispatch_pending_count == 2

    tracker.task_finished()
    tracker.task_finished()
    assert bus_service.is_dispatch_idle is True
    assert bus_service.dispatch_pending_count == 0


def test_dispatch_inbound_count_reports_events_in_transit(bus_service: BusService) -> None:
    """dispatch_inbound_count counts a sent event until it is finished, apart from the handler tasks."""
    tracker = bus_service.dispatch_tracker
    event = object()
    tracker.inbound_started(event)
    assert bus_service.dispatch_inbound_count == 1
    assert bus_service.dispatch_pending_count == 0
    assert bus_service.is_dispatch_idle is False

    assert tracker.claim_inbound(event) is True
    tracker.inbound_finished()
    assert bus_service.dispatch_inbound_count == 0
    assert bus_service.is_dispatch_idle is True
