"""AppTestHarness state stamping: seeded and simulated states carry the harness clock's time in HA's UTC format.

No part of the state cache compares ``last_updated``, so repeated changes apply whatever their stamps.
"""

from typing import Any

from whenever import Instant

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness, create_state_change_event


class StampApp(App[AppConfig]):
    """Records every state change to ``sensor.test``."""

    handler_calls: list[Any]

    async def on_initialize(self) -> None:
        self.handler_calls = []
        self.bus.on_state_change("sensor.test", handler=self.on_change, name="sensor_change")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.handler_calls.append(event)


async def test_consecutive_simulated_changes_apply_without_advancing_time():
    """Each simulated change to one entity replaces the last, even though the frozen clock never moved."""
    async with AppTestHarness(StampApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_state("sensor.test", "1")

        await harness.simulate_state_change("sensor.test", old_value="1", new_value="2")
        await harness.simulate_state_change("sensor.test", old_value="2", new_value="3")
        await harness.simulate_attribute_change("sensor.test", "unit", old_value=None, new_value="W")

        state = harness.app.states.get("sensor.test")
        assert state is not None
        assert state.value == "3"
        assert harness.require_harness().state_proxy.states["sensor.test"].get("attributes") == {"unit": "W"}
        assert len(harness.app.handler_calls) == 2  # the attribute-only change doesn't match changed=True


async def test_simulated_change_stamps_stay_utc_across_a_backward_dst_change():
    """Stamps are UTC, as Home Assistant sends them, whatever the clock's zone, including across a fall-back."""
    before_fall_back = Instant.from_utc(2026, 11, 1, 5, 59, 59)
    async with AppTestHarness(
        StampApp, config={"instance_name": "sensor_app"}, start_time=before_fall_back, timezone="America/New_York"
    ) as harness:
        await harness.simulate_state_change("sensor.test", old_value="1", new_value="2")
        await harness.set_time(Instant.from_utc(2026, 11, 1, 6, 0, 2).to_tz("America/New_York"))
        await harness.simulate_state_change("sensor.test", old_value="2", new_value="3")

        stored = harness.require_harness().state_proxy.states["sensor.test"]
        assert stored["state"] == "3"
        last_updated = stored.get("last_updated")
        assert last_updated is not None
        assert last_updated.endswith("+00:00")


async def test_simulate_event_applies_hand_built_events_with_equal_stamps():
    """simulate_event doesn't restamp events, and a second same-stamp event for one entity still applies."""
    async with AppTestHarness(StampApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_state("sensor.test", "1")
        first = create_state_change_event(entity_id="sensor.test", old_value="1", new_value="2")
        second = create_state_change_event(entity_id="sensor.test", old_value="2", new_value="3")
        assert first.payload.data.new_state is not None
        assert second.payload.data.new_state is not None
        assert first.payload.data.new_state.get("last_updated") == second.payload.data.new_state.get("last_updated")

        await harness.simulate_event(first)
        await harness.simulate_event(second)

        state = harness.app.states.get("sensor.test")
        assert state is not None
        assert state.value == "3"


async def test_second_set_state_for_one_entity_reads_its_new_value():
    """Two seeds at one frozen time share a stamp; the typed read still returns the second, not a stale model (#1517).

    The second seed changes only an attribute, so a cache keyed on stamp plus state value would still read stale.
    """
    async with AppTestHarness(StampApp, config={"instance_name": "sensor_app"}) as harness:
        await harness.set_state("sensor.test", "1", unit_of_measurement="W")
        first = harness.app.states.sensor.get("sensor.test")
        assert first is not None
        assert first.attributes.unit_of_measurement == "W"

        await harness.set_state("sensor.test", "1", unit_of_measurement="kW")

        second = harness.app.states.sensor.get("sensor.test")
        assert second is not None
        assert second.attributes.unit_of_measurement == "kW"


async def test_set_state_stamps_the_harness_clock_time():
    """A seeded state looks like one Home Assistant sent at the harness clock's time, not at the epoch."""
    start = Instant.from_utc(2026, 3, 1, 12, 0, 0)
    async with AppTestHarness(StampApp, config={"instance_name": "sensor_app"}, start_time=start) as harness:
        await harness.set_state("sensor.test", "1")

        stored = harness.require_harness().state_proxy.states["sensor.test"]
        assert stored.get("last_updated") == "2026-03-01T12:00:00.000000+00:00"
        assert stored.get("last_changed") == "2026-03-01T12:00:00.000000+00:00"
