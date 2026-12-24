"""What state changes do in AppTestHarness: an app's own writes, simulated changes and seeds, on both read paths."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from whenever import Instant

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import HassStateDict, RawStateChangeEvent
from hassette.exceptions import EntityNotFoundError
from hassette.testing import AppTestHarness, FakeApi, create_state_change_event, make_state_dict, wait_for
from hassette.testing._harness_support import Timeouts
from tests.support.mock_hassette import make_mock_hassette

DOOR = "binary_sensor.door"
VISITS = "sensor.visits"
ALERT = "sensor.alert"
START = Instant.from_utc(2026, 3, 1, 12, 0, 0)
STARTED_AT = "2026-03-01T12:00:00.000000+00:00"
MINUTE_LATER = "2026-03-01T12:01:00.000000+00:00"


class VisitsApp(App[AppConfig]):
    """Publishes a sensor from one handler and reacts to that sensor in another."""

    async def on_initialize(self) -> None:
        self.events: list[RawStateChangeEvent] = []
        self.gate = asyncio.Event()
        self.waiting = False
        self.bus.on_state_change(DOOR, changed_to="on", handler=self.on_door, name="door")
        self.bus.on_state_change(VISITS, changed=False, handler=self.on_visits, name="visits")
        self.bus.on_state_change("input_boolean.wait", handler=self.on_wait, name="wait")

    async def on_door(self) -> None:
        await self.api.set_state(VISITS, 1, {"unit": "visits"})
        await self.api.set_state(VISITS, 2, {"source": "door"})

    async def on_visits(self, event: RawStateChangeEvent) -> None:
        self.events.append(event)
        if event.payload.data.new_state_value == "2":
            await self.api.set_state(ALERT, "sent")

    async def on_wait(self) -> None:
        self.waiting = True
        await self.gate.wait()

    def values(self) -> list[tuple[Any, Any]]:
        """The old and new state of each change to the visits sensor; None where there is no state."""
        changes = [event.payload.data for event in self.events]
        return [(change.old_state_value or None, change.new_state_value or None) for change in changes]


@pytest.fixture
async def harness() -> AsyncIterator[AppTestHarness[VisitsApp]]:
    async with AppTestHarness(VisitsApp, config={"instance_name": "visits"}, start_time=START) as harness:
        yield harness


async def api_and_cache(harness: AppTestHarness[VisitsApp], entity_id: str) -> tuple[Any, Any]:
    """The entity's raw state as ``self.api`` and as ``self.states`` would read it, None where it is missing."""
    known = await harness.api.get_state_raw(entity_id) if await harness.api.entity_exists(entity_id) else None
    return known, harness.require_harness().state_proxy.states.get(entity_id)


class TestAppWrites:
    async def test_a_write_reaches_both_reads_and_runs_the_handlers_for_it(
        self, harness: AppTestHarness[VisitsApp]
    ) -> None:
        await harness.set_state(DOOR, "off")

        await harness.simulate_state_change(DOOR, new_value="on")

        assert harness.app.values() == [(None, "1"), ("1", "2")]
        known, cached = await api_and_cache(harness, VISITS)
        assert known == cached
        assert known["state"] == "2"
        # Both writes have the same frozen stamp, and the second still merges into the first.
        assert known["attributes"] == {"unit": "visits", "source": "door"}
        harness.api.assert_called("set_state", entity_id=ALERT, state="sent")
        harness.api.assert_called("set_state", entity_id=VISITS, attributes={"source": "door"})

    async def test_a_write_made_by_the_test_needs_a_drain(self, harness: AppTestHarness[VisitsApp]) -> None:
        reply = await harness.app.api.set_state(VISITS, 5)
        assert (await harness.api.get_state_raw(VISITS)) == reply

        await harness.drain()

        assert harness.app.values() == [(None, "5")]
        assert (await api_and_cache(harness, VISITS)) == (reply, reply)

    async def test_an_unchanged_write_sends_nothing(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "5", unit="visits")
        before = await harness.api.get_state_raw(VISITS)
        await harness.advance_time(minutes=1)

        assert await harness.app.api.set_state(VISITS, 5) == before
        await harness.drain()

        assert harness.app.events == []
        assert len(harness.api.get_calls("set_state")) == 1

    async def test_an_attribute_only_write_keeps_last_changed(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "5")
        await harness.advance_time(minutes=1)

        reply = await harness.app.api.set_state(VISITS, "5", {"unit": "visits"})

        assert (reply["last_changed"], reply["last_updated"]) == (STARTED_AT, MINUTE_LATER)

    async def test_changing_a_reply_changes_no_state(self, harness: AppTestHarness[VisitsApp]) -> None:
        reply = await harness.app.api.set_state(VISITS, 5, {"unit": "visits"})
        reply["attributes"]["unit"] = "edited"
        await harness.drain()
        known, cached = await api_and_cache(harness, VISITS)
        assert known["attributes"] == cached["attributes"] == {"unit": "visits"}

    async def test_a_delete_removes_the_entity_and_runs_its_handlers(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "5", unit="visits")

        await harness.app.api.delete_entity(VISITS)

        assert (await api_and_cache(harness, VISITS)) == (None, None)
        await harness.drain()
        assert harness.app.values() == [("5", None)]
        with pytest.raises(EntityNotFoundError):
            await harness.app.api.delete_entity(VISITS)
        assert (await harness.app.api.set_state(VISITS, 6))["attributes"] == {}

    async def test_a_service_call_changes_no_state(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state("light.hall", "off")
        await harness.app.api.turn_on("light.hall")
        await harness.drain()
        known, cached = await api_and_cache(harness, "light.hall")
        assert known["state"] == cached["state"] == "off"


class TestSharedStates:
    """Everything that stands in for Home Assistant gives the same answer."""

    async def test_the_roots_own_api_reads_the_same_states(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "5")
        root_api = harness.require_harness().api
        seeded = await harness.api.get_state_raw(VISITS)
        assert await root_api.get_state_raw(VISITS) == seeded
        assert await root_api.get_states_raw() == [seeded]
        with pytest.raises(EntityNotFoundError):
            await root_api.get_state_raw("sensor.missing")

    async def test_a_new_state_sync_keeps_the_seeds(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "5")
        root = harness.require_harness()
        root.state_proxy.states.clear()
        await root.state_proxy.load_cache()
        assert root.state_proxy.states[VISITS]["state"] == "5"

    async def test_any_state_changed_event_is_stored(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.simulate_event(create_state_change_event(entity_id=VISITS, old_value=None, new_value="7"))
        known, cached = await api_and_cache(harness, VISITS)
        assert known["state"] == cached["state"] == "7"

    async def test_reset_forgets_every_state(self, harness: AppTestHarness[VisitsApp]) -> None:
        root = harness.require_harness()
        await root.seed_state(VISITS, make_state_dict(VISITS, "5"))
        await root.reset()
        assert root.hassette.fake_states.all() == []
        assert root.state_proxy.states == {}

    def test_fake_api_needs_a_harness_root(self) -> None:
        with pytest.raises(TypeError, match="needs the harness's root"):
            FakeApi(make_mock_hassette(sealed=False))


class TestSimulatedStateChange:
    async def test_the_old_state_is_the_one_the_entity_has(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        seeded = await harness.api.get_state_raw(VISITS)
        await harness.advance_time(minutes=1)

        first = (await harness.simulate_state_change(VISITS, new_value="3")).payload.data
        second = (await harness.simulate_state_change(VISITS, new_value="4")).payload.data

        assert first.old_state == seeded
        assert first.new_state is not None
        assert first.new_state["attributes"] == {"unit": "visits"}
        assert first.new_state.get("last_changed") == MINUTE_LATER
        assert second.old_state == first.new_state
        known, cached = await api_and_cache(harness, VISITS)
        assert known == cached == second.new_state

    async def test_new_attributes_replace_all_and_keep_last_changed(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        await harness.advance_time(minutes=1)

        event = await harness.simulate_state_change(VISITS, new_value="1", new_attrs={"source": "door"})

        new_state = event.payload.data.new_state
        assert new_state is not None
        assert new_state["attributes"] == {"source": "door"}
        assert (new_state.get("last_changed"), new_state.get("last_updated")) == (STARTED_AT, MINUTE_LATER)

    @pytest.mark.parametrize(("old_value", "old_last_changed"), [("1", STARTED_AT), ("0", MINUTE_LATER)])
    async def test_a_given_old_value_overrides_only_itself(
        self, harness: AppTestHarness[VisitsApp], old_value: str, old_last_changed: str
    ) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        await harness.advance_time(minutes=1)

        event = await harness.simulate_state_change(VISITS, old_value=old_value, new_value="2")

        old_state = event.payload.data.old_state
        assert old_state is not None
        assert (old_state["state"], old_state["attributes"]) == (old_value, {"unit": "visits"})
        assert old_state.get("last_changed") == old_last_changed

    async def test_given_old_attributes_override_only_themselves(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        event = await harness.simulate_state_change(VISITS, new_value="1", old_attrs={"unit": "people"})
        old_state, new_state = event.payload.data.old_state, event.payload.data.new_state
        assert old_state is not None
        assert new_state is not None
        assert (old_state["state"], old_state["attributes"]) == ("1", {"unit": "people"})
        assert new_state["attributes"] == {"unit": "visits"}

    async def test_editing_a_passed_dict_changes_no_state(self, harness: AppTestHarness[VisitsApp]) -> None:
        attrs = {"rooms": ["hall"]}
        await harness.simulate_state_change(VISITS, old_value=None, new_value="1", new_attrs=attrs)
        attrs["rooms"].append("attic")
        known, cached = await api_and_cache(harness, VISITS)
        assert known["attributes"] == cached["attributes"] == {"rooms": ["hall"]}

    async def test_none_creates_and_removes_the_entity(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.simulate_state_change(VISITS, old_value=None, new_value="1")
        await harness.simulate_state_change(VISITS, new_value=None)
        assert harness.app.values() == [(None, "1"), ("1", None)]
        assert (await api_and_cache(harness, VISITS)) == (None, None)

    async def test_an_unknown_old_state_raises_and_names_both_fixes(self, harness: AppTestHarness[VisitsApp]) -> None:
        with pytest.raises(ValueError, match=r"'sensor\.visits' doesn't exist.*set_state.*old_value=None"):
            await harness.simulate_state_change(VISITS, new_value="1")
        assert harness.app.events == []

    async def test_no_change_raises_unless_the_old_state_was_given(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        with pytest.raises(ValueError, match=r"'sensor\.visits' is already '1'"):
            await harness.simulate_state_change(VISITS, new_value="1")
        with pytest.raises(ValueError, match="is already"):
            await harness.simulate_state_change(VISITS, new_value=1, new_attrs={"unit": "visits"})
        assert harness.app.events == []

        await harness.simulate_state_change(VISITS, old_value="1", new_value="1")
        assert harness.app.values() == [("1", "1")]


class TestSimulatedAttributeChange:
    async def test_the_old_value_is_the_one_the_entity_has(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits", source="door")
        event = await harness.simulate_attribute_change(VISITS, "unit", new_value="people")
        old_state, new_state = event.payload.data.old_state, event.payload.data.new_state
        assert old_state is not None
        assert new_state is not None
        assert old_state["attributes"] == {"unit": "visits", "source": "door"}
        assert new_state["attributes"] == {"unit": "people", "source": "door"}
        assert old_state["state"] == new_state["state"] == "1"

    @pytest.mark.parametrize(
        ("entity_id", "attribute", "kwargs", "message"),
        [
            pytest.param("sensor.missing", "unit", {"state": "1"}, "'sensor.missing' doesn't exist", id="unseeded"),
            pytest.param("sensor.missing", "unit", {"old_value": "a"}, "doesn't exist", id="unseeded_without_state"),
            pytest.param(VISITS, "units", {}, r"no attribute 'units'; it has \['unit'\]", id="missing_attribute"),
            pytest.param(VISITS, "unit", {}, "'unit' of 'sensor.visits' is already 'visits'", id="unchanged"),
            pytest.param(VISITS, "unit", {"state": "9"}, "is already 'visits'", id="unchanged_with_state"),
        ],
    )
    async def test_an_old_value_it_cannot_work_out_raises(
        self, harness: AppTestHarness[VisitsApp], entity_id: str, attribute: str, kwargs: Any, message: str
    ) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        with pytest.raises(ValueError, match=message):
            await harness.simulate_attribute_change(entity_id, attribute, new_value="visits", **kwargs)
        assert harness.app.events == []

    async def test_a_given_old_value_always_sends(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_state(VISITS, "1", unit="visits")
        await harness.simulate_attribute_change(VISITS, "source", old_value=None, new_value="door")
        await harness.simulate_attribute_change(VISITS, "unit", old_value="visits", new_value="visits", state="9")
        assert harness.app.values() == [("1", "1"), ("9", "9")]

    async def test_a_new_attribute_is_absent_from_the_old_state(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.set_states([make_state_dict(VISITS, "1", {"unit": None})])
        added = await harness.simulate_attribute_change(VISITS, "source", old_value=None, new_value="door")
        filled = await harness.simulate_attribute_change(VISITS, "unit", old_value=None, new_value="visits")
        assert added.payload.data.old_state is not None
        assert added.payload.data.old_state["attributes"] == {"unit": None}
        assert filled.payload.data.old_state is not None
        assert filled.payload.data.old_state["attributes"] == {"unit": None, "source": "door"}


class TestSeeding:
    async def test_a_batch_keeps_what_each_record_says(self, harness: AppTestHarness[VisitsApp]) -> None:
        hour_ago = "2026-03-01T11:00:00.000000+00:00"
        group = make_state_dict("light.all", "off", {"entity_id": ["light.a"]}, last_changed=hour_ago)

        await harness.set_states([group, make_state_dict(VISITS, "1")])

        known, cached = await api_and_cache(harness, "light.all")
        assert known == cached == group
        assert harness.app.events == []

    async def test_a_bad_record_seeds_nothing(self, harness: AppTestHarness[VisitsApp]) -> None:
        with pytest.raises(ValueError, match="'not an id'"):
            await harness.set_states([make_state_dict(VISITS, "1"), make_state_dict("not an id", "1")])
        assert (await api_and_cache(harness, VISITS)) == (None, None)

    async def test_seed_state_rejects_a_record_for_another_entity(self, harness: AppTestHarness[VisitsApp]) -> None:
        with pytest.raises(ValueError, match=r"'sensor\.visits' names a different entity, 'sensor\.alert'"):
            await harness.require_harness().seed_state(VISITS, make_state_dict(ALERT, "1"))

    async def test_a_seed_wins_over_a_write_still_on_its_way(self, harness: AppTestHarness[VisitsApp]) -> None:
        await harness.app.api.set_state(VISITS, "A")
        assert harness.require_harness().bus_service.dispatch_inbound_count == 1

        await harness.set_state(VISITS, "10")
        await harness.drain()

        known, cached = await api_and_cache(harness, VISITS)
        assert known["state"] == cached["state"] == "10"

    async def test_a_seed_does_not_wait_for_a_running_handler(self, harness: AppTestHarness[VisitsApp]) -> None:
        event = create_state_change_event(entity_id="input_boolean.wait", old_value="off", new_value="on")
        await harness.require_harness().send_event(event)
        await wait_for(lambda: harness.app.waiting, desc="handler running")

        await harness.set_state(VISITS, "10")

        assert harness.require_harness().bus_service.dispatch_pending_count == 1
        harness.app.gate.set()
        await harness.drain()

    async def test_events_that_never_land_time_out_and_seed_nothing(self, harness: AppTestHarness[VisitsApp]) -> None:
        root = harness.require_harness()
        release = asyncio.Event()

        async def stuck(_event: object) -> None:
            await release.wait()

        with patch.object(root.bus_service, "apply_to_state_cache", stuck), patch.object(Timeouts, "STATE_SEED", 0.05):
            await harness.app.api.set_state(ALERT, "sent")
            with pytest.raises(TimeoutError, match=r"\['sensor\.visits'\].*1 sent event\(s\) still in transit"):
                await harness.set_state(VISITS, "10")
            release.set()
            await harness.drain()

        assert (await api_and_cache(harness, VISITS)) == (None, None)


def test_factories_build_records_a_harness_accepts_without_a_cast() -> None:
    record: HassStateDict = make_state_dict(VISITS, "1")
    assert record["entity_id"] == VISITS
