"""Integration tests for immediate-fire (immediate=True) on Bus.on_state_change / on_attribute_change.

Each test builds a fresh harness with bus + state_proxy to avoid cross-test pollution.
State is seeded into the StateProxy via harness.seed_state() before the listener is registered.
"""

import asyncio
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ExecutionStatus
from whenever import ZonedDateTime

from hassette.core.execution_record import SYNTHETIC_ORIGIN, ExecutionRecord
from hassette.core.execution_record_builder import build_execution_record
from hassette.events import RawStateChangeEvent
from hassette.testing import HassetteHarness, make_state_dict, wait_for
from hassette.types.enums import Topic
from hassette.utils.execution import ExecutionResult
from tests.support.helpers import settle

from .conftest import (
    ASYNC_SAFETY_TIMEOUT,
    ELAPSED_BOUNDARY_DURATION,
    ELAPSED_EXCEEDS_OFFSET_SECONDS,
    ELAPSED_REMAINING_HOLD_SECONDS,
    ELAPSED_REMAINING_OFFSET_SECONDS,
)
from .helpers import make_collector, mock_bus_executor, seed, send_live_event_and_wait_drain

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus


async def test_immediate_fires_when_state_matches(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Entity in target state at registration time → handler fires with synthetic event."""
    harness, hassette, bus = bus_harness

    await seed(harness, "light.kitchen", "on")

    handler, received, fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", handler=handler, changed=False, immediate=True, name="immediate_fires_when_state_matches"
    )

    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)

    assert len(received) == 1


async def test_immediate_no_fire_when_state_does_not_match(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Entity in non-target state → no fire (changed_to predicate rejects it)."""
    harness, hassette, bus = bus_harness

    await seed(harness, "light.kitchen", "off")

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "light.kitchen", handler=handler, changed_to="on", immediate=True, name="immediate_no_fire_state_mismatch"
    )

    await wait_for(lambda: len(bus.task_bucket) == 0, desc="tasks drain")

    assert received == []


async def test_immediate_no_fire_entity_not_found(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Entity not in StateProxy → no fire, no error raised."""
    _harness, hassette, bus = bus_harness

    # Do NOT seed state — entity does not exist

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "sensor.nonexistent", handler=handler, changed=False, immediate=True, name="immediate_no_fire_entity_not_found"
    )

    await wait_for(lambda: len(bus.task_bucket) == 0, desc="tasks drain")

    assert received == []


async def test_immediate_synthetic_event_structure(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """An immediate fire's synthetic event, and the execution record built from it, describe the cached state.

    The event has old_state=None, new_state=current, a ZonedDateTime time_fired, the base state_changed
    topic, and the cached state's real context; the record is labelled HASSETTE_SYNTHETIC.
    """
    harness, hassette, bus = bus_harness

    await seed(harness, "sensor.temp", "25.5")
    cached = hassette.state_proxy.get_state("sensor.temp")
    assert cached is not None

    handler, received, fired = make_collector(hassette)

    bus.on_state_change(
        "sensor.temp", handler=handler, changed=False, immediate=True, name="immediate_synthetic_event_structure"
    )

    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)

    assert len(received) == 1
    event = received[0]
    data = event.payload.data

    assert data.old_state is None
    assert data.new_state is not None
    assert data.new_state["state"] == "25.5"
    assert isinstance(event.payload.time_fired, ZonedDateTime)
    assert event.topic == Topic.HASS_EVENT_STATE_CHANGED
    assert event.payload.context.id == cached["context"]["id"]
    assert event.payload.context.parent_id == cached["context"]["parent_id"]

    cmd = next(c.args[0] for c in mock_bus_executor(harness).execute.call_args_list if c.args[0].event is event)
    result = ExecutionResult()
    result.status = ExecutionStatus.SUCCESS
    record = build_execution_record(cmd, result, 0.0, "exec-immediate", session_id=None)
    assert record.trigger_context_id == cached["context"]["id"]
    assert record.trigger_old_value is None
    assert record.trigger_new_value == "25.5"
    assert record.trigger_topic == str(Topic.HASS_EVENT_STATE_CHANGED)
    assert record.trigger_origin == SYNTHETIC_ORIGIN


async def test_immediate_raising_where_records_synthetic_error_row(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """A ``where=`` raising on an immediate fire enqueues an error row labelled HASSETTE_SYNTHETIC.

    Goes through the real ``BusService`` wiring of the duration-hold manager's failure callback.
    """
    harness, hassette, bus = bus_harness
    executor = mock_bus_executor(harness)

    await seed(harness, "sensor.raising_where", "7")

    def raising_where(_event: object) -> bool:
        raise ValueError("where boom")

    handler, received, _fired = make_collector(hassette)
    bus.on_state_change(
        "sensor.raising_where",
        handler=handler,
        changed=False,
        immediate=True,
        where=raising_where,
        name="immediate_raising_where",
    )

    # The harness's own listeners also record their runs, so pick out the failure rather than the latest record.
    def error_records() -> list[ExecutionRecord]:
        records = [call.args[0] for call in executor.enqueue_record.call_args_list]
        return [record for record in records if record.status is ExecutionStatus.ERROR]

    await wait_for(lambda: bool(error_records()), desc="predicate-failure record enqueued")

    [record] = error_records()
    assert record.error_type == "ValueError"
    assert record.trigger_origin == SYNTHETIC_ORIGIN
    assert record.trigger_old_value is None
    assert record.trigger_new_value == "7"
    assert received == []


async def test_immediate_with_once_consumes_invocation(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Immediate fires, subsequent live event does NOT fire (once=True consumed by immediate)."""
    harness, hassette, bus = bus_harness

    await seed(harness, "switch.outlet", "on")

    handler, received, fired = make_collector(hassette)

    bus.on_state_change(
        "switch.outlet",
        handler=handler,
        changed=False,
        immediate=True,
        once=True,
        name="immediate_once_consumes_invocation",
    )

    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)
    assert len(received) == 1

    # Send a live state change event for the same entity
    await send_live_event_and_wait_drain(hassette, bus, "switch.outlet", "on", "off")

    assert len(received) == 1, f"once=True handler should fire exactly once, fired {len(received)} times"


async def test_immediate_with_debounce(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Immediate fire passes through the debounce guard (fires after debounce period)."""
    harness, hassette, bus = bus_harness

    await seed(harness, "sensor.motion", "on")

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "sensor.motion", handler=handler, changed=False, immediate=True, debounce=0.05, name="immediate_with_debounce"
    )

    await harness.bus_service.await_dispatch_idle()
    assert received == []
    await harness.advance_time(seconds=0.05)

    assert len(received) == 1


async def test_immediate_glob_entity_rejected(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """immediate=True with a glob entity_id raises ValueError at registration time."""
    _harness, _hassette, bus = bus_harness

    async def handler(event: RawStateChangeEvent) -> None:
        pass

    with pytest.raises(ValueError, match=r"immediate=True.*glob"):
        bus.on_state_change("light.*", handler=handler, immediate=True, name="immediate_glob_rejected")


async def test_immediate_attribute_change_with_attr_did_change(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """on_attribute_change + immediate=True fires when entity present; AttrDidChange returns True for old_state=None."""
    harness, hassette, bus = bus_harness

    await seed(harness, "light.office", "on", attributes={"brightness": 200})

    handler, received, fired = make_collector(hassette)

    bus.on_attribute_change(
        "light.office", "brightness", handler=handler, immediate=True, name="immediate_attr_change_did_change"
    )

    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)

    assert len(received) == 1
    # Verify old_state is None (synthetic event structure)
    assert received[0].payload.data.old_state is None


async def test_immediate_changed_false_fires_for_any_existing_entity(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """changed=False + immediate=True fires for any entity that exists, regardless of state value."""
    harness, hassette, bus = bus_harness

    # Seed entity with arbitrary state
    await seed(harness, "binary_sensor.door", "unavailable")

    handler, received, fired = make_collector(hassette)

    # changed=False means no StateDidChange predicate — any state triggers dispatch
    bus.on_state_change(
        "binary_sensor.door", handler=handler, changed=False, immediate=True, name="immediate_changed_false_any_entity"
    )

    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)

    assert len(received) == 1
    # Handler fired with state="unavailable" — no state restriction
    assert received[0].payload.data.new_state is not None
    assert received[0].payload.data.new_state["state"] == "unavailable"


async def test_immediate_duration_fires_when_elapsed_exceeds(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Entity held for 10s, duration=5 → fires immediately (elapsed >= duration)."""
    harness, hassette, bus = bus_harness

    # Seed state with last_changed 10 seconds ago
    past = hassette.clock.now().subtract(seconds=ELAPSED_EXCEEDS_OFFSET_SECONDS)
    await seed(harness, "switch.boiler", "on", last_changed=past.format_iso())

    handler, received, fired = make_collector(hassette)

    bus.on_state_change(
        "switch.boiler",
        handler=handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        name="immediate_duration_fires_elapsed_exceeds",
    )

    # Elapsed (10s) >= duration (5s) → should fire immediately
    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)

    assert len(received) == 1


async def test_immediate_duration_starts_timer_for_remaining(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Entity held for 3s, duration=5 → timer fires after the remaining 2s."""
    harness, hassette, bus = bus_harness

    # Seed state with last_changed 3 seconds ago
    past = hassette.clock.now().subtract(seconds=ELAPSED_REMAINING_OFFSET_SECONDS)
    await seed(harness, "switch.fan", "on", last_changed=past.format_iso())

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "switch.fan",
        handler=handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        name="immediate_duration_starts_timer_remaining",
    )

    await settle()
    assert len(received) == 0, "Should not have fired immediately — only 3s elapsed of 5s"
    [timer] = harness.bus_service.waiting_timers(bus)
    assert timer.due == harness.clock.now().add(seconds=ELAPSED_REMAINING_HOLD_SECONDS)

    await harness.advance_time(seconds=ELAPSED_REMAINING_HOLD_SECONDS)
    assert len(received) == 1


async def test_immediate_duration_last_changed_none(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """last_changed missing from state dict → elapsed=0, full timer starts (does NOT fire immediately)."""
    harness, hassette, bus = bus_harness

    state = make_state_dict("switch.pump", "on")
    # Override last_changed to None to simulate missing timestamp — seed() can't express this,
    # since passing last_changed=None falls back to make_state_dict's default of "now".
    state["last_changed"] = None  # pyright: ignore[reportArgumentType]
    await harness.seed_state("switch.pump", state)

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "switch.pump",
        handler=handler,
        changed=False,
        immediate=True,
        duration=60.0,
        name="immediate_duration_last_changed_none",
    )

    # Should NOT fire immediately — full 60s timer starts
    await harness.bus_service.await_dispatch_idle()
    [timer] = harness.bus_service.waiting_timers(bus)
    assert timer.due == harness.clock.now().add(seconds=60)
    assert len(received) == 0, "Should not fire when last_changed is None (elapsed=0)"


async def test_immediate_duration_negative_elapsed_clamped(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Clock skew produces last_changed in the future → elapsed clamped to 0, full timer starts."""
    harness, hassette, bus = bus_harness

    # Seed state with last_changed 10 seconds in the FUTURE (clock skew)
    future = hassette.clock.now().add(seconds=10)
    await seed(harness, "switch.heater", "on", last_changed=future.format_iso())

    handler, received, _fired = make_collector(hassette)

    bus.on_state_change(
        "switch.heater",
        handler=handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        name="immediate_duration_negative_elapsed_clamped",
    )

    await settle()
    assert len(received) == 0, "Negative elapsed should be clamped to 0, not fire immediately"


async def test_immediate_duration_attribute_change_always_zero(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """on_attribute_change + immediate + duration always starts from zero, even if last_changed is old."""
    harness, hassette, bus = bus_harness

    # Seed state with last_changed 30 seconds ago — would normally fire immediately
    past = hassette.clock.now().subtract(seconds=30)
    await seed(harness, "light.lamp", "on", attributes={"brightness": 200}, last_changed=past.format_iso())

    handler, received, _fired = make_collector(hassette)

    bus.on_attribute_change(
        "light.lamp",
        "brightness",
        handler=handler,
        immediate=True,
        duration=10.0,  # long duration so we never wait for it
        name="immediate_duration_attr_change_always_zero",
    )

    await settle()
    assert len(received) == 0, (
        "on_attribute_change with immediate+duration should always start from zero, not fire immediately"
    )


async def test_immediate_duration_once_fires_exactly_once(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Immediate + duration + once=True: immediate fire consumes the listener; no subsequent fires."""
    harness, hassette, bus = bus_harness

    # Seed state with last_changed 10s ago (duration=5 → fires immediately)
    past = hassette.clock.now().subtract(seconds=ELAPSED_EXCEEDS_OFFSET_SECONDS)
    await seed(harness, "switch.oven", "on", last_changed=past.format_iso())

    handler, received, fired = make_collector(hassette)

    bus.on_state_change(
        "switch.oven",
        handler=handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        once=True,
        name="immediate_duration_once_fires_exactly_once",
    )

    # Should fire immediately (elapsed 10s >= duration 5s)
    await asyncio.wait_for(fired.wait(), timeout=ASYNC_SAFETY_TIMEOUT)
    assert len(received) == 1

    # Send a live state change — listener should be consumed (once=True)
    await send_live_event_and_wait_drain(hassette, bus, "switch.oven", "on", "off")

    assert len(received) == 1, f"once=True should fire exactly once, fired {len(received)} times"
