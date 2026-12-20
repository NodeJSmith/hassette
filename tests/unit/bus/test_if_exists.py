"""Tests for if_exists="error"|"skip"|"replace" on bus registration.

Covers:
- if_exists accepted on on(), add_listener, and **opts methods (on_call_service)
- if_exists="error" (and omission) raises DuplicateListenerError
- if_exists="skip" with matching config returns subscription; one listener left
- if_exists="skip" with differing config raises ValueError naming changed fields
- if_exists="replace" cancels old, registers new on same row; returns new subscription
- Bus.remove_listener spawns mark_listener_cancelled when db_id is set
- Replace awaits the old listener's mark_listener_cancelled before registering the new one
- add_listener returns a Subscription; skip-returns-existing case
- Two identical skip calls return subscription both times, one listener total
- skip after same-name-different-config raises ValueError listing changed fields
- replace leaves one routed listener (new) with unchanged db_id; cancelled_at cleared
- error/default raises DuplicateListenerError
- Subscription.cancel() without re-registration triggers mark_listener_cancelled
- add_listener returns Subscription including skip-returns-existing case
"""

import asyncio
import typing
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import ResourceStatus

from hassette.bus.listeners import Listener, Subscription
from hassette.exceptions import DuplicateListenerError
from hassette.types import HandlerType
from tests.support.helpers import create_listener

from .conftest import capture_bus_spawns, listener_key, mock_add_listener

if typing.TYPE_CHECKING:
    from hassette.bus.bus import Bus


async def handler_a(event) -> None:
    pass


async def handler_b(event) -> None:
    pass


def make_bus_listener(bus: "Bus", *, handler: HandlerType = handler_a, name: str = "test_listener") -> Listener:
    """Build a listener whose identity fields (app key, instance name, owner) come off `bus`."""
    assert bus.parent is not None
    return create_listener(
        handler=handler,
        app_key=bus.parent.app_key,
        name=name,
        owner_id=bus.owner_id,
    )


async def test_error_default_raises_on_duplicate(bus: "Bus") -> None:
    """Omitting if_exists under an existing key raises DuplicateListenerError."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(DuplicateListenerError):
            await bus.on(topic="test.topic", handler=handler_b, name="my_listener")


async def test_error_explicit_raises_on_duplicate(bus: "Bus") -> None:
    """if_exists='error' explicitly raises DuplicateListenerError."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(DuplicateListenerError):
            await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="error")


async def test_error_via_on_call_service(bus: "Bus") -> None:
    """if_exists reaches **opts methods like on_call_service."""
    with mock_add_listener(bus):
        await bus.on_call_service(handler=handler_a, name="svc_listener")
        with pytest.raises(DuplicateListenerError):
            await bus.on_call_service(handler=handler_b, name="svc_listener", if_exists="error")


# skip idempotent re-registration


async def test_skip_identical_config_returns_subscription(bus: "Bus") -> None:
    """Skip with identical config returns a subscription."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    assert sub2 is not None
    assert isinstance(sub2, Subscription)


async def test_skip_returns_existing_listener(bus: "Bus") -> None:
    """Skip returns a subscription wrapping the existing listener."""
    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    # The existing listener should be the same object
    assert sub2.listener is sub1.listener


async def test_skip_leaves_one_listener_in_registry(bus: "Bus") -> None:
    """Two skip calls leave exactly one listener in the per-bus registry."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    key = listener_key(bus)
    # Only one entry in the registry
    assert key in bus._registered_listeners
    assert len(bus._registered_listeners) == 1


async def test_registration_failure_rolls_back_registry_key(bus: "Bus") -> None:
    """A failed add_listener must not leave a phantom key — a retry under the same name succeeds."""
    key = listener_key(bus)

    with mock_add_listener(bus) as mock:
        mock.side_effect = RuntimeError("registration boom")
        with pytest.raises(RuntimeError, match="registration boom"):
            await bus.on(topic="test.topic", handler=handler_a, name="my_listener")

    # The reserved key was rolled back, so nothing is left behind.
    assert key not in bus._registered_listeners

    # A fresh registration under the same name is not blocked by a phantom collision.
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
    assert key in bus._registered_listeners


async def test_registration_cancelled_mid_add_rolls_back_registry_key(bus: "Bus") -> None:
    """Cancelling a registration inside add_listener must not leave a phantom key blocking retries."""
    key = listener_key(bus)
    entered = asyncio.Event()

    async def blocking_register(_reg: object) -> int:
        entered.set()
        await asyncio.Event().wait()  # never set: only cancellation gets out
        return 1

    # Block at the DB boundary so the real BusService.add_listener runs up to its executor await.
    register = cast("MagicMock", bus.hassette.bus_service._executor.register_listener)
    register.side_effect = blocking_register
    task = asyncio.create_task(bus.on(topic="test.topic", handler=handler_a, name="my_listener"))
    await asyncio.wait_for(entered.wait(), timeout=1)
    assert key in bus._registered_listeners, "key is reserved while add_listener is in flight"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert key not in bus._registered_listeners
    assert bus.hassette.bus_service.router.get_topic_listeners("test.topic") == []

    register.side_effect = None
    register.return_value = 1
    await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
    assert key in bus._registered_listeners


async def test_replace_then_add_listener_fails_propagates(bus: "Bus") -> None:
    """When if_exists='replace' has already cancelled the old listener but the new
    add_listener call then fails, the exception propagates (no silent degradation) and the
    key is left open for a later retry — no handler stays stuck routed under this name.
    """
    key = listener_key(bus)

    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")

    async def failing_add(_listener) -> int:
        raise RuntimeError("db down")

    bus.hassette.bus_service.add_listener = failing_add  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(RuntimeError, match="db down"):
        await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert sub1.listener.is_cancelled, "the replaced listener was cancelled before the failed add"
    assert key not in bus._registered_listeners, "no phantom key should remain after a failed replace"

    # The name is free again — a following registration is not blocked.
    with mock_add_listener(bus):
        sub2 = await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
    assert sub2.listener.identity.name == "my_listener"


async def test_failed_registration_does_not_evict_concurrent_replace(bus: "Bus") -> None:
    """A failed add must not pop a key a concurrent replace already re-pointed to a new listener."""
    key = listener_key(bus)

    gate = asyncio.Event()
    calls: list[Listener] = []

    async def add_side_effect(listener: Listener) -> int:
        calls.append(listener)
        if len(calls) == 1:
            # First registration (A): block, then fail while the second is in flight.
            await gate.wait()
            raise RuntimeError("A failed")
        return 1  # Second registration (B): succeed.

    bus.hassette.bus_service.add_listener = AsyncMock(side_effect=add_side_effect)

    # Task A reserves the key, then suspends inside add_listener on the gate.
    task_a = asyncio.create_task(bus.on(topic="test.topic", handler=handler_a, name="my_listener"))
    for _ in range(10):
        await asyncio.sleep(0)
        if key in bus._registered_listeners:
            break
    listener_a = bus._registered_listeners[key]

    # B replaces: removes A's reservation, re-points the key at listener B, registers B.
    await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
    listener_b = bus._registered_listeners[key]
    assert listener_b is not listener_a

    # Let A fail. Its except block must leave B's mapping intact.
    gate.set()
    with pytest.raises(RuntimeError, match="A failed"):
        await task_a

    assert bus._registered_listeners.get(key) is listener_b


async def test_skip_does_not_call_add_listener_twice(bus: "Bus") -> None:
    """Skip does not register a second listener (add_listener called once)."""
    with mock_add_listener(bus) as add_mock:
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    assert add_mock.call_count == 1, "add_listener should only be called once (not on skip)"


async def test_skip_via_on_call_service(bus: "Bus") -> None:
    """if_exists='skip' reaches on_call_service via **opts."""
    with mock_add_listener(bus):
        sub1 = await bus.on_call_service(handler=handler_a, name="svc_listener")
        sub2 = await bus.on_call_service(handler=handler_a, name="svc_listener", if_exists="skip")

    assert sub2.listener is sub1.listener


async def test_skip_via_on_call_service_with_mapping_where(bus: "Bus") -> None:
    """A mapping where= builds an equal ServiceDataWhere each time, so skip returns the existing listener."""
    where = {"entity_id": "light.kitchen"}
    with mock_add_listener(bus):
        sub1 = await bus.on_call_service(handler=handler_a, name="svc_listener", where=where)
        sub2 = await bus.on_call_service(handler=handler_a, name="svc_listener", where=where, if_exists="skip")

    assert sub2.listener is sub1.listener


# skip with drift raises ValueError


async def test_skip_drift_raises_value_error(bus: "Bus") -> None:
    """Skip with different handler raises ValueError."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(ValueError, match="configuration has changed"):
            await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="skip")


async def test_skip_drift_error_names_changed_fields(bus: "Bus") -> None:
    """ValueError names the changed fields when skip detects config drift."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(ValueError, match="configuration has changed") as exc_info:
            await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="skip")

    msg = str(exc_info.value)
    assert "handler" in msg


async def test_skip_drift_after_mutating_mapping_where_raises(bus: "Bus") -> None:
    """Mutating a reused where= mapping after registering is drift, not a match for the old listener."""
    where = {"entity_id": "light.kitchen"}
    with mock_add_listener(bus):
        await bus.on_call_service(handler=handler_a, name="svc_listener", where=where)
        where["entity_id"] = "light.office"
        with pytest.raises(ValueError, match="configuration has changed"):
            await bus.on_call_service(handler=handler_a, name="svc_listener", where=where, if_exists="skip")


async def test_skip_drift_with_predicate_change_notes_lambda_identity(bus: "Bus") -> None:
    """Skip drift on a changed predicate appends a note about lambda/closure identity comparison.

    Two freshly-built lambdas with identical bodies compare unequal by identity, so a
    predicate-only drift is a realistic trap this note is meant to warn about.
    """
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener", where=lambda _e: True)
        with pytest.raises(ValueError, match="configuration has changed") as exc_info:
            await bus.on(
                topic="test.topic", handler=handler_a, name="my_listener", where=lambda _e: True, if_exists="skip"
            )

    msg = str(exc_info.value)
    assert "predicate" in msg
    assert "lambda/closure predicates compare by identity" in msg
    assert "if_exists='replace'" in msg


# replace cancels old, registers new


async def test_replace_cancels_old_listener(bus: "Bus") -> None:
    """Replace cancels the existing listener."""
    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        old_listener = sub1.listener
        await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert old_listener.is_cancelled, "Old listener should be cancelled after replace"


async def test_replace_leaves_one_routed_listener(bus: "Bus") -> None:
    """Replace leaves exactly one listener in the registry (the new one)."""
    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    key = listener_key(bus)
    assert key in bus._registered_listeners
    # The stored listener should be the new one
    stored = bus._registered_listeners[key]
    assert stored is sub2.listener
    assert stored is not sub1.listener


async def test_replace_returns_subscription_to_new_listener(bus: "Bus") -> None:
    """Replace returns a subscription to the new listener."""
    with mock_add_listener(bus):
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert sub2 is not None
    assert isinstance(sub2, Subscription)
    assert sub2.listener is not sub1.listener
    assert sub2.listener.invoker.orig_handler is handler_b


async def test_replace_db_id_preserved(bus: "Bus") -> None:
    """Replace preserves the db_id of the natural-key row (row-id preservation)."""
    # Use a mock that returns db_id=42 on first call
    first_call_made = False

    async def mock_add(listener):
        nonlocal first_call_made
        if not first_call_made:
            first_call_made = True
            listener.mark_registered(42)
            return 42
        listener.mark_registered(42)  # same db_id from upsert
        return 42

    original = bus.hassette.bus_service.add_listener
    bus.hassette.bus_service.add_listener = mock_add
    try:
        sub1 = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub1.listener.db_id == 42

        sub2 = await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
        # New listener gets same db_id (upsert row-id preservation)
        assert sub2.listener.db_id == 42
    finally:
        bus.hassette.bus_service.add_listener = original


# cancel path spawns mark_listener_cancelled


async def test_cancel_subscription_spawns_mark_cancelled(bus: "Bus") -> None:
    """Subscription.cancel() spawns mark_listener_cancelled when db_id is set."""
    cancelled_db_ids: list[int] = []

    async def mock_add(listener):
        listener.mark_registered(99)
        return 99

    async def mock_mark_cancelled(db_id: int) -> None:
        cancelled_db_ids.append(db_id)

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        sub = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub.listener.db_id == 99

        sub.cancel()
        # Run the spawned coroutine
        for coro in spawned:
            await coro

    assert 99 in cancelled_db_ids, "mark_listener_cancelled should have been called with db_id=99"


async def test_cancel_no_db_id_no_spawn(bus: "Bus") -> None:
    """If db_id is not set (None), mark_listener_cancelled is not spawned."""

    async def mock_add(_listener):
        # Do NOT call mark_registered — db_id stays None
        return 0

    with capture_bus_spawns(bus, add_listener=mock_add) as spawned:
        sub = await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub.listener.db_id is None

        sub.cancel()

    assert len(spawned) == 0, "No spawn should occur when db_id is None"


async def test_replace_marks_old_cancelled_before_registering_new(bus: "Bus") -> None:
    """Replace awaits the old listener's mark_listener_cancelled before the replacement's add_listener.

    Both writes target the same natural-key row, so the removed_at write must land first (#4801).
    """
    writes: list[tuple[str, int | None]] = []

    async def mock_add(listener):
        writes.append(("add", listener.db_id))
        listener.mark_registered(10)
        return 10

    async def mock_mark_cancelled(db_id: int) -> None:
        writes.append(("cancel", db_id))

    with capture_bus_spawns(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled) as spawned:
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert writes == [("add", None), ("cancel", 10), ("add", None)]
    assert spawned == [], "the cancel-old write is awaited inline, not spawned"


# add_listener returns Subscription


async def test_add_listener_returns_subscription(bus: "Bus") -> None:
    """add_listener returns a Subscription."""
    with mock_add_listener(bus):
        listener = make_bus_listener(bus)
        result = await bus.add_listener(listener)

    assert isinstance(result, Subscription)
    assert result.listener is listener


async def test_add_listener_skip_returns_existing_subscription(bus: "Bus") -> None:
    """add_listener with if_exists='skip' returns subscription to existing listener."""
    with mock_add_listener(bus):
        listener1 = make_bus_listener(bus)
        sub1 = await bus.add_listener(listener1)

        listener2 = make_bus_listener(bus)
        sub2 = await bus.add_listener(listener2, if_exists="skip")

    assert sub2.listener is sub1.listener, "skip should return existing listener's subscription"


# if_exists accepted on on() explicitly


async def test_if_exists_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists parameter."""
    with mock_add_listener(bus):
        # Should not raise TypeError — if_exists is a valid param on on()
        sub = await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="error")
    assert sub is not None


async def test_if_exists_skip_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists='skip'."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        # Should not raise
        sub = await bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")
    assert sub is not None


async def test_if_exists_replace_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists='replace'."""
    with mock_add_listener(bus):
        await bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub = await bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
    assert sub is not None


@pytest.mark.parametrize(
    ("method", "filters"),
    [
        ("on_hassette_message", {"message": "tracker_done"}),
        ("on_component_loaded", {"component": "light"}),
        ("on_hassette_service_status", {"status": ResourceStatus.RUNNING}),
        ("on_app_state_changed", {"app_key": "my_app", "status": ResourceStatus.RUNNING}),
    ],
)
async def test_skip_identical_filtered_registration_is_not_drift(
    bus: "Bus", method: str, filters: dict[str, typing.Any]
) -> None:
    """Re-registering a filtered convenience method with the same filter value is skipped, not drift."""
    register = getattr(bus, method)
    with mock_add_listener(bus):
        sub1 = await register(**filters, handler=handler_a, name="my_listener")
        sub2 = await register(**filters, handler=handler_a, name="my_listener", if_exists="skip")

    assert sub2.listener is sub1.listener
