"""Tests for shutdown propagation.

Verifies:
- shutdown() is idempotent, and initialize()/start() reset its completion state
- children shut down in reverse order, tolerating errors and skipping completed children
- leaf resources and Service subclasses propagate the same way
"""

import asyncio
from typing import Any

import pytest
from hassette_wire import ResourceStatus

from hassette.resources.lifecycle import start
from hassette.resources.operations import ordered_children_for_shutdown
from hassette.testing import wait_for
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.conftest import ConcreteResource, wait_for_running

from .conftest import (
    ErrorChild,
    OrderTrackingChild,
    ShutdownCounter,
    SimpleParent,
    SimpleService,
    make_initialized_shutdown_counter,
    make_parent_with_child,
    shutdown_order,
)


async def test_shutdown_completed_prevents_double_shutdown():
    """Calling shutdown() twice only runs on_shutdown once."""
    resource = await make_initialized_shutdown_counter()

    await resource.shutdown()
    await resource.shutdown()  # second call should be a no-op

    assert resource.shutdown_count == 1, f"Expected 1 shutdown, got {resource.shutdown_count}"


async def test_shutdown_completed_reset_by_initialize():
    """After shutdown then initialize, shutdown() works again."""
    resource = await make_initialized_shutdown_counter()

    await resource.shutdown()
    assert resource.shutdown_count == 1

    await resource.initialize()
    await resource.shutdown()
    assert resource.shutdown_count == 2, f"Expected 2 shutdowns, got {resource.shutdown_count}"


async def test_shutdown_event_cleared_by_initialize():
    """initialize() clears shutdown_event so it is not set."""
    resource = await make_initialized_shutdown_counter()

    await resource.shutdown()
    assert resource.shutdown_event.is_set(), "shutdown_event should be set after shutdown"

    await resource.initialize()
    assert not resource.shutdown_event.is_set(), "shutdown_event should be cleared after initialize"


async def test_start_resets_shutdown_completed():
    """start() after a restart-safe shutdown consumes its outcome and records the new attempt before returning."""
    resource = await make_initialized_shutdown_counter()

    await resource.shutdown()
    assert resource.shutdown_completed is True

    attempt = start(resource)
    assert resource.shutdown_completed is False
    assert resource._init_task is attempt

    await attempt
    await resource.shutdown()


@pytest.mark.parametrize("stopped_before", [False, True], ids=["first-start", "after-a-shutdown"])
async def test_shutdown_in_the_same_turn_as_start_leaves_the_resource_stopped(stopped_before: bool):
    """shutdown() right after start(), with no await between, stops the attempt before any of it runs."""
    resource = GatedShutdownResource(make_mock_hassette(sealed=False))
    resource.release_shutdown.set()
    if stopped_before:
        await resource.shutdown()

    attempt = start(resource)
    outcome = await resource.shutdown()

    assert outcome.is_restart_safe is True
    assert attempt.cancelled()
    assert resource.initialize_count == 0
    assert resource.status == ResourceStatus.STOPPED


class GatedShutdownResource(ConcreteResource):
    """Counts initializations, and holds ``on_shutdown()`` until ``release_shutdown`` is set."""

    def __init__(self, hassette: Any) -> None:
        super().__init__(hassette)
        self.initialize_count = 0
        self.shutdown_entered = asyncio.Event()
        self.release_shutdown = asyncio.Event()

    async def on_initialize(self) -> None:
        self.initialize_count += 1

    async def on_shutdown(self) -> None:
        self.shutdown_entered.set()
        await self.release_shutdown.wait()


async def test_start_is_refused_from_the_moment_shutdown_is_called():
    """start() raises before the shutdown coordinator's first turn, and the resource stays stopped."""
    resource = GatedShutdownResource(make_mock_hassette(sealed=False))
    resource.release_shutdown.set()
    await resource.initialize()
    refusals: list[RuntimeError] = []

    def start_during_shutdown() -> None:
        assert resource.shutting_down
        assert not resource.shutdown_entered.is_set()
        with pytest.raises(RuntimeError, match="shutting down") as caught:
            start(resource)
        refusals.append(caught.value)

    shutdown_call = asyncio.create_task(resource.shutdown())
    # Runs behind shutdown()'s first turn, which creates the coordinator, and ahead of the coordinator's own.
    asyncio.get_running_loop().call_soon(start_during_shutdown)
    await asyncio.wait_for(shutdown_call, timeout=HANG_GUARD_TIMEOUT_SECONDS)

    # A failed assertion in a call_soon() callback doesn't fail the test, so this is what proves it passed.
    assert len(refusals) == 1
    assert resource.status == ResourceStatus.STOPPED
    assert resource.initialize_count == 1


async def test_start_and_initialize_raise_during_a_shutdown_and_work_after_it():
    """Neither front door waits for a running shutdown, so repeating shutdown() leaves the resource stopped."""
    resource = GatedShutdownResource(make_mock_hassette(sealed=False))
    await resource.initialize()
    first_shutdown = asyncio.create_task(resource.shutdown())
    await asyncio.wait_for(resource.shutdown_entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    with pytest.raises(RuntimeError, match="shutting down"):
        start(resource)
    with pytest.raises(RuntimeError, match="shutting down"):
        await asyncio.wait_for(resource.initialize(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    second_shutdown = asyncio.create_task(resource.shutdown())
    resource.release_shutdown.set()
    await asyncio.wait_for(asyncio.gather(first_shutdown, second_shutdown), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert resource.status == ResourceStatus.STOPPED
    assert resource.initialize_count == 1

    await resource.initialize()
    assert resource.status == ResourceStatus.RUNNING
    assert resource.initialize_count == 2
    await resource.shutdown()


async def test_ordered_children_for_shutdown_returns_reversed():
    """ordered_children_for_shutdown() returns children in reverse insertion order."""
    hassette = make_mock_hassette(sealed=False)
    parent = SimpleParent(hassette)

    child_a = parent.add_child(ShutdownCounter)
    child_b = parent.add_child(ShutdownCounter)
    child_c = parent.add_child(ShutdownCounter)

    ordered = ordered_children_for_shutdown(parent)
    assert ordered == [child_c, child_b, child_a], f"Expected [C, B, A], got {ordered}"


async def test_shutdown_propagates_to_children_in_reverse_order():
    """Parent with 3 children: shutdown propagates in reverse insertion order."""
    parent, child_a = make_parent_with_child(shutdown_order, OrderTrackingChild)
    child_b = parent.add_child(OrderTrackingChild)
    child_c = parent.add_child(OrderTrackingChild)

    await parent.initialize()
    await child_a.initialize()
    await child_b.initialize()
    await child_c.initialize()

    await parent.shutdown()

    # Children should be shut down in reverse insertion order: C, B, A
    assert shutdown_order == [
        child_c.unique_name,
        child_b.unique_name,
        child_a.unique_name,
    ], f"Expected reverse order, got {shutdown_order}"


async def test_shutdown_propagation_error_tolerance():
    """Middle child raises during shutdown; other children still shut down."""
    parent, child_a = make_parent_with_child(shutdown_order, OrderTrackingChild)
    child_b = parent.add_child(ErrorChild)  # will raise
    child_c = parent.add_child(OrderTrackingChild)

    await parent.initialize()
    await child_a.initialize()
    await child_b.initialize()
    await child_c.initialize()

    await parent.shutdown()

    # All three children should have had on_shutdown called (ErrorChild appends before raising)
    assert child_c.unique_name in shutdown_order
    assert child_b.unique_name in shutdown_order
    assert child_a.unique_name in shutdown_order
    assert len(shutdown_order) == 3


async def test_shutdown_propagation_skips_completed_children():
    """Pre-shutting down a child means parent propagation is a no-op for that child."""
    hassette = make_mock_hassette(sealed=False)
    parent = SimpleParent(hassette)

    child = parent.add_child(ShutdownCounter)

    await parent.initialize()
    await child.initialize()

    # Pre-shutdown the child directly
    await child.shutdown()
    assert child.shutdown_count == 1

    # Now shutdown the parent — propagation calls child.shutdown() again,
    # but shutdown_completed makes it a no-op
    await parent.shutdown()
    assert child.shutdown_count == 1, f"Expected 1, got {child.shutdown_count}"


async def test_shutdown_propagation_with_no_children():
    """Leaf Resource (no children) shuts down normally without errors."""
    hassette = make_mock_hassette(sealed=False)
    leaf = ShutdownCounter(hassette)

    await leaf.initialize()
    await leaf.shutdown()

    assert leaf.shutdown_count == 1
    assert leaf.shutdown_completed is True


async def test_service_inherits_shutdown_propagation():
    """Service subclass with children propagates shutdown after serve task cancellation."""
    shutdown_order.clear()
    hassette = make_mock_hassette(sealed=False)
    parent_svc = SimpleService(hassette)

    child_a = parent_svc.add_child(OrderTrackingChild)
    child_b = parent_svc.add_child(OrderTrackingChild)

    await parent_svc.initialize()
    await child_a.initialize()
    await child_b.initialize()

    await wait_for_running(parent_svc)

    await parent_svc.shutdown()

    # Children shut down in reverse order: B, A
    assert shutdown_order == [
        child_b.unique_name,
        child_a.unique_name,
    ], f"Expected reverse order, got {shutdown_order}"


class SlowToCancelInitializer(ConcreteResource):
    """Takes until ``release`` to unwind once its ``on_initialize()`` is cancelled."""

    def __init__(self, hassette: Any) -> None:
        super().__init__(hassette)
        self.entered = asyncio.Event()
        self.cancelling = asyncio.Event()
        self.release = asyncio.Event()
        self.shutdown_hook_ran = False

    async def on_initialize(self) -> None:
        self.entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelling.set()
            await self.release.wait()
            raise

    async def on_shutdown(self) -> None:
        self.shutdown_hook_ran = True


async def test_cancelling_the_coordinator_while_an_initializer_unwinds_skips_the_shutdown_hooks():
    """The coordinator's own cancellation must propagate, not be swallowed as if it were the initializer's,
    or a force-terminated shutdown would carry on into its hooks (issue #4626).
    """
    resource = SlowToCancelInitializer(make_mock_hassette(sealed=False))
    attempt = start(resource)
    await asyncio.wait_for(resource.entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    shutdown_call = asyncio.create_task(resource.shutdown())
    try:
        await asyncio.wait_for(resource.cancelling.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        coordinator = resource._shutdown_task
        assert coordinator is not None
        # It has to be waiting on the initializer: cancelled before its first turn, it would never run at all.
        coro: Any = coordinator.get_coro()
        await wait_for(lambda: coro.cr_await is not None, desc="coordinator waiting")
        coordinator.cancel()
    finally:
        resource.release.set()
    await asyncio.wait([shutdown_call, attempt], timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert coordinator.cancelled()
    assert resource.shutdown_hook_ran is False
