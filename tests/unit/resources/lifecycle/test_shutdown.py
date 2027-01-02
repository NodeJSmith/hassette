"""Tests for shutdown propagation.

Verifies:
- shutdown() is idempotent, and initialize()/start() reset its completion state
- children shut down in reverse order, tolerating errors and skipping completed children
- leaf resources and Service subclasses propagate the same way
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

import pytest
from hassette_wire import ResourceStatus

from hassette.exceptions import ResourceFailedError, RestartRefusedError
from hassette.resources import lifecycle
from hassette.resources.lifecycle import _observe_active_initializer, start
from hassette.resources.operations import ordered_children_for_shutdown
from hassette.resources.shutdown_outcome import ShutdownOutcome, incomplete_outcome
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
    """start() spawns a joiner task; once it runs, the coordinator resets shutdown_completed.

    start() itself never assigns ``_init_task`` or resets shutdown state directly (design:
    "start() calls the public initialization front door but never assigns _init_task itself").
    Only the coordinated ``initialize()`` call the joiner makes does that, once it actually
    runs — so this test waits for that to happen instead of asserting synchronously.
    """
    resource = await make_initialized_shutdown_counter()

    await resource.shutdown()
    assert resource.shutdown_completed is True

    start(resource)
    # The pre-existing `_init_task` reference from make_initialized_shutdown_counter() is
    # already non-None (though done), so waiting on "is not None" alone would pass immediately
    # without ever letting start()'s spawned joiner run. Wait for the actual effect instead.
    await wait_for(lambda: not resource.shutdown_completed, desc="coordinator accepted new init attempt")
    assert resource._init_task is not None, "start() should have led to an init task being assigned"

    # Cleanup: await the spawned init task, then shut down
    assert resource._init_task is not None
    await resource._init_task
    await resource.shutdown()


async def test_shutdown_immediately_after_start_does_not_leave_resource_running():
    """A shutdown() called immediately after start(), with no intervening await, must not be
    overtaken by that pending start.

    Regression test: start()'s joiner does not assign ``_init_task`` synchronously -- only the
    joiner actually running ``coordinate_initialize()`` does that, which can be a full
    event-loop turn later. Without ``_pending_start_task`` tracking that pending joiner,
    ``shutdown()`` would see ``_init_task`` still ``None``, conclude there was nothing to
    cancel, and complete cleanly -- only for the still-pending
    joiner to resume afterward, consume the just-stored safe outcome, and initialize the
    resource anyway, leaving it running after the explicit shutdown had already returned.
    """
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette=hassette)

    start(resource)
    # No await between start() and shutdown(): the joiner has not had an event-loop turn yet.
    outcome = await resource.shutdown()

    assert outcome.is_restart_safe is True
    assert resource.status == ResourceStatus.STOPPED, (
        f"resource must stay STOPPED after an explicit shutdown, got {resource.status}"
    )
    assert resource._init_task is None or resource._init_task.done()
    assert resource._pending_start_task is None


async def test_shutdown_after_completed_shutdown_cancels_queued_start():
    """A shutdown() called immediately after start(), on a resource that already completed a
    prior clean shutdown, must not be overtaken by that pending start either.

    Regression test: distinct from ``test_shutdown_immediately_after_start_does_not_leave_
    resource_running`` above, which covers the *first* shutdown attempt (``_shutdown_task`` is
    still ``None`` at that point, so ``coordinate_shutdown()`` creates a
    fresh coordinator, which waits for the cancelled joiner). Here the resource
    has already shut down once, so ``_shutdown_task`` is a *completed* task -- it stays that way
    until the next accepted ``initialize()`` attempt consumes the outcome and clears it (see
    ``coordinate_initialize()``). If ``coordinate_shutdown()`` cancelled the joiner only when it
    creates a coordinator, this second ``shutdown()`` call would see a non-``None`` task and
    simply return the already-stored outcome without ever cancelling the newly-queued
    ``_pending_start_task`` -- letting that joiner resume afterward, consume the outcome, and
    initialize the resource despite the explicit shutdown having already returned.
    """
    hassette = make_mock_hassette(sealed=False)
    resource = ConcreteResource(hassette=hassette)

    await resource.initialize()
    first_outcome = await resource.shutdown()
    assert first_outcome.is_restart_safe is True

    start(resource)
    # No await between start() and shutdown(): the joiner has not had an event-loop turn yet.
    second_outcome = await resource.shutdown()

    assert second_outcome.is_restart_safe is True
    assert resource.status == ResourceStatus.STOPPED, (
        f"resource must stay STOPPED after the second explicit shutdown, got {resource.status}"
    )
    assert resource._init_task is None or resource._init_task.done()
    assert resource._pending_start_task is None


@asynccontextmanager
async def shutdown_held_before_coordinator(
    shutdown: Coroutine[Any, Any, ShutdownOutcome], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[asyncio.Task[ShutdownOutcome]]:
    """Run ``shutdown`` until its ``_shutdown_task`` is assigned, holding the coordinator before it does anything.

    Yields the task running ``shutdown``. The coordinator proceeds once the block exits.
    """
    entered = asyncio.Event()
    gate = asyncio.Event()
    run_coordinator = lifecycle._run_shutdown_coordinator

    async def gated_coordinator(*args: Any) -> ShutdownOutcome:
        entered.set()
        await gate.wait()
        return await run_coordinator(*args)

    monkeypatch.setattr(lifecycle, "_run_shutdown_coordinator", gated_coordinator)
    shutdown_call = asyncio.create_task(shutdown)
    await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    try:
        yield shutdown_call
    finally:
        gate.set()


async def test_start_before_the_shutdown_coordinator_runs_restarts_after_shutdown(monkeypatch: pytest.MonkeyPatch):
    """A start() issued once shutdown has begun waits for the outcome and restarts, even when the
    coordinator hasn't done anything yet.
    """
    resource = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    await resource.initialize()

    async with shutdown_held_before_coordinator(resource.shutdown(), monkeypatch) as shutdown_call:
        joiner = start(resource)

    outcome = await asyncio.wait_for(shutdown_call, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert outcome.is_restart_safe is True
    assert joiner is not None
    await asyncio.wait_for(joiner, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert resource.status == ResourceStatus.RUNNING

    await resource.shutdown()


class UnsafeBodyResource(ConcreteResource):
    async def _shutdown_body(self) -> ShutdownOutcome:
        return incomplete_outcome("work left running")


async def test_start_before_the_shutdown_coordinator_runs_is_refused_after_unsafe_shutdown(
    monkeypatch: pytest.MonkeyPatch,
):
    """The same start() is refused, not silently dropped, when the outcome isn't restart-safe."""
    resource = UnsafeBodyResource(hassette=make_mock_hassette(sealed=False))
    await resource.initialize()

    async with shutdown_held_before_coordinator(resource.shutdown(), monkeypatch) as shutdown_call:
        joiner = start(resource)

    outcome = await asyncio.wait_for(shutdown_call, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert outcome.is_restart_safe is False
    assert joiner is not None
    with pytest.raises(ResourceFailedError) as caught:
        await asyncio.wait_for(joiner, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert isinstance(caught.value.original, RestartRefusedError)


async def test_shutdown_cancels_only_the_start_queued_before_it(monkeypatch: pytest.MonkeyPatch):
    """shutdown() cancels an earlier queued start() before the coordinator does anything, and
    a start() issued after it gets a joiner of its own instead of the cancelled one.
    """
    resource = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    earlier_joiner: asyncio.Task[None] | None = None

    async def start_then_shutdown() -> ShutdownOutcome:
        # No await in between: the joiner must not have had an event-loop turn when shutdown begins.
        nonlocal earlier_joiner
        earlier_joiner = start(resource)
        return await resource.shutdown()

    async with shutdown_held_before_coordinator(start_then_shutdown(), monkeypatch) as shutdown_call:
        assert earlier_joiner is not None
        await asyncio.wait([earlier_joiner], timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert earlier_joiner.cancelled()
        later_joiner = start(resource)
        assert later_joiner is not earlier_joiner

    await asyncio.wait_for(shutdown_call, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert later_joiner is not None
    await asyncio.wait_for(later_joiner, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert resource.status == ResourceStatus.RUNNING

    await resource.shutdown()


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


async def test_repeated_shutdown_cancels_start_queued_while_the_first_is_running():
    """A shutdown() that joins one still in progress cancels a start() queued in between, so the
    resource stays stopped after the last call.
    """
    resource = GatedShutdownResource(make_mock_hassette(sealed=False))
    await resource.initialize()

    first_shutdown = asyncio.create_task(resource.shutdown())
    await asyncio.wait_for(resource.shutdown_entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    joiner = start(resource)
    assert joiner is not None

    second_shutdown = asyncio.create_task(resource.shutdown())
    # The hook is still held, so only the second call can have cancelled the joiner.
    await asyncio.wait([joiner], timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert joiner.cancelled()
    assert not first_shutdown.done()
    resource.release_shutdown.set()
    await asyncio.wait_for(asyncio.gather(first_shutdown, second_shutdown), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert resource.status == ResourceStatus.STOPPED
    assert resource.initialize_count == 1
    assert resource._pending_start_task is None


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


async def cancel_and_observe_start(resource: ConcreteResource) -> None:
    """Cancel the queued joiner as ``coordinate_shutdown()`` does, then wait on it as its coordinator does."""
    joiner = resource._pending_start_task
    assert joiner is not None
    joiner.cancel()
    await _observe_active_initializer(resource, joiner)


async def repeat_shutdown(resource: ConcreteResource) -> None:
    """Call shutdown() on an already-stopped resource, which cancels the queued joiner and waits on it itself."""
    await resource.shutdown()


@pytest.mark.parametrize("wait_on_joiner", [cancel_and_observe_start, repeat_shutdown])
async def test_waiting_on_a_cancelled_start_propagates_the_waiters_own_cancellation(
    wait_on_joiner: Callable[[ConcreteResource], Coroutine[Any, Any, None]],
):
    """A cancellation delivered to whoever waits on a cancelled joiner must propagate, not be swallowed
    as if it were the joiner's own ``CancelledError`` -- otherwise a force-terminated shutdown
    coordinator carries on into its shutdown hooks (issue #4626), and a cancelled repeat ``shutdown()``
    caller carries on as if it hadn't been.
    """
    resource = ConcreteResource(hassette=make_mock_hassette(sealed=False))
    await resource.shutdown()  # so repeat_shutdown() finds a finished attempt instead of creating one
    joiner_started = asyncio.Event()
    joiner_cancelling = asyncio.Event()
    release_joiner = asyncio.Event()
    reached_after = asyncio.Event()

    async def slow_to_cancel_joiner() -> None:
        try:
            joiner_started.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            joiner_cancelling.set()
            await release_joiner.wait()
            raise

    async def waiter() -> None:
        await wait_on_joiner(resource)
        reached_after.set()

    joiner = asyncio.create_task(slow_to_cancel_joiner())
    # Cancelling a task before its first turn never runs its body, so cancel() must land inside the try.
    await asyncio.wait_for(joiner_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    resource._pending_start_task = joiner

    waiter_task = asyncio.create_task(waiter())
    await asyncio.wait_for(joiner_cancelling.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    waiter_task.cancel()
    release_joiner.set()
    await asyncio.wait([waiter_task, joiner], timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert waiter_task.cancelled(), "the waiter's own cancellation must propagate"
    assert not reached_after.is_set()
    assert joiner.done()
