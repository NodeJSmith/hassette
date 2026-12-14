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

from .conftest import capture_bus_spawns, listener_key, mock_add_listener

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
        await bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)
        with pytest.raises(DuplicateListenerError):
            await bus.on(topic="test.topic", handler=handler_b, name="once_listener", once=True)


async def test_once_listener_key_tracked_in_registered_listeners(bus: "Bus") -> None:
    """A once=True listener's natural key is stored in _registered_listeners."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)

    assert listener_key(bus, name=ONCE_NAME) in bus._registered_listeners


async def test_once_if_exists_replace_works(bus: "Bus") -> None:
    """once=True with if_exists='replace' cancels old and registers new."""
    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="once_listener", once=True)
        sub2 = await bus.on(topic="test.topic", handler=handler_b, name="once_listener", once=True, if_exists="replace")

    assert sub1.listener.is_cancelled
    assert sub2.listener is not sub1.listener


# once-fire releases the key (new registration succeeds)


async def register_once_listener(bus: "Bus") -> "tuple[tuple[str, str | None, str, str], Listener]":
    """Register the `once_listener` once-listener on `test.topic`; return its natural key and `Listener`."""
    await bus.on(topic="test.topic", handler=handler_a, name=ONCE_NAME, once=True)
    key = listener_key(bus, name=ONCE_NAME)
    return key, bus._registered_listeners[key]


def invoke_removal_callback(bus: "Bus", listener: "Listener") -> None:
    """Fire `listener`'s removal callback, as BusService.remove_listener does on once-fire."""
    assert listener._on_removed == bus._on_listener_removed, "Bus must attach its removal callback to the listener"
    listener.notify_removed()


async def test_once_key_released_after_fire(bus: "Bus") -> None:
    """After a once-listener fires, a new registration under the same key succeeds."""
    call_count = 0

    async def mock_add(listener: "Listener") -> int:
        nonlocal call_count
        call_count += 1
        listener.mark_registered(call_count)
        return call_count

    async def mock_mark_cancelled(_db_id: int) -> None:
        pass

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        key, listener = await register_once_listener(bus)
        invoke_removal_callback(bus, listener)

        # Run spawned coroutines (mark_listener_cancelled)
        for coro in spawned:
            await coro

        # Key must be released
        assert key not in bus._registered_listeners, "Natural key must be released after once-fire"

        # Now re-register under same key — must succeed without raising
        sub2 = await bus.on(topic="test.topic", handler=handler_b, name=ONCE_NAME, once=True)
        assert sub2 is not None


# once-fire spawns mark_listener_cancelled


async def test_once_fire_spawns_mark_listener_cancelled(bus: "Bus") -> None:
    """When a once-listener fires (removal callback invoked), cancelled_at is set."""
    cancelled_db_ids: list[int] = []
    db_id_assigned = 77

    async def mock_add(listener: "Listener") -> int:
        listener.mark_registered(db_id_assigned)
        return db_id_assigned

    async def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        _, listener = await register_once_listener(bus)
        invoke_removal_callback(bus, listener)

        for coro in spawned:
            await coro

    assert db_id_assigned in cancelled_db_ids, (
        f"mark_listener_cancelled should have been called with db_id={db_id_assigned}"
    )


async def test_once_fire_callback_no_crash_when_no_db_id(bus: "Bus") -> None:
    """Removal callback does not crash or spawn when db_id is not set."""

    async def mock_add(_listener: "Listener") -> int:
        # Simulated failure mode: skip mark_registered so db_id stays None. The real
        # BusService.add_listener always calls mark_registered, so this exercises the
        # defensive `db_id is not None` guard against a path that cannot occur in production.
        return 0

    with capture_bus_spawns(bus, add_listener=mock_add) as spawned:
        _, listener = await register_once_listener(bus)
        assert listener.db_id is None
        # Should not crash even with no db_id
        invoke_removal_callback(bus, listener)

    assert len(spawned) == 0, "No spawn when db_id is None"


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

    async def mock_add(listener: "Listener") -> int:
        listener.mark_registered(5)
        bus.hassette.bus_service.router.add_route(listener.topic, listener)
        return 5

    async def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        _, listener = await register_once_listener(bus)
        if via_shutdown:
            await bus.on_shutdown()
        else:
            bus.remove_all_listeners()
        assert listener.is_cancelled, "teardown must remove the routed listener"

        listener.notify_removed()  # a late removal, after the owner is gone

        for coro in spawned:
            await coro

    assert bus._registered_listeners == {}
    assert cancelled_db_ids == [], "teardown and later removals must not write removed_at"


async def test_callback_no_op_when_key_already_gone(bus: "Bus") -> None:
    """Invoking the removal callback after its key is already gone is a safe no-op.

    This is the tolerance that makes orphaned once-fires after hot-reload safe: when a
    listener's natural key has already been popped (by a prior removal, or by its owner's
    teardown), the callback finds was_present=False and must neither
    crash nor spawn mark_listener_cancelled.
    """
    # Register a listener so we have something to fire
    with mock_add_listener(bus):
        key, listener = await register_once_listener(bus)

    # Simulate: callback is replaced (e.g. by a new Bus after hot-reload)
    # Pop the key first so the callback has nothing to pop
    bus._registered_listeners.pop(key, None)

    # Spy on spawn to prove the no-op path schedules no task — the only thing it could spawn
    # here is mark_listener_cancelled. Restore after so the patch can't leak if the fixture
    # scope ever changes.
    original_spawn = bus.hassette.bus_service.task_bucket.spawn
    spawn_spy = MagicMock()
    bus.hassette.bus_service.task_bucket.spawn = spawn_spy
    try:
        # This must be a no-op: no crash, and no cancelled_at spawn for an already-gone key.
        invoke_removal_callback(bus, listener)
        spawn_spy.assert_not_called()
    finally:
        bus.hassette.bus_service.task_bucket.spawn = original_spawn


# late removal of a replaced listener keeps the replacement tracked


async def register_and_replace(bus: "Bus", cancelled_db_ids: list[int]) -> "tuple[Listener, Listener]":
    """Register a once-listener, then replace it under the same name; return (old, new) listeners.

    Must run inside `capture_bus_spawns`. The replace awaits the old listener's mark_listener_cancelled write inline,
    before the replacement's upsert, so it lands first and spawns nothing.
    """
    _, old = await register_once_listener(bus)
    sub_new = await bus.on(topic="test.topic", handler=handler_b, name=ONCE_NAME, once=True, if_exists="replace")
    assert cancelled_db_ids == [old.db_id], "the replace writes the old listener's removed_at before registering"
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

    async def mock_add(listener: "Listener") -> int:
        # Mirror the natural-key upsert: re-registering the same key returns the existing row's id.
        db_id = db_ids.setdefault(bus._listener_natural_key(listener), len(db_ids) + 1)
        listener.mark_registered(db_id)
        return db_id

    async def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        old, new = await register_and_replace(bus, cancelled_db_ids)
        assert old.db_id == new.db_id, "the replacement reuses the replaced listener's row"
        assert spawned == [], "the replace's cancel-old write is awaited inline, not spawned"
        cancelled_db_ids.clear()

        if late_removal == "once_fire":
            invoke_removal_callback(bus, old)
        else:
            bus.remove_listener(old)

        for coro in spawned:
            await coro

        assert bus._registered_listeners[listener_key(bus, name=ONCE_NAME)] is new
        with pytest.raises(DuplicateListenerError):
            await bus.on(topic="test.topic", handler=handler_a, name=ONCE_NAME, once=True)

    assert cancelled_db_ids == [], "a superseded listener's late removal must not mark the shared row removed"
