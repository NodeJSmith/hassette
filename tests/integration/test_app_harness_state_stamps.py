"""AppTestHarness state stamping: simulated changes carry a newer ``last_updated`` in Home Assistant's UTC format.

``StateProxy`` treats ``last_updated`` as the identity of a state's content and compares the stamps as strings, so
each simulated change needs a newer stamp, and every stamp must share HA's UTC offset to sort correctly.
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
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="sensor_change")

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


async def test_simulated_changes_across_a_backward_dst_change_still_apply():
    """Stamps are UTC, as Home Assistant sends them, so string order matches time order across a fall-back.

    ``StateProxy`` compares ``last_updated`` as strings. In America/New_York the clocks go back at 06:00 UTC on
    2026-11-01, so a local-offset stamp of ``01:00:01-05:00`` would sort before the earlier ``01:59:59-04:00``.
    """
    before_fall_back = Instant.from_utc(2026, 11, 1, 5, 59, 59)
    async with AppTestHarness(
        StampApp, config={"instance_name": "sensor_app"}, start=before_fall_back, timezone="America/New_York"
    ) as harness:
        await harness.simulate_state_change("sensor.test", old_value="1", new_value="2")
        await harness.set_time(Instant.from_utc(2026, 11, 1, 6, 0, 2).to_tz("America/New_York"))
        await harness.simulate_state_change("sensor.test", old_value="2", new_value="3")

        stored = harness.require_harness().state_proxy.states["sensor.test"]
        assert stored["state"] == "3"
        last_updated = stored.get("last_updated")
        assert last_updated is not None
        assert last_updated.endswith("+00:00")


async def test_simulate_event_sends_hand_built_events_unchanged_so_equal_stamps_collide():
    """simulate_event doesn't restamp events: a second same-stamp event for one entity is dropped as already seen.

    Pins the documented limitation (time-control.md, "Simulated state changes") until state identity stops
    keying on ``last_updated``.
    """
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
        assert state.value == "2"
