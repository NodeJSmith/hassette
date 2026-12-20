"""Contract tests for Bus synchronous registration.

These tests verify the core architectural contract: registration is synchronous —
db_id is set and the listener is routable before on_state_change() / on() returns.
"""

import typing

import pytest

from hassette.events.base import AnyEvent

if typing.TYPE_CHECKING:
    from hassette.bus import Bus
    from hassette.testing import HassetteHarness


async def handler_contract(event) -> None:
    pass


@pytest.fixture
async def contract_harness(
    hassette_harness,
    test_config,
) -> "typing.AsyncIterator[HassetteHarness]":
    """Function-scoped harness for contract tests."""
    harness = hassette_harness(test_config)
    await harness.start()
    try:
        yield harness
    finally:
        await harness.stop()


@pytest.fixture
def bus(contract_harness: "HassetteHarness") -> "Bus":
    """The Bus from the contract harness."""
    return contract_harness.bus


async def test_db_id_set_immediately_after_on_returns(
    bus: "Bus",
) -> None:
    """sub.listener.db_id is a valid integer immediately after on() returns.

    Registration allocates the id in memory before returning to the caller;
    nothing is left to await.
    """
    sub = bus.on(topic="test.contract.immediate_db_id", handler=handler_contract, name="immediate_test")

    assert sub.listener.db_id is not None, "db_id must be set immediately on return"
    assert isinstance(sub.listener.db_id, int), f"db_id must be int, got {type(sub.listener.db_id)}"
    assert sub.listener.db_id > 0, f"db_id must be a positive integer, got {sub.listener.db_id}"


async def test_listener_routable_after_registration(
    bus: "Bus",
) -> None:
    """Listener is in routing table and has a db_id immediately after on() returns.

    Under synchronous registration, both db_id assignment and route insertion
    happen inside add_listener() before returning. The listener must be fully
    ready (routable + persisted) by the time on() returns to the caller.
    """
    received: list[AnyEvent] = []

    async def capturing_handler(event: AnyEvent) -> None:
        received.append(event)

    sub = bus.on(topic="test.contract.routable", handler=capturing_handler, name="routable_test")

    # Both conditions hold immediately — no await needed
    listeners = bus.get_listeners()
    assert len(listeners) == 1, "Handler must be in routing table immediately"
    assert sub.listener.db_id is not None, "db_id must be set immediately"
    assert sub.listener.db_id > 0, "db_id must be positive"


async def test_subscription_has_no_registration_task(
    bus: "Bus",
) -> None:
    """Subscription has no registration_task field.

    db_id is the only registration identifier, and it is set before on() returns.
    """
    sub = bus.on(topic="test.contract.no_task", handler=handler_contract, name="no_task_test")

    assert not hasattr(sub, "registration_task"), "Subscription must not have registration_task field"
