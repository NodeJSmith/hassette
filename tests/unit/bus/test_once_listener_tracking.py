"""Tests for once-listener collision tracking and fire-time removal callback.

Verify criteria:
- Two once=True listeners with same name+topic and default if_exists raise
  DuplicateListenerError; the once-exemption in _resolve_collision is removed.
- After a once-listener fires, its natural key is released from
  _registered_listeners (a subsequent registration under the same key succeeds).
- Removals during and after the owner's teardown (shutdown or walk-away) write nothing.
- When a once-listener fires, its database row has cancelled_at set.
"""

import typing
from unittest.mock import MagicMock

import pytest

from hassette.exceptions import DuplicateListenerError

from .conftest import listener_key, mock_add_listener, stub_bus_service

if typing.TYPE_CHECKING:
    from hassette.bus.bus import Bus
    from hassette.bus.listeners import Listener

ONCE_NAME = "once_listener"


async def handler_a(event) -> None:
    pass


async def handler_b(event) -> None:
    pass


# once-listeners participate in collision tracking


async def test_once_listeners_collide_with_duplicate_error(bus: "Bus") -> None:
    """Two once=True listeners with same name+topic raise DuplicateListenerError."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)
        with pytest.raises(DuplicateListenerError):
            bus.on(topic="test.topic", handler=handler_b, name="once_listener", once=True)


async def test_once_listener_key_tracked_in_registered_listeners(bus: "Bus") -> None:
    """A once=True listener's natural key is stored in _registered_listeners."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)

    assert listener_key(bus, name=ONCE_NAME) in bus._registered_listeners


async def test_once_if_exists_replace_works(bus: "Bus") -> None:
    """once=True with if_exists='replace' cancels old and registers new."""
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)
        sub2 = bus.on(topic="test.topic", handler=handler_b, name="once_listener", once=True, if_exists="replace")

    assert sub1.listener.is_cancelled
    assert sub2.listener is not sub1.listener


# once-fire releases the key (new registration succeeds)


async def register_once_listener(bus: "Bus") -> "tuple[tuple[str, str | None, str, str], Listener]":
    """Register the `once_listener` once-listener on `test.topic`; return its natural key and `Listener`."""
    bus.on(topic="test.topic", handler=handler_a, name=ONCE_NAME, once=True)
    key = listener_key(bus, name=ONCE_NAME)
    return key, bus._registered_listeners[key]


def invoke_removal_callback(bus: "Bus", listener: "Listener") -> None:
    """Fire `listener`'s removal callback, as BusService.remove_listener does on once-fire."""
    assert listener._on_removed == bus._on_listener_removed, "Bus must attach its removal callback to the listener"
    listener.notify_removed()


async def test_once_key_released_after_fire(bus: "Bus") -> None:
    """After a once-listener fires, a new registration under the same key succeeds."""
    call_count = 0

    def mock_add(listener: "Listener", _registration: object) -> None:
        nonlocal call_count
        call_count += 1
        listener.mark_registered(call_count)

    def mock_mark_cancelled(_db_id: int) -> None:
        pass

    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled):
        key, listener = await register_once_listener(bus)
        invoke_removal_callback(bus, listener)

        # Key must be released
        assert key not in bus._registered_listeners, "Natural key must be released after once-fire"

        # Now re-register under same key — must succeed without raising
        sub2 = bus.on(topic="test.topic", handler=handler_b, name=ONCE_NAME, once=True)
        assert sub2 is not None


# once-fire queues mark_listener_cancelled


async def test_once_fire_queues_mark_listener_cancelled(bus: "Bus") -> None:
    """When a once-listener fires (removal callback invoked), cancelled_at is set."""
    cancelled_db_ids: list[int] = []
    db_id_assigned = 77

    def mock_add(listener: "Listener", _registration: object) -> None:
        listener.mark_registered(db_id_assigned)

    def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled):
        _, listener = await register_once_listener(bus)
        invoke_removal_callback(bus, listener)

    assert db_id_assigned in cancelled_db_ids, (
        f"mark_listener_cancelled should have been called with db_id={db_id_assigned}"
    )


async def test_once_fire_callback_no_crash_when_no_db_id(bus: "Bus") -> None:
    """Removal callback does not crash or write removed_at when db_id is not set."""

    def mock_add(_listener: "Listener", _registration: object) -> None:
        # Skip mark_registered so db_id stays None, as a registration made with no write queue does.
        pass

    mark_cancelled = MagicMock()
    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mark_cancelled):
        _, listener = await register_once_listener(bus)
        assert listener.db_id is None
        # Should not crash even with no db_id
        invoke_removal_callback(bus, listener)

    mark_cancelled.assert_not_called()


# owner teardown: shutdown and walk-away removals, and removals after them, write nothing


@pytest.mark.parametrize("via_shutdown", [True, False], ids=["shutdown", "walk_away"])
async def test_removal_after_owner_teardown_writes_nothing(bus: "Bus", via_shutdown: bool) -> None:
    """The listener's removal callback stays safe through and after its owner's teardown.

    Each listener carries its Bus's removal callback, so BusService calls it on the teardown
    removal and on any later removal. Teardown clears the natural keys before removing, so
    neither writes removed_at (shutdown becomes retired_at through reconciliation). The
    walk-away path (AppLifecycleInstances.remove_instance_registrations) skips on_shutdown
    and calls remove_all_listeners directly.
    """
    cancelled_db_ids: list[int] = []

    def mock_add(listener: "Listener", _registration: object) -> None:
        listener.mark_registered(5)
        bus.hassette.bus_service.router.add_route(listener.topic, listener)

    def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled):
        _, listener = await register_once_listener(bus)
        if via_shutdown:
            await bus.on_shutdown()
        else:
            bus.remove_all_listeners()
        assert listener.is_cancelled, "teardown must remove the routed listener"

        listener.notify_removed()  # a late removal, after the owner is gone

    assert bus._registered_listeners == {}
    assert cancelled_db_ids == [], "teardown and later removals must not write removed_at"


async def test_callback_no_op_when_key_already_gone(bus: "Bus") -> None:
    """Invoking the removal callback after its key is already gone is a safe no-op.

    This is the tolerance that makes orphaned once-fires after hot-reload safe: when a
    listener's natural key has already been popped (by a prior removal, or by its owner's
    teardown), the callback finds was_present=False and must neither
    crash nor write removed_at.
    """
    # Register a listener so we have something to fire
    with mock_add_listener(bus):
        key, listener = await register_once_listener(bus)

    # Simulate: callback is replaced (e.g. by a new Bus after hot-reload)
    # Pop the key first so the callback has nothing to pop
    bus._registered_listeners.pop(key, None)

    listener.mark_registered(9)
    mark_cancelled = MagicMock()
    with stub_bus_service(bus, mark_listener_cancelled=mark_cancelled):
        # This must be a no-op: no crash, and no removed_at write for an already-gone key.
        invoke_removal_callback(bus, listener)
    mark_cancelled.assert_not_called()


# late removal of a replaced listener keeps the replacement tracked


async def register_and_replace(bus: "Bus", cancelled_db_ids: list[int]) -> "tuple[Listener, Listener]":
    """Register a once-listener, then replace it under the same name; return (old, new) listeners.

    Must run inside `stub_bus_service`. The replace writes no removed_at for the old listener: the replacement's
    upsert claims the same row.
    """
    _, old = await register_once_listener(bus)
    sub_new = bus.on(topic="test.topic", handler=handler_b, name=ONCE_NAME, once=True, if_exists="replace")
    assert cancelled_db_ids == [], "the replace writes no removed_at for the old listener"
    return old, sub_new.listener


@pytest.mark.parametrize("late_removal", ["once_fire", "stale_cancel"])
async def test_late_removal_of_replaced_listener_keeps_replacement(bus: "Bus", late_removal: str) -> None:
    """A once-listener's handler re-arms itself with if_exists='replace'; the old listener's late removal is a no-op.

    once_fire: BusService._dispatch's finally removes the old listener after the handler returned, firing the
    removal callback. stale_cancel: a leftover Subscription for the old listener calls Bus.remove_listener.
    Either way the key must still map to the replacement, so if_exists='error' keeps raising, and the
    shared row (the upsert returns the replaced listener's id to its replacement) is never marked cancelled.
    """
    db_ids: dict[tuple[str, str | None, str, str], int] = {}
    cancelled_db_ids: list[int] = []

    def mock_add(listener: "Listener", _registration: object) -> None:
        # Mirror the natural-key upsert: re-registering the same key returns the existing row's id.
        db_id = db_ids.setdefault(bus._listener_natural_key(listener), len(db_ids) + 1)
        listener.mark_registered(db_id)

    def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled):
        old, new = await register_and_replace(bus, cancelled_db_ids)
        assert old.db_id == new.db_id, "the replacement reuses the replaced listener's row"

        if late_removal == "once_fire":
            invoke_removal_callback(bus, old)
        else:
            bus.remove_listener(old)

        assert bus._registered_listeners[listener_key(bus, name=ONCE_NAME)] is new
        with pytest.raises(DuplicateListenerError):
            bus.on(topic="test.topic", handler=handler_a, name=ONCE_NAME, once=True)

    assert cancelled_db_ids == [], "a superseded listener's late removal must not mark the shared row removed"
