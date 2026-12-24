"""FakeStates: what a write or an event changes, and which seeds are accepted."""

from typing import Any, cast

import pytest

from hassette.events import HassStateDict
from hassette.exceptions import EntityNotFoundError
from hassette.testing import create_state_change_event, make_state_dict
from hassette.testing.fake_states import FakeStates, complete_seeds
from tests.support.factories import make_hass_event, make_hassette_event

LIGHT = "light.kitchen"
BEFORE = "2026-01-01T00:00:00.000000+00:00"
NOW = "2026-01-01T01:00:00.000000+00:00"


def states_with(*records: HassStateDict) -> FakeStates:
    states = FakeStates()
    states.store(records)
    return states


def seeded(state: str = "on", attributes: dict[str, Any] | None = None) -> HassStateDict:
    return make_state_dict(LIGHT, state, attributes, last_changed=BEFORE, last_updated=BEFORE)


class TestChanges:
    def test_new_value_moves_both_stamps(self) -> None:
        change = states_with(seeded("on")).change_for_write(LIGHT, "off", {}, NOW)
        assert change is not None
        assert change.new_state is not None
        assert change.new_state["state"] == "off"
        assert (change.new_state.get("last_changed"), change.new_state.get("last_updated")) == (NOW, NOW)

    def test_new_attributes_keep_last_changed(self) -> None:
        change = states_with(seeded()).change_for_write(LIGHT, "on", {"brightness": 5}, NOW)
        assert change is not None
        assert change.new_state is not None
        assert change.new_state["attributes"] == {"brightness": 5}
        assert (change.new_state.get("last_changed"), change.new_state.get("last_updated")) == (BEFORE, NOW)

    @pytest.mark.parametrize("value", [[1, 2], (1, 2)], ids=["list", "tuple_json_sends_as_list"])
    def test_same_value_and_attributes_change_nothing(self, value: object) -> None:
        states = states_with(seeded("on", {"xy_color": value}))
        assert states.change_for_write(LIGHT, "on", {"xy_color": [1, 2]}, NOW) is None

    def test_writing_a_missing_entity_creates_it(self) -> None:
        change = FakeStates().change_for_write(LIGHT, "on", {}, NOW)
        assert change is not None
        assert change.old_state is None
        assert change.new_state is not None

    def test_deleting_leaves_no_new_state_and_needs_the_entity(self) -> None:
        change = states_with(seeded()).change_for_delete(LIGHT)
        assert change.old_state is not None
        assert change.new_state is None
        with pytest.raises(EntityNotFoundError, match="'light\\.kitchen' not found"):
            FakeStates().change_for_delete(LIGHT)

    def test_asking_for_a_change_stores_nothing(self) -> None:
        states = states_with(seeded())
        states.change_for_write(LIGHT, "off", {}, NOW)
        states.change_for_delete(LIGHT)
        assert states.all() == [states.get(LIGHT)]
        assert states.require(LIGHT)["state"] == "on"


class TestEvents:
    def test_state_changed_stores_the_new_state_or_removes_the_entity(self) -> None:
        states = FakeStates()
        states.apply_event(create_state_change_event(entity_id=LIGHT, old_value=None, new_value="on"))
        assert states.require(LIGHT)["state"] == "on"
        states.apply_event(create_state_change_event(entity_id=LIGHT, old_value="on", new_value=None))
        assert states.get(LIGHT) is None

    @pytest.mark.parametrize("event", [make_hassette_event(), make_hass_event("call_service", {})], ids=["own", "hass"])
    def test_other_events_change_nothing(self, event: Any) -> None:
        states = states_with(seeded())
        states.apply_event(event)
        assert len(states.all()) == 1

    def test_nothing_is_shared_with_the_caller(self) -> None:
        record = seeded("on", {"schedule": ["mon"]})
        event = create_state_change_event(
            entity_id="light.porch", old_value=None, new_value="on", new_attrs={"schedule": ["mon"]}
        )
        states = states_with(record)
        states.apply_event(event)
        assert event.payload.data.new_state is not None
        for held in (record, event.payload.data.new_state, *states.all(), states.require(LIGHT)):
            held["attributes"]["schedule"].append("tue")
        assert [state["attributes"]["schedule"] for state in states.all()] == [["mon"], ["mon"]]


class TestCompleteSeeds:
    def test_missing_fields_are_filled_in_and_given_ones_kept(self) -> None:
        bare: HassStateDict = {
            "entity_id": LIGHT,
            "state": 21.5,
            "attributes": {},
            "context": cast("Any", None),
            "last_changed": BEFORE,
        }
        [seed] = complete_seeds([bare], NOW)
        assert seed["state"] == "21.5"
        assert (seed.get("last_changed"), seed.get("last_updated")) == (BEFORE, NOW)
        assert seed["context"]["id"]

        full = make_state_dict(LIGHT, "on", last_reported=BEFORE)
        assert complete_seeds([full], NOW) == [full]

    @pytest.mark.parametrize(
        ("bad", "message"),
        [
            pytest.param("light.porch", "each state must be a dict", id="mapping_form_key"),
            pytest.param({"state": "on", "attributes": {}}, "None: it isn't a valid entity id", id="no_entity_id"),
            pytest.param(make_state_dict("Porch Light", "on"), "'Porch Light': it isn't a valid", id="bad_entity_id"),
            pytest.param(make_state_dict(LIGHT, "off"), "'light.kitchen' twice", id="duplicate"),
            pytest.param(make_state_dict("light.porch", cast("Any", None)), "'light.porch' without", id="no_state"),
            pytest.param({"entity_id": "light.porch", "state": "on"}, "must be a dict, not None", id="no_attributes"),
        ],
    )
    def test_bad_record_is_named(self, bad: Any, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            complete_seeds([seeded(), bad], NOW)
