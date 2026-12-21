"""Tests for if_exists="error"|"skip"|"replace" on bus registration.

Covers:
- if_exists accepted on on(), add_listener, and **opts methods (on_call_service)
- if_exists="error" (and omission) raises DuplicateListenerError
- if_exists="skip" with matching config returns subscription; one listener left
- if_exists="skip" with differing config raises ValueError naming changed fields
- if_exists="replace" cancels old, registers new on same row; returns new subscription
- Bus.remove_listener queues mark_listener_cancelled when db_id is set
- Replace writes no removed_at for the old listener (the new one's upsert reuses the row)
- A registration rejected while building its record changes nothing
- add_listener returns a Subscription; skip-returns-existing case
- Two identical skip calls return subscription both times, one listener total
- skip after same-name-different-config raises ValueError listing changed fields
- replace leaves one routed listener (new) with unchanged db_id; cancelled_at cleared
- error/default raises DuplicateListenerError
- Subscription.cancel() without re-registration triggers mark_listener_cancelled
- add_listener returns Subscription including skip-returns-existing case
"""

import typing
from unittest.mock import MagicMock

import pytest
from hassette_wire import ResourceStatus

from hassette.bus.listeners import Listener, Subscription
from hassette.exceptions import DuplicateListenerError
from hassette.types import HandlerType
from hassette.types.types import IfExistsPolicy
from tests.support.helpers import create_listener

from .conftest import listener_key, mock_add_listener, record_cancelled_writes, stub_bus_service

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
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(DuplicateListenerError):
            bus.on(topic="test.topic", handler=handler_b, name="my_listener")


async def test_error_explicit_raises_on_duplicate(bus: "Bus") -> None:
    """if_exists='error' explicitly raises DuplicateListenerError."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(DuplicateListenerError):
            bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="error")


async def test_error_via_on_call_service(bus: "Bus") -> None:
    """if_exists reaches **opts methods like on_call_service."""
    with mock_add_listener(bus):
        bus.on_call_service(handler=handler_a, name="svc_listener")
        with pytest.raises(DuplicateListenerError):
            bus.on_call_service(handler=handler_b, name="svc_listener", if_exists="error")


# skip idempotent re-registration


async def test_skip_identical_config_returns_subscription(bus: "Bus") -> None:
    """Skip with identical config returns a subscription."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    assert sub2 is not None
    assert isinstance(sub2, Subscription)


async def test_skip_returns_existing_listener(bus: "Bus") -> None:
    """Skip returns a subscription wrapping the existing listener."""
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    # The existing listener should be the same object
    assert sub2.listener is sub1.listener


async def test_skip_leaves_one_listener_in_registry(bus: "Bus") -> None:
    """Two skip calls leave exactly one listener in the per-bus registry."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    key = listener_key(bus)
    # Only one entry in the registry
    assert key in bus._registered_listeners
    assert len(bus._registered_listeners) == 1


@pytest.mark.parametrize("if_exists", ["error", "replace"])
async def test_rejected_registration_changes_nothing(bus: "Bus", if_exists: IfExistsPolicy) -> None:
    """A registration rejected while building its record leaves no key, no route, and any existing listener live.

    Everything that can raise runs before the collision is resolved, so a retry under the same name succeeds.
    """
    key = listener_key(bus)
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")

    service = bus.hassette.bus_service
    original_build = service.build_registration
    service.build_registration = MagicMock(side_effect=ValueError("bad record"))  # pyright: ignore[reportAttributeAccessIssue]
    try:
        with mock_add_listener(bus) as add_mock, pytest.raises(ValueError, match="bad record"):
            bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists=if_exists)
        add_mock.assert_not_called()
    finally:
        service.build_registration = original_build  # pyright: ignore[reportAttributeAccessIssue]

    assert bus._registered_listeners[key] is sub1.listener
    assert not sub1.listener.is_cancelled


async def test_skip_does_not_call_add_listener_twice(bus: "Bus") -> None:
    """Skip does not register a second listener (add_listener called once)."""
    with mock_add_listener(bus) as add_mock:
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")

    assert add_mock.call_count == 1, "add_listener should only be called once (not on skip)"


async def test_skip_via_on_call_service(bus: "Bus") -> None:
    """if_exists='skip' reaches on_call_service via **opts."""
    with mock_add_listener(bus):
        sub1 = bus.on_call_service(handler=handler_a, name="svc_listener")
        sub2 = bus.on_call_service(handler=handler_a, name="svc_listener", if_exists="skip")

    assert sub2.listener is sub1.listener


async def test_skip_via_on_call_service_with_mapping_where(bus: "Bus") -> None:
    """A mapping where= builds an equal ServiceDataWhere each time, so skip returns the existing listener."""
    where = {"entity_id": "light.kitchen"}
    with mock_add_listener(bus):
        sub1 = bus.on_call_service(handler=handler_a, name="svc_listener", where=where)
        sub2 = bus.on_call_service(handler=handler_a, name="svc_listener", where=where, if_exists="skip")

    assert sub2.listener is sub1.listener


# skip with drift raises ValueError


async def test_skip_drift_raises_value_error(bus: "Bus") -> None:
    """Skip with different handler raises ValueError."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(ValueError, match="configuration has changed"):
            bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="skip")


async def test_skip_drift_error_names_changed_fields(bus: "Bus") -> None:
    """ValueError names the changed fields when skip detects config drift."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        with pytest.raises(ValueError, match="configuration has changed") as exc_info:
            bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="skip")

    msg = str(exc_info.value)
    assert "handler" in msg


async def test_skip_drift_after_mutating_mapping_where_raises(bus: "Bus") -> None:
    """Mutating a reused where= mapping after registering is drift, not a match for the old listener."""
    where = {"entity_id": "light.kitchen"}
    with mock_add_listener(bus):
        bus.on_call_service(handler=handler_a, name="svc_listener", where=where)
        where["entity_id"] = "light.office"
        with pytest.raises(ValueError, match="configuration has changed"):
            bus.on_call_service(handler=handler_a, name="svc_listener", where=where, if_exists="skip")


async def test_skip_drift_with_predicate_change_notes_lambda_identity(bus: "Bus") -> None:
    """Skip drift on a changed predicate appends a note about lambda/closure identity comparison.

    Two freshly-built lambdas with identical bodies compare unequal by identity, so a
    predicate-only drift is a realistic trap this note is meant to warn about.
    """
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener", where=lambda _e: True)
        with pytest.raises(ValueError, match="configuration has changed") as exc_info:
            bus.on(topic="test.topic", handler=handler_a, name="my_listener", where=lambda _e: True, if_exists="skip")

    msg = str(exc_info.value)
    assert "predicate" in msg
    assert "lambda/closure predicates compare by identity" in msg
    assert "if_exists='replace'" in msg


# replace cancels old, registers new


async def test_replace_cancels_old_listener(bus: "Bus") -> None:
    """Replace cancels the existing listener."""
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        old_listener = sub1.listener
        bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert old_listener.is_cancelled, "Old listener should be cancelled after replace"


async def test_replace_leaves_one_routed_listener(bus: "Bus") -> None:
    """Replace leaves exactly one listener in the registry (the new one)."""
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    key = listener_key(bus)
    assert key in bus._registered_listeners
    # The stored listener should be the new one
    stored = bus._registered_listeners[key]
    assert stored is sub2.listener
    assert stored is not sub1.listener


async def test_replace_returns_subscription_to_new_listener(bus: "Bus") -> None:
    """Replace returns a subscription to the new listener."""
    with mock_add_listener(bus):
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub2 = bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert sub2 is not None
    assert isinstance(sub2, Subscription)
    assert sub2.listener is not sub1.listener
    assert sub2.listener.invoker.orig_handler is handler_b


async def test_replace_db_id_preserved(bus: "Bus") -> None:
    """Replace preserves the db_id of the natural-key row (row-id preservation)."""
    # Use a mock that returns db_id=42 on first call
    first_call_made = False

    def mock_add(listener, _registration: object) -> None:
        nonlocal first_call_made
        if not first_call_made:
            first_call_made = True
            listener.mark_registered(42)
            return
        listener.mark_registered(42)  # same db_id from upsert

    original = bus.hassette.bus_service.add_listener
    bus.hassette.bus_service.add_listener = mock_add  # pyright: ignore[reportAttributeAccessIssue]
    try:
        sub1 = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub1.listener.db_id == 42

        sub2 = bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
        # New listener gets same db_id (upsert row-id preservation)
        assert sub2.listener.db_id == 42
    finally:
        bus.hassette.bus_service.add_listener = original


# cancel path queues mark_listener_cancelled


async def test_cancel_subscription_queues_mark_cancelled(bus: "Bus") -> None:
    """Subscription.cancel() queues mark_listener_cancelled at the call when db_id is set."""

    def mock_add(listener, _registration: object) -> None:
        listener.mark_registered(99)

    with record_cancelled_writes(bus, mock_add) as cancelled_db_ids:
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub.listener.db_id == 99

        sub.cancel()

    assert 99 in cancelled_db_ids, "mark_listener_cancelled should have been called with db_id=99"


async def test_repeated_cancel_queues_one_mark_cancelled(bus: "Bus") -> None:
    """A second sub.cancel() on an already-removed listener queues no second removed_at write."""

    def mock_add(listener, _registration: object) -> None:
        listener.mark_registered(99)

    with record_cancelled_writes(bus, mock_add) as cancelled_db_ids:
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener")

        sub.cancel()
        sub.cancel()

    assert cancelled_db_ids == [99]


async def test_cancel_after_a_direct_listener_cancel_still_removes_it(bus: "Bus") -> None:
    """sub.cancel() after sub.listener.cancel() unroutes the listener and frees its name, writing removed_at once."""
    router = bus.hassette.bus_service.router

    def route_and_register(listener, _registration: object) -> None:
        listener.mark_registered(99)
        router.add_route(listener.topic, listener)

    with record_cancelled_writes(bus, route_and_register) as cancelled_db_ids:
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub.listener.cancel()
        assert router.is_routed(sub.listener)

        sub.cancel()

    assert not router.is_routed(sub.listener)
    assert listener_key(bus) not in bus._registered_listeners
    assert cancelled_db_ids == [99]


async def test_cancel_no_db_id_writes_nothing(bus: "Bus") -> None:
    """If db_id is not set (None), no removed_at write is queued."""
    mark_cancelled = MagicMock()
    with mock_add_listener(bus), stub_bus_service(bus, mark_listener_cancelled=mark_cancelled):
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        assert sub.listener.db_id is None

        sub.cancel()

    mark_cancelled.assert_not_called()


async def test_replace_writes_no_removed_at_for_old(bus: "Bus") -> None:
    """Replace writes no removed_at for the old listener: the replacement's upsert claims the same row."""
    writes: list[tuple[str, int | None]] = []

    def mock_add(listener, _registration: object) -> None:
        writes.append(("add", listener.db_id))
        listener.mark_registered(10)

    def mock_mark_cancelled(db_id: int) -> None:
        writes.append(("cancel", db_id))

    with stub_bus_service(bus, add_listener=mock_add, mark_listener_cancelled=mock_mark_cancelled):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")

    assert writes == [("add", None), ("add", None)]


# add_listener returns Subscription


async def test_add_listener_returns_subscription(bus: "Bus") -> None:
    """add_listener returns a Subscription."""
    with mock_add_listener(bus):
        listener = make_bus_listener(bus)
        result = bus.add_listener(listener)

    assert isinstance(result, Subscription)
    assert result.listener is listener


async def test_add_listener_skip_returns_existing_subscription(bus: "Bus") -> None:
    """add_listener with if_exists='skip' returns subscription to existing listener."""
    with mock_add_listener(bus):
        listener1 = make_bus_listener(bus)
        sub1 = bus.add_listener(listener1)

        listener2 = make_bus_listener(bus)
        sub2 = bus.add_listener(listener2, if_exists="skip")

    assert sub2.listener is sub1.listener, "skip should return existing listener's subscription"


# if_exists accepted on on() explicitly


async def test_if_exists_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists parameter."""
    with mock_add_listener(bus):
        # Should not raise TypeError — if_exists is a valid param on on()
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="error")
    assert sub is not None


async def test_if_exists_skip_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists='skip'."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        # Should not raise
        sub = bus.on(topic="test.topic", handler=handler_a, name="my_listener", if_exists="skip")
    assert sub is not None


async def test_if_exists_replace_accepted_on_on_method(bus: "Bus") -> None:
    """on() accepts if_exists='replace'."""
    with mock_add_listener(bus):
        bus.on(topic="test.topic", handler=handler_a, name="my_listener")
        sub = bus.on(topic="test.topic", handler=handler_b, name="my_listener", if_exists="replace")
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
        sub1 = register(**filters, handler=handler_a, name="my_listener")
        sub2 = register(**filters, handler=handler_a, name="my_listener", if_exists="skip")

    assert sub2.listener is sub1.listener
