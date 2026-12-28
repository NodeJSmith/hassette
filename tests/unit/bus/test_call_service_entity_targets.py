"""How entity filters and the entity ID dependencies read the target of a ``call_service`` event.

Home Assistant fires the event with whatever shape the caller sent: a string, a list, or a comma-separated
string. An ID passed in ``target`` is always a list, even when it is the only one.
"""

from typing import Any

import pytest

from hassette import MISSING_VALUE, A, C, D, P
from hassette.bus.injection import ParameterInjector
from hassette.events import CallServiceEvent
from hassette.exceptions import DependencyResolutionError
from hassette.testing import create_call_service_event, create_state_change_event
from hassette.testing._factories import create_hass_event
from hassette.types import ChangeType
from hassette.utils.type_utils import get_typed_signature

ONE_ENTITY = [
    pytest.param("light.a", id="string"),
    pytest.param(["light.a"], id="one-item-list"),
]
TWO_ENTITIES = [
    pytest.param(["light.a", "light.b"], id="list"),
    pytest.param("light.a, light.b", id="comma-separated"),
    pytest.param(["Light.A", "light.b"], id="mixed-case"),
]
MATCH_IS_SECOND = [
    pytest.param(["switch.b", "light.a"], id="list-match-second"),
    pytest.param("switch.b, light.a", id="comma-separated-match-second"),
]
NO_ENTITY = [
    pytest.param({}, id="no-key"),
    pytest.param({"entity_id": None}, id="none"),
    pytest.param({"entity_id": []}, id="empty-list"),
    pytest.param({"entity_id": ""}, id="empty-string"),
    pytest.param({"entity_id": [""]}, id="list-of-empty-string"),
]


def turn_on(service_data: dict[str, Any]) -> CallServiceEvent:
    return create_call_service_event(domain="light", service="turn_on", service_data=service_data)


def inject(handler: Any, event: CallServiceEvent) -> dict[str, Any]:
    return ParameterInjector(handler.__name__, get_typed_signature(handler)).inject_parameters(event)


def wants_one(entity_id: D.EntityId) -> None: ...


def wants_maybe_one(entity_id: D.MaybeEntityId) -> None: ...


def wants_all(entity_ids: D.EntityIds) -> None: ...


class TestFilters:
    @pytest.mark.parametrize("target", [*ONE_ENTITY, *TWO_ENTITIES, *MATCH_IS_SECOND])
    @pytest.mark.parametrize("pattern", ["light.a", "light.*"])
    def test_matches_when_any_target_matches(self, target: str | list[str], pattern: str) -> None:
        event = turn_on({"entity_id": target})

        assert P.EntityMatches(pattern)(event) is True
        assert P.ServiceDataWhere({"entity_id": pattern})(event) is True

    @pytest.mark.parametrize("target", [*ONE_ENTITY, *TWO_ENTITIES])
    @pytest.mark.parametrize("pattern", ["light.c", "switch.*"])
    def test_does_not_match_when_no_target_matches(self, target: str | list[str], pattern: str) -> None:
        event = turn_on({"entity_id": target})

        assert P.EntityMatches(pattern)(event) is False
        assert P.ServiceDataWhere({"entity_id": pattern})(event) is False

    @pytest.mark.parametrize("service_data", NO_ENTITY)
    def test_does_not_match_a_call_without_entities(self, service_data: dict[str, Any]) -> None:
        event = turn_on(service_data)

        assert P.EntityMatches("*")(event) is False
        assert P.ServiceDataWhere({"entity_id": "*"})(event) is False

    def test_glob_matches_each_id_not_the_joined_string(self) -> None:
        """``light.*b`` spans "light.a, switch.b" as one string but matches neither ID."""
        event = turn_on({"entity_id": "light.a, switch.b"})

        assert P.EntityMatches("light.*b")(event) is False

    @pytest.mark.parametrize(
        ("condition", "auto_glob"),
        [
            pytest.param(C.Glob("light.*"), True, id="glob-condition"),
            pytest.param(C.StartsWith("light."), True, id="starts-with"),
            pytest.param(C.EndsWith(".a"), True, id="ends-with"),
            pytest.param(C.Contains("ht.a"), True, id="contains"),
            pytest.param(C.Regex(r"light\.a$"), True, id="regex"),
            pytest.param(C.IsIn(["light.a", "light.z"]), True, id="is-in"),
            pytest.param(C.IsOrContains("light.a"), True, id="is-or-contains"),
            pytest.param("light.a", False, id="literal-without-auto-glob"),
            pytest.param("Light.A", True, id="mixed-case-filter"),
        ],
    )
    def test_service_data_where_conditions_match_any_target(self, condition: ChangeType, auto_glob: bool) -> None:
        predicate = P.ServiceDataWhere({"entity_id": condition}, auto_glob=auto_glob)

        assert predicate(turn_on({"entity_id": ["light.a", "switch.b"]})) is True

    def test_filter_case_is_ignored(self) -> None:
        assert P.EntityMatches("Light.A")(turn_on({"entity_id": "Light.A"})) is True
        assert P.EntityMatches("Light.A")(create_hass_event("custom", {"entity_id": "Light.A"})) is True

    def test_other_conditions_get_the_value_as_sent(self) -> None:
        received: list[Any] = []
        predicate = P.ServiceDataWhere({"entity_id": lambda value: received.append(value) or True})

        predicate(turn_on({"entity_id": ["light.a"]}))

        assert received == [["light.a"]]

    def test_other_service_data_keys_compare_the_whole_value(self) -> None:
        event = turn_on({"entity_id": "light.a", "effect": ["rainbow", "pulse"]})

        assert P.ServiceDataWhere({"effect": "rainbow"})(event) is False


class TestDependencies:
    @pytest.mark.parametrize("target", ONE_ENTITY)
    def test_one_entity(self, target: str | list[str]) -> None:
        event = turn_on({"entity_id": target})

        assert inject(wants_one, event) == {"entity_id": "light.a"}
        assert inject(wants_maybe_one, event) == {"entity_id": "light.a"}
        assert inject(wants_all, event) == {"entity_ids": ["light.a"]}

    @pytest.mark.parametrize("target", TWO_ENTITIES)
    def test_several_entities(self, target: str | list[str]) -> None:
        event = turn_on({"entity_id": target})

        assert inject(wants_all, event) == {"entity_ids": ["light.a", "light.b"]}
        for handler in (wants_one, wants_maybe_one):
            with pytest.raises(DependencyResolutionError, match=r"light\.a, light\.b.*D\.EntityIds"):
                inject(handler, event)

    @pytest.mark.parametrize("service_data", NO_ENTITY)
    def test_no_entity(self, service_data: dict[str, Any]) -> None:
        event = turn_on(service_data)

        assert inject(wants_maybe_one, event) == {"entity_id": MISSING_VALUE}
        for handler in (wants_one, wants_all):
            with pytest.raises(DependencyResolutionError):
                inject(handler, event)


class TestAccessors:
    @pytest.mark.parametrize("target", ONE_ENTITY)
    def test_get_entity_id_unwraps_a_single_target(self, target: str | list[str]) -> None:
        assert A.get_entity_id(turn_on({"entity_id": target})) == "light.a"

    @pytest.mark.parametrize("target", TWO_ENTITIES)
    def test_get_entity_id_returns_a_list_for_several_targets(self, target: str | list[str]) -> None:
        assert A.get_entity_id(turn_on({"entity_id": target})) == ["light.a", "light.b"]

    def test_state_change_has_one_entity(self) -> None:
        event = create_state_change_event(entity_id="light.a", old_value="off", new_value="on")

        assert A.get_entity_ids(event) == ["light.a"]

    def test_custom_event_can_carry_a_list(self) -> None:
        event = create_hass_event("custom", {"entity_id": ["light.a", "light.b"]})

        assert A.get_entity_ids(event) == ["light.a", "light.b"]
        assert P.EntityMatches("light.b")(event) is True

    @pytest.mark.parametrize("entity_id", ["", None, []])
    def test_custom_event_with_an_empty_value_has_no_entity(self, entity_id: Any) -> None:
        assert A.get_entity_ids(create_hass_event("custom", {"entity_id": entity_id})) is MISSING_VALUE
