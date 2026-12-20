"""Shared fixtures for bus unit tests."""

import contextlib
import typing
from collections.abc import Callable, Generator
from typing import cast
from unittest.mock import MagicMock, Mock

import pytest

from tests.support.factories import make_mock_parent

if typing.TYPE_CHECKING:
    from hassette import Hassette, HassetteConfig
    from hassette.bus.bus import Bus
    from hassette.bus.listeners import Listener
    from hassette.core.registration import ListenerRegistration
    from hassette.testing import HassetteHarness


@pytest.fixture
async def hassette_with_bus(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]",
    test_config: "HassetteConfig",
) -> "typing.AsyncIterator[Hassette]":
    """Variant of tests.support.fixtures.running_harness scoped to function instead of module.

    Bus unit tests mutate listener state per-test (e.g. `bus.parent`, direct
    `add_listener` patching in `mock_add_listener`), so each test needs its own
    harness instead of sharing one across the module. Yields the raw `Hassette`
    instance rather than the `HassetteHarness` wrapper for direct access to `_bus`.
    """
    async with hassette_harness(test_config) as harness:
        yield cast("Hassette", harness.hassette)


@pytest.fixture
def bus(hassette_with_bus: "Hassette") -> "Bus":
    """Return the Bus resource with a mock parent that has an app_key."""
    bus = hassette_with_bus.bus
    bus.parent = make_mock_parent(app_key="test_app", source_tier="app")
    return bus


@contextlib.contextmanager
def mock_add_listener(bus: "Bus") -> Generator[Mock]:
    """Replace the root's bus_service.add_listener with a MagicMock, restoring on exit.

    Unlike the real add_listener, this does NOT call listener.mark_registered, so listeners stay
    at db_id=None and removal paths skip the ``removed_at`` write. Tests that assert on that write
    must use an inline stub that calls mark_registered (see test_once_listener_tracking.py).
    """
    mock = MagicMock()
    original = bus.hassette.bus_service.add_listener
    bus.hassette.bus_service.add_listener = mock
    try:
        yield mock
    finally:
        bus.hassette.bus_service.add_listener = original


def listener_key(
    bus: "Bus", *, name: str = "my_listener", topic: str = "test.topic"
) -> tuple[str, str | None, str, str]:
    """Return the natural key `bus._registered_listeners` stores a listener under."""
    assert bus.parent is not None
    return (bus.parent.app_key, bus.parent.instance_name, name, topic)


@contextlib.contextmanager
def stub_bus_service(
    bus: "Bus",
    *,
    add_listener: "Callable[[Listener, ListenerRegistration], None] | None" = None,
    mark_listener_cancelled: "Callable[[int], None] | None" = None,
) -> Generator[None]:
    """Swap `bus.hassette.bus_service.add_listener` / `mark_listener_cancelled` for the given stubs, restoring on exit.

    Pass an `add_listener` stub that calls `listener.mark_registered(...)` when the test needs a `db_id` (and so a
    `removed_at` write on removal); omit it to keep the real one.
    """
    service = bus.hassette.bus_service
    original_add = service.add_listener
    original_mark = service.mark_listener_cancelled
    if add_listener is not None:
        service.add_listener = add_listener  # pyright: ignore[reportAttributeAccessIssue]
    if mark_listener_cancelled is not None:
        service.mark_listener_cancelled = mark_listener_cancelled  # pyright: ignore[reportAttributeAccessIssue]
    try:
        yield
    finally:
        service.add_listener = original_add
        service.mark_listener_cancelled = original_mark


@contextlib.contextmanager
def record_cancelled_writes(
    bus: "Bus", add_listener: "Callable[[Listener, ListenerRegistration], None]"
) -> Generator[list[int]]:
    """`stub_bus_service` with `add_listener`, yielding the list of db_ids each `removed_at` write was queued for."""
    cancelled_db_ids: list[int] = []
    with stub_bus_service(bus, add_listener=add_listener, mark_listener_cancelled=cancelled_db_ids.append):
        yield cancelled_db_ids
