"""Integration tests for duration-hold dispatch on Bus.on_state_change / on_attribute_change.

Each test builds a fresh harness with bus + state_proxy.  State is seeded into StateProxy
with the local ``seed()`` helper before listeners are registered; after that, dispatch writes
each event's state to StateProxy before the duration timer's re-check reads it.

Holds run on the harness's frozen clock: a hold ends only when a test calls ``harness.advance_time()``,
which returns once the handlers it fired have finished. So an event-loop stall can't end a hold early,
no test waits in real time, and "must not fire" tests advance past the hold before asserting.
"""

import asyncio
from typing import TYPE_CHECKING

from hassette.events import RawStateChangeEvent
from hassette.testing import HassetteHarness, create_state_change_event, wait_for
from tests.support.helpers import entity_topic

from .conftest import (
    CANCEL_SETTLE_DELAY,
    DURATION,
    NEAR_HALF_HOLD,
    PARTIAL_HOLD,
    REGISTRATION_SETTLE_DELAY,
)
from .helpers import make_collector, seed, send_state_change

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus


async def test_duration_fires_after_held(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """State held for duration → handler fires with the original triggering event."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_fires_after_held"
    )

    await send_state_change(harness, "light.kitchen", "off", "on")
    await harness.advance_time(seconds=DURATION)

    assert len(received) == 1
    assert received[0].payload.data.new_state is not None
    assert received[0].payload.data.new_state["state"] == "on"


async def test_duration_cancelled_on_state_exit(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """State changes away before duration elapses → no fire."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_cancelled_on_exit"
    )

    # State enters "on" — timer starts
    await send_state_change(harness, "light.kitchen", "off", "on")

    # State leaves "on" before duration elapses
    await send_state_change(harness, "light.kitchen", "on", "off")

    assert not harness.bus_service.waiting_timers(bus)
    await harness.advance_time(seconds=DURATION)

    assert received == []


async def test_duration_resets_on_re_entry(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """State leaves and returns → timer restarts from zero, fires after second hold."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_resets_on_reentry"
    )

    # First entry — timer starts
    await send_state_change(harness, "light.kitchen", "off", "on")

    # Hold half the duration
    await harness.advance_time(seconds=NEAR_HALF_HOLD)

    # Exit — timer cancelled
    await send_state_change(harness, "light.kitchen", "on", "off")

    # Re-enter — timer restarts from zero
    await send_state_change(harness, "light.kitchen", "off", "on")

    # The restarted hold runs a full duration from re-entry, not the first hold's remainder
    [timer] = harness.bus_service.waiting_timers(bus)
    assert timer.due == harness.clock.now().add(seconds=DURATION)
    await harness.advance_time(seconds=DURATION)

    assert len(received) == 1


async def test_duration_double_check_before_fire(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """State reverts between timer start and fire → no fire (state re-verification)."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_double_check"
    )

    # Trigger timer start
    await send_state_change(harness, "light.kitchen", "off", "on")

    # Revert the state in StateProxy directly (bypassing the event system) WITHOUT sending a
    # cancel event — simulates the state changing back without the cancellation subscription
    # firing. The timer always sleeps the full duration before re-checking state, so it makes
    # no difference to the outcome whether the revert happens immediately after arming or
    # partway through — as long as it happens before the full-duration re-check.
    await seed(harness, "light.kitchen", "off")
    await harness.advance_time(seconds=DURATION)

    # Handler should NOT have fired because re-check fails
    assert received == []


async def test_duration_with_once_fires_exactly_once(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """once=True + duration: fires once; subsequent trigger does not fire."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, once=True, name="duration_once_fires_once"
    )

    # First trigger
    await send_state_change(harness, "light.kitchen", "off", "on")
    await harness.advance_time(seconds=DURATION)

    assert len(received) == 1

    # Reset
    await send_state_change(harness, "light.kitchen", "on", "off")

    # Second trigger — the once-listener was already removed, so no new timer is
    # armed and the handler cannot fire again.
    await send_state_change(harness, "light.kitchen", "off", "on")

    assert not harness.bus_service.waiting_timers()
    assert len(received) == 1, f"once=True handler fired {len(received)} times"


async def test_duration_once_removal_on_exception(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Handler raises → listener still removed (once contract upheld even on exception)."""
    harness, _hassette, bus = bus_harness

    call_count = 0

    async def handler(_event: RawStateChangeEvent) -> None:
        nonlocal call_count
        call_count += 1
        raise RuntimeError("intentional error in handler")

    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=handler,
        duration=DURATION,
        once=True,
        name="duration_once_removal_on_exception",
    )

    await send_state_change(harness, "light.kitchen", "off", "on")
    await harness.advance_time(seconds=DURATION)

    assert call_count == 1
    assert not harness.bus_service.waiting_timers()

    # Fire again — the once-listener was already removed, so no new timer is
    # armed and the handler cannot fire again.
    await send_state_change(harness, "light.kitchen", "on", "off")
    await send_state_change(harness, "light.kitchen", "off", "on")

    assert not harness.bus_service.waiting_timers()
    assert call_count == 1


async def test_duration_subscription_cancel_stops_timer(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Cancel subscription while timer pending → no fire, no leak."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    sub = bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_cancel_stops_timer"
    )

    await send_state_change(harness, "light.kitchen", "off", "on")

    # Cancel before duration elapses
    await harness.advance_time(seconds=PARTIAL_HOLD)
    sub.cancel()
    assert not harness.bus_service.waiting_timers()

    await harness.advance_time(seconds=DURATION)

    assert received == []


async def test_duration_not_cancelled_by_attribute_refresh(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Attribute-only state_changed (same state value) does NOT cancel timer for on_state_change."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=handler,
        duration=DURATION,
        name="duration_not_cancelled_by_attr_refresh",
    )

    # Enter target state
    await send_state_change(harness, "light.kitchen", "off", "on")

    await harness.advance_time(seconds=PARTIAL_HOLD)

    # Send attribute-only refresh: state remains "on", only attributes change
    event = create_state_change_event(
        entity_id="light.kitchen",
        old_value="on",
        new_value="on",
        new_attrs={"brightness": 200},
    )
    await hassette.send_event(event)
    await harness.bus_service.await_dispatch_idle()

    # Fires at the original deadline: the refresh neither cancelled nor restarted the hold
    await harness.advance_time(seconds=DURATION - PARTIAL_HOLD)
    assert len(received) == 1


async def test_duration_multiple_listeners_independent(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Two listeners with different durations on same entity maintain independent timers."""
    harness, hassette, bus = bus_harness

    short = DURATION
    long_duration = DURATION * 3

    handler_short, received_short, _short_fired = make_collector(hassette)
    handler_long, received_long, _long_fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler_short, duration=short, name="duration_multiple_short"
    )
    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler_long, duration=long_duration, name="duration_multiple_long"
    )

    await send_state_change(harness, "light.kitchen", "off", "on")

    # Short fires first
    await harness.advance_time(seconds=short)
    assert len(received_short) == 1
    assert len(received_long) == 0

    # Long fires after
    await harness.advance_time(seconds=long_duration - short)
    assert len(received_long) == 1


async def test_duration_cancel_listener_uses_framework_tier(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Cancellation listener registered with source_tier='framework'."""
    harness, _hassette, bus = bus_harness

    async def handler(event: RawStateChangeEvent) -> None:
        pass

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_framework_tier"
    )

    # Give time for listener to be registered
    await asyncio.sleep(REGISTRATION_SETTLE_DELAY)
    await wait_for(lambda: len(bus.task_bucket) == 0, desc="registration tasks drain")

    # Collect all registered listeners for the entity topic

    topic = entity_topic("light.kitchen")
    listeners = harness.bus_service.router.get_topic_listeners(topic)

    # There should be at least one framework-tier listener (cancellation)
    # The main listener fires only after an event, so the cancel listener is the framework one
    framework_listeners = [lis for lis in listeners if lis.identity.source_tier == "framework"]
    assert len(framework_listeners) >= 1, f"No framework-tier listeners found: {listeners}"


async def test_duration_cancel_listener_same_owner_id(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Cancellation listener uses same owner_id as main listener — cleaned up by remove_listeners_by_owner."""
    harness, _hassette, bus = bus_harness

    async def handler(event: RawStateChangeEvent) -> None:
        pass

    sub = bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_cancel_same_owner_id"
    )
    main_listener = sub.listener

    # Wait for timer to start (need a triggering event first)
    await send_state_change(harness, "light.kitchen", "off", "on")
    await asyncio.sleep(CANCEL_SETTLE_DELAY)

    # Check that cancellation listener has same owner_id

    topic = entity_topic("light.kitchen")
    listeners = harness.bus_service.router.get_topic_listeners(topic)
    framework_listeners = [lis for lis in listeners if lis.identity.source_tier == "framework"]

    if framework_listeners:
        assert all(lis.identity.owner_id == main_listener.identity.owner_id for lis in framework_listeners)

    # Cancel subscription — cancellation listener should also be removed
    sub.cancel()
    await asyncio.sleep(CANCEL_SETTLE_DELAY)

    listeners_after = harness.bus_service.router.get_topic_listeners(topic)
    framework_after = [lis for lis in listeners_after if lis.identity.source_tier == "framework"]
    assert len(framework_after) == 0, f"Framework listener not cleaned up: {framework_after}"


async def test_duration_attribute_change_cancel_only_on_predicate_fail(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """For on_attribute_change, unrelated attribute changes do not cancel the timer."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    # Monitor brightness specifically: timer starts when brightness changes
    bus.on_attribute_change(
        "light.kitchen",
        "brightness",
        changed_to=200,
        handler=handler,
        duration=DURATION,
        name="duration_attr_cancel_predicate_fail",
    )

    # Trigger: brightness changes to 200
    event = create_state_change_event(
        entity_id="light.kitchen",
        old_value="on",
        new_value="on",
        old_attrs={"brightness": 100},
        new_attrs={"brightness": 200},
    )
    await hassette.send_event(event)
    await harness.bus_service.await_dispatch_idle()
    await seed(harness, "light.kitchen", "on")

    # Unrelated attribute change (color_temp only) — should NOT cancel timer
    await harness.advance_time(seconds=PARTIAL_HOLD)
    unrelated = create_state_change_event(
        entity_id="light.kitchen",
        old_value="on",
        new_value="on",
        old_attrs={"brightness": 200, "color_temp": 300},
        new_attrs={"brightness": 200, "color_temp": 400},
    )
    await hassette.send_event(unrelated)
    await harness.bus_service.await_dispatch_idle()

    # Timer should still fire, at the original deadline
    await harness.advance_time(seconds=DURATION - PARTIAL_HOLD)
    assert len(received) == 1


async def test_duration_handler_receives_original_triggering_event(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Handler receives the original triggering event, not a synthetic recheck event."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", changed_to="on", handler=handler, duration=DURATION, name="duration_original_triggering_event"
    )

    await send_state_change(harness, "light.kitchen", "off", "on")
    await harness.advance_time(seconds=DURATION)

    assert len(received) == 1
    ev = received[0]
    assert ev.payload.data.old_state is not None, "handler should receive original event with old_state"
    assert ev.payload.data.old_state["state"] == "off"
    assert ev.payload.data.new_state is not None
    assert ev.payload.data.new_state["state"] == "on"


async def test_changed_from_with_duration_fires(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """changed_from + duration: timer fires when entity holds target state (hold-predicate split)."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "door.front",
        changed_from="closed",
        changed_to="open",
        handler=handler,
        duration=DURATION,
        name="changed_from_duration_fires",
    )

    await send_state_change(harness, "door.front", "closed", "open")
    await harness.advance_time(seconds=DURATION)
    assert len(received) == 1


async def test_changed_from_with_duration_cancels_on_revert(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """changed_from + duration: timer cancelled when entity reverts before duration elapses."""
    harness, hassette, bus = bus_harness

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "door.front",
        changed_from="closed",
        changed_to="open",
        handler=handler,
        duration=DURATION,
        name="changed_from_duration_cancels_on_revert",
    )

    await send_state_change(harness, "door.front", "closed", "open")

    # Revert before duration elapses
    await send_state_change(harness, "door.front", "open", "closed")

    assert not harness.bus_service.waiting_timers(bus)
    await harness.advance_time(seconds=DURATION)
    assert len(received) == 0
