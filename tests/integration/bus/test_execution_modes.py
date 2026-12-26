"""Integration tests for per-listener execution overlap modes (design 073).

Each mode is exercised through a real ``self.bus.on_state_change(...)`` registration against the
``bus_harness`` fixture (real bus, scheduler, state proxy). Handlers block on an ``asyncio.Event``
gate so re-fires arrive while a prior invocation is still running — the startup-race pattern from
.claude/rules/regression-test-patterns.md. Suppressed/dropped drops are asserted via the live guard
counters (per the testing rules: assert the counter increment, not log capture).

Guard-internals coverage (live-execution-count snapshots, persisted backpressure policy, the stall
watchdog, and queued pending_done draining) lives in ``test_execution_modes_guards.py`` — this file
is scoped to the public overlap-mode dispatch behavior.
"""

import asyncio
import typing

import pytest

from hassette.events import RawStateChangeEvent
from hassette.execution_mode import DEFAULT_QUEUE_DEPTH
from hassette.testing import ManualClock, wait_for
from tests.support.factories import make_mock_parent
from tests.support.helpers import advance_clock

from .conftest import DURATION
from .helpers import (
    ENTITY,
    GatedHandlerRecord,
    fire,
    make_gated_concurrency_handler,
    make_gated_handler,
    pump_event_loop,
    seed,
    start_blocked_queued_run,
)

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus
    from hassette.bus.listeners import Subscription
    from hassette.testing import HassetteHarness


async def start_gated_run(
    harness: "HassetteHarness", bus: "Bus", *, name: str, mode: str, once: bool = False
) -> "tuple[Subscription, GatedHandlerRecord]":
    """Register a gated handler on ENTITY, send ``0`` -> ``1`` and return once that run has started.

    The run blocks until the test sets ``record.gate``.
    """
    await seed(harness, ENTITY, "0")
    handler, record = make_gated_handler()
    sub = bus.on_state_change(ENTITY, handler=handler, name=name, mode=mode, once=once)
    await fire(harness, "0", "1")
    await wait_for(lambda: record.started == 1, desc=f"{name} handler started")
    return sub, record


async def test_single_runs_once_and_suppresses_refire(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Single yields exactly one execution on a double-fire; the second is suppressed."""
    harness, _hassette, bus = bus_harness
    sub, record = await start_gated_run(harness, bus, name="single_mode", mode="single")

    await fire(harness, "1", "2")  # re-fire while #1 is running -> suppressed
    await wait_for(lambda: sub.listener.invoker.guard.suppressed == 1)

    assert record.started == 1
    assert sub.listener.invoker.guard.suppressed == 1

    record.gate.set()
    await harness.bus_service.await_dispatch_idle()
    assert record.started == 1  # the suppressed re-fire never started a second invocation


async def test_restart_cancels_first_and_runs_second(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Restart cancels the running invocation and runs the new one; the bucket does not error."""
    harness, _hassette, bus = bus_harness
    _sub, record = await start_gated_run(harness, bus, name="restart_mode", mode="restart")

    await fire(harness, "1", "2")  # cancels #1, starts #2
    await wait_for(lambda: record.started == 2 and record.cancelled == 1)

    assert record.started == 2
    assert record.cancelled == 1  # the first invocation observed CancelledError

    record.gate.set()
    await harness.bus_service.await_dispatch_idle()
    assert record.completed == 1  # only the second invocation completed


async def test_queued_runs_all_in_order(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Queued executes N triggers in arrival order after the first completes."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "v0")

    order: list[str] = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def handler(event: RawStateChangeEvent) -> None:
        value = event.payload.data.new_state_value
        assert isinstance(value, str)
        if not first_started.is_set():
            first_started.set()
            order.append(value)
            await release_first.wait()  # hold the first invocation so the rest queue behind it
            return
        order.append(value)

    sub = bus.on_state_change(ENTITY, handler=handler, name="queued_mode", mode="queued")

    await fire(harness, "v0", "a")  # starts and blocks
    await first_started.wait()
    await fire(harness, "a", "b")  # queued
    await fire(harness, "b", "c")  # queued

    release_first.set()
    # await_dispatch_idle() must not return until every queued handler has actually run — the outer
    # dispatch task stays counted across the whole queue wait (no spin-loop needed).
    await harness.bus_service.await_dispatch_idle()

    assert order == ["a", "b", "c"]
    assert len(sub.listener.invoker.pending_done) == 0  # no completion futures left dangling


async def test_await_dispatch_idle_blocks_until_queued_handlers_run(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """await_dispatch_idle() must stay blocked while a queued handler is still pending (FIX 1).

    Regression for the dispatch pending-count undercount: a QUEUED_ACCEPTED trigger spawns its child only
    at drain time, so the outer dispatch task must remain counted across the queue wait. If it
    decrements early, await_dispatch_idle() returns while the second handler has not yet run.
    """
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "v0")

    release_second = asyncio.Event()
    # The queued (second) invocation is held open on release_second.
    _sub, record = await start_blocked_queued_run(harness, bus, "queued_idle_gate", later_gate=release_second)
    await fire(harness, "a", "b")  # queued behind the first

    idle_task = asyncio.create_task(harness.bus_service.await_dispatch_idle())

    # Let the first invocation finish and the queued one start, but keep the queued one blocked.
    record.release_first.set()
    await wait_for(lambda: record.completed == ["a"])
    await pump_event_loop()
    assert not idle_task.done()  # still pending: the queued handler has not completed

    # Releasing the queued handler lets it finish — only now may await_dispatch_idle() return.
    release_second.set()
    await idle_task
    assert record.completed == ["a", "b"]


async def test_queued_cap_drops_newest(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Queued at cap drops the newest trigger, runs the rest, and counts the drop."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "v0")

    sub, record = await start_blocked_queued_run(harness, bus, "queued_cap_mode")

    # Fill the queue to its cap, then one more that must be dropped (newest-dropped).
    previous = "a"
    for i in range(DEFAULT_QUEUE_DEPTH):
        next_val = f"q{i}"
        await fire(harness, previous, next_val)
        previous = next_val
    await fire(harness, previous, "overflow")  # at cap -> dropped

    assert sub.listener.invoker.guard.dropped == 1

    record.release_first.set()
    # await_dispatch_idle() waits for the first invocation and every drained queued one.
    await harness.bus_service.await_dispatch_idle()

    assert "overflow" not in record.completed
    # First invocation + DEFAULT_QUEUE_DEPTH queued ones all ran.
    assert len(record.completed) == DEFAULT_QUEUE_DEPTH + 1
    assert len(sub.listener.invoker.pending_done) == 0


async def test_parallel_runs_concurrently(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Parallel runs M triggers concurrently with no overlap guard."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "0")

    handler, record = make_gated_concurrency_handler()

    bus.on_state_change(ENTITY, handler=handler, name="parallel_mode", mode="parallel")

    await fire(harness, "0", "1")
    await fire(harness, "1", "2")
    await fire(harness, "2", "3")
    await wait_for(lambda: record.peak == 3)

    assert record.peak == 3  # all three ran concurrently — no overlap guard

    record.gate.set()
    await harness.bus_service.await_dispatch_idle()


async def test_invalid_mode_raises_at_registration(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """An invalid mode string is rejected at registration time."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "0")

    async def handler(_event: RawStateChangeEvent) -> None:
        pass

    with pytest.raises(ValueError, match="Invalid execution mode"):
        bus.on_state_change(ENTITY, handler=handler, name="bad_mode", mode="nonsense")


async def test_cancelling_queued_listener_releases_pending(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Cancelling a queued listener releases the in-flight task and drops queued factories."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "v0")

    sub, record = await start_blocked_queued_run(harness, bus, "queued_release")
    await fire(harness, "a", "b")  # queued
    await fire(harness, "b", "c")  # queued

    guard = sub.listener.invoker.guard
    await wait_for(lambda: len(guard.pending) == 2)
    assert len(guard.pending) == 2

    # Cancelling the listener releases the guard: queue cleared, in-flight task cancelled.
    sub.cancel()
    await wait_for(lambda: len(guard.pending) == 0 and guard.current_task is None)

    assert len(guard.pending) == 0
    assert guard.current_task is None

    # Unblocking the (now cancelled) first invocation must not start the dropped queued factories.
    # The release must resolve the parked completion futures for the dropped queued triggers, so
    # await_dispatch_idle() returns instead of hanging on outer dispatch tasks that never run.
    record.release_first.set()
    await harness.bus_service.await_dispatch_idle()
    assert len(sub.listener.invoker.pending_done) == 0  # released triggers leave no dangling futures


async def test_debounce_with_single_composes(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """Debounce + mode='single' compose: debounce governs starts, single governs overlap of starts."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "0")

    handler, record = make_gated_handler()

    bus.on_state_change(ENTITY, handler=handler, name="debounce_single", mode="single", debounce=DURATION)

    # Three rapid fires collapse to one debounced start. The single guard then governs overlap of
    # whatever started — here exactly one invocation begins after the quiet window.
    await fire(harness, "0", "1")
    await fire(harness, "1", "2")
    await fire(harness, "2", "3")
    # Not awaited yet: the advance waits for the handler, which waits on the gate.
    advance = asyncio.create_task(harness.advance_time(seconds=DURATION))
    await wait_for(lambda: record.started == 1)

    record.gate.set()
    await advance
    assert record.started == 1


async def test_once_with_non_single_mode_fires_at_most_once(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """A once=True handler fires at most once regardless of mode."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "0")

    started = 0

    async def handler(_event: RawStateChangeEvent) -> None:
        nonlocal started
        started += 1

    bus.on_state_change(ENTITY, handler=handler, name="once_parallel", mode="parallel", once=True)

    await fire(harness, "0", "1")
    await harness.bus_service.await_dispatch_idle()
    await fire(harness, "1", "2")
    await pump_event_loop()

    assert started == 1  # the once-guard runs before the mode guard


async def test_duration_hold_with_single_guards_at_expiry(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """A duration-hold handler with mode='single' applies the overlap guard at hold-expiry dispatch."""
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "off")

    handler, record = make_gated_handler()

    bus.on_state_change(
        ENTITY,
        handler=handler,
        name="duration_single",
        mode="single",
        changed_to="on",
        duration=DURATION,
    )

    # The handler does NOT start at trigger arrival — it starts only after the hold elapses.
    await fire(harness, "off", "on")
    await harness.bus_service.await_dispatch_idle()  # the hold is armed; nothing runs until it elapses
    assert record.started == 0  # guard is not applied at trigger arrival
    # Not awaited yet: the advance waits for the handler, which waits on the gate.
    advance = asyncio.create_task(harness.advance_time(seconds=DURATION))
    await wait_for(lambda: record.started == 1)

    assert record.started == 1  # the single guard applies at the delayed hold-expiry dispatch

    record.gate.set()
    await advance


async def test_framework_tier_listener_processes_concurrent_events(
    bus_harness: "tuple[HassetteHarness, Hassette, Bus]",
) -> None:
    """A framework-tier listener registered without ``mode`` defaults to parallel and runs concurrently.

    Guards the critical finding that the tier default must not constrain framework listeners — the
    supervisor must restart a second failed service while a first restart sleeps in backoff. Here a
    framework-tier subscription is exercised directly via the bus dispatch path (the system-level
    supervisor assertion requires Docker, unavailable in this suite — see task note).
    """
    harness, _hassette, bus = bus_harness
    await seed(harness, ENTITY, "0")

    # Substitute a mock parent reporting framework tier instead of mutating the live parent, so the
    # registration resolves to the framework default (mirrors test_source_tier_propagation.py).
    original_parent = bus.parent
    bus.parent = make_mock_parent(source_tier="framework")

    handler, record = make_gated_concurrency_handler()

    try:
        sub = bus.on_state_change(ENTITY, handler=handler, name="framework_concurrent")
        # No explicit mode → framework tier resolves to parallel.
        assert sub.listener.options.mode.value == "parallel"

        await fire(harness, "0", "1")
        await fire(harness, "1", "2")
        await wait_for(lambda: record.peak == 2)

        assert record.peak == 2  # framework listeners are NOT serialized by the tier default

        record.gate.set()
        await harness.bus_service.await_dispatch_idle()
    finally:
        bus.parent = original_parent


@pytest.mark.parametrize("mode", ["single", "restart", "queued", "parallel"])
async def test_once_run_survives_a_refire(bus_harness: "tuple[HassetteHarness, Hassette, Bus]", mode: str) -> None:
    """A second event during a once handler's run is dropped without cancelling the run (#2302)."""
    harness, _hassette, bus = bus_harness
    _sub, record = await start_gated_run(harness, bus, name="once_refire", mode=mode, once=True)

    await fire(harness, "1", "2")
    await pump_event_loop()

    record.gate.set()
    await wait_for(lambda: not harness.bus_service.get_listeners_by_owner(bus.owner_id), desc="once listener removed")
    assert (record.started, record.completed, record.cancelled) == (1, 1, 0)


async def test_once_run_survives_a_second_hold(bus_harness: "tuple[HassetteHarness, Hassette, Bus]") -> None:
    """A second hold that elapses during a once handler's run is dropped without cancelling the run (#2302)."""
    harness, _hassette, bus = bus_harness
    assert isinstance(harness.clock, ManualClock)
    await seed(harness, ENTITY, "off")
    handler, record = make_gated_handler()
    bus.on_state_change(
        ENTITY, handler=handler, name="once_second_hold", mode="single", changed_to="on", duration=DURATION, once=True
    )

    await fire(harness, "off", "on")
    await wait_for(lambda: len(harness.bus_service.waiting_timers(bus)) == 1, desc="first hold armed")
    # Not harness.advance_time: it waits for the gated handler before moving the clock, so the second hold
    # could never elapse during the run.
    advance_clock(harness.clock, DURATION)
    await wait_for(lambda: record.started == 1, desc="once handler started")

    await fire(harness, "on", "off")
    await fire(harness, "off", "on")
    await wait_for(lambda: len(harness.bus_service.waiting_timers(bus)) == 1, desc="second hold armed")
    advance_clock(harness.clock, DURATION)
    await wait_for(lambda: not harness.bus_service.waiting_timers(bus), desc="second hold fired")
    await pump_event_loop()

    record.gate.set()
    await wait_for(lambda: not harness.bus_service.get_listeners_by_owner(bus.owner_id), desc="once listener removed")
    assert (record.started, record.completed, record.cancelled) == (1, 1, 0)
