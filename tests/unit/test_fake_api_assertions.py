"""FakeApi's assertion methods: which calls an assertion finds, and which assertions are refused."""

from collections.abc import Callable
from typing import Any
from unittest.mock import ANY

import pytest
from pydantic import SecretStr

from hassette.models.helpers import CreateInputBooleanParams, InputBooleanRecord, UpdateInputBooleanParams
from hassette.testing import FakeApi, make_state_dict
from tests.support.factories import make_fake_api

KWARG_ASSERTIONS = ["assert_called", "assert_called_partial", "assert_called_exact", "assert_not_called"]


async def turn_on_directly(api: FakeApi) -> None:
    await api.turn_on("light.kitchen", brightness=150)


async def turn_on_by_keyword(api: FakeApi) -> None:
    await api.call_service("light", "turn_on", entity_id="light.kitchen", brightness=150)


async def turn_on_by_target(api: FakeApi) -> None:
    await api.call_service("light", "turn_on", {"entity_id": ["light.kitchen"]}, brightness=150)


@pytest.mark.parametrize("call", [turn_on_directly, turn_on_by_keyword, turn_on_by_target])
@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("turn_on", {}),
        ("turn_on", {"entity_id": "light.kitchen"}),
        ("turn_on", {"entity_id": ["light.kitchen"], "domain": "light"}),
        ("turn_on", {"entity_id": " Light.Kitchen", "domain": None}),
        ("turn_on", {"target": {"entity_id": "light.kitchen"}, "brightness": 150}),
        ("call_service", {"service": "turn_on", "entity_id": "light.kitchen"}),
        ("call_service", {"domain": "light", "target": {"entity_id": ["light.kitchen"]}, "return_response": None}),
        ("call_service", {"entity_id": "light.kitchen", "transition": None, "area_id": None}),
    ],
)
async def test_any_spelling_finds_any_spelling(
    call: Callable[[FakeApi], Any], method: str, kwargs: dict[str, Any]
) -> None:
    api = make_fake_api()
    await call(api)
    api.assert_called(method, **kwargs)
    api.assert_called_partial(method, **kwargs)
    api.assert_call_count(method, 1, **kwargs)
    with pytest.raises(AssertionError, match="not to have been called"):
        api.assert_not_called(method, **kwargs)


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("turn_off", {}),
        ("notify", {}),
        ("set_state", {}),
        ("turn_on", {"entity_id": "light.hall"}),
        ("turn_on", {"brightness": 1}),
        ("turn_on", {"brightness": None}),
        ("turn_on", {"target": None}),
        ("turn_on", {"entity_id": None}),
        ("turn_on", {"area_id": "kitchen"}),
        ("call_service", {"domain": "switch"}),
        ("call_service", {"wait_for_ack": True}),
    ],
)
async def test_a_different_call_is_not_found(method: str, kwargs: dict[str, Any]) -> None:
    api = make_fake_api()
    await turn_on_directly(api)
    api.assert_not_called(method, **kwargs)
    api.assert_call_count(method, 0, **kwargs)
    with pytest.raises(AssertionError):
        api.assert_called(method, **kwargs)


async def test_target_none_matches_a_call_that_names_no_target() -> None:
    api = make_fake_api()
    await api.call_service("scene", "reload")
    api.assert_called("call_service", target=None)
    api.assert_called("call_service", target={})
    api.assert_called("call_service", entity_id=None)
    api.assert_called_exact("call_service", domain="scene", service="reload")


async def test_a_list_means_all_of_these_unless_negated_then_none_of_these() -> None:
    api = make_fake_api()
    await api.call_service("light", "turn_on", entity_id=["light.a", "light.b"])

    api.assert_called("turn_on", entity_id="light.a")
    api.assert_called("turn_on", entity_id=["light.b", "light.a"])
    api.assert_call_count("turn_on", 0, entity_id=["light.a", "light.c"])
    with pytest.raises(AssertionError):
        api.assert_called("turn_on", entity_id=["light.a", "light.c"])

    with pytest.raises(AssertionError):
        api.assert_not_called("turn_on", entity_id=["light.a", "light.c"])
    with pytest.raises(AssertionError):
        api.assert_not_called("turn_on", target={"entity_id": "light.a", "area_id": "attic"})
    api.assert_not_called("turn_on", entity_id=["light.c", "light.d"])


@pytest.mark.parametrize("method", ["set_state", "delete_entity"])
async def test_entity_writes_follow_the_id_rules(method: str) -> None:
    api = make_fake_api(states=[make_state_dict("sensor.x", "0")])
    await getattr(api, method)("sensor.x", *(["1"] if method == "set_state" else []))
    api.assert_called(method, entity_id="Sensor.X")
    api.assert_not_called(method, entity_id=["sensor.y", "sensor.z"])
    with pytest.raises(AssertionError):
        api.assert_not_called(method, entity_id=["sensor.x", "sensor.y"])
    with pytest.raises(AssertionError):
        api.assert_called(method, entity_id=["sensor.x", "sensor.y"])


async def test_empty_attributes_and_event_data_match_a_call_without_them() -> None:
    api = make_fake_api()
    await api.set_state("sensor.x", "1", {})
    await api.fire_event("my_event", {})
    api.assert_called("set_state", attributes={})
    api.assert_called("fire_event", event_data={})
    api.assert_called_exact("fire_event", event_type="my_event")


async def test_notify_finds_notify_and_the_service_call() -> None:
    api = make_fake_api()
    await api.notify("one", "phone")
    await api.call_service("notify", "phone", message="two", title="T")
    api.assert_call_count("notify", 2, notifier="notify.phone")
    api.assert_called("notify", notifier="phone", message="two", title="T")
    api.assert_called("notify", message="one", title=None)
    api.assert_called_exact("notify", message="one", notifier="phone")


class TestExact:
    @pytest.mark.parametrize("call", [turn_on_directly, turn_on_by_keyword, turn_on_by_target])
    async def test_fills_in_what_a_caller_may_leave_out(self, call: Callable[[FakeApi], Any]) -> None:
        api = make_fake_api()
        await call(api)
        api.assert_called_exact("turn_on", entity_id="light.kitchen", brightness=150)
        api.assert_called_exact(
            "call_service", domain="light", service="turn_on", entity_id="light.kitchen", brightness=150
        )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"entity_id": "light.kitchen"},
            {"brightness": 150},
            {"entity_id": ["light.kitchen", "light.hall"], "brightness": 150},
            {"entity_id": "light.kitchen", "brightness": 150, "domain": "homeassistant"},
            {"entity_id": "light.kitchen", "brightness": 150, "wait_for_ack": True},
        ],
    )
    async def test_refuses_any_difference(self, kwargs: dict[str, Any]) -> None:
        api = make_fake_api()
        await turn_on_directly(api)
        with pytest.raises(AssertionError, match="none matched kwargs exactly"):
            api.assert_called_exact("turn_on", **kwargs)

    async def test_a_call_with_more_ids_is_not_exact(self) -> None:
        api = make_fake_api()
        await api.call_service("light", "turn_on", entity_id=["light.a", "light.b"])
        api.assert_called_exact("turn_on", entity_id=["light.b", "light.a"])
        with pytest.raises(AssertionError):
            api.assert_called_exact("turn_on", entity_id="light.a")

    async def test_a_call_for_a_response_counts_as_waited(self) -> None:
        api = make_fake_api()
        api.set_outcome("call_service", {}, service="get_forecasts")
        await api.call_service("weather", "get_forecasts", return_response=True)
        api.assert_called_exact("call_service", domain="weather", service="get_forecasts", return_response=True)


class TestAny:
    """``unittest.mock.ANY`` matches any value, and as an id any call that names one."""

    async def test_matches_whichever_entity_and_still_checks_the_rest(self) -> None:
        api = make_fake_api()
        await api.turn_on("light.kitchen", brightness=150)
        for kwargs in ({"entity_id": ANY}, {"target": {"entity_id": ANY}}, {"entity_id": ANY, "domain": "light"}):
            api.assert_called("turn_on", **kwargs)
            api.assert_called_exact("turn_on", brightness=150, **kwargs)
            with pytest.raises(AssertionError):
                api.assert_called_exact("turn_on", **kwargs)
            with pytest.raises(AssertionError):
                api.assert_not_called("turn_on", **kwargs)

    async def test_an_id_must_be_named(self) -> None:
        api = make_fake_api()
        await api.call_service("light", "turn_on", area_id="office")
        api.assert_not_called("turn_on", entity_id=ANY)
        api.assert_called_exact("call_service", domain="light", service="turn_on", area_id=ANY)
        with pytest.raises(AssertionError):
            api.assert_called("turn_on", entity_id=ANY)
        with pytest.raises(AssertionError):
            api.assert_called_exact("call_service", domain="light", service="turn_on", entity_id=ANY)

    async def test_an_empty_id_list_names_nothing(self) -> None:
        api = make_fake_api()
        await api.call_service("light", "turn_on", target={"entity_id": []})
        with pytest.raises(AssertionError):
            api.assert_called("turn_on", entity_id=ANY)
        with pytest.raises(AssertionError):
            api.assert_called_exact("turn_on", domain="light", entity_id=ANY)

    async def test_matches_a_secret(self) -> None:
        api = make_fake_api()
        await api.call_service("lock", "unlock", code=SecretStr("1234"), data={"pin": SecretStr("1234")})
        api.assert_called("call_service", code=ANY, data={"pin": ANY})
        with pytest.raises(AssertionError):
            api.assert_not_called("call_service", code=ANY)

    async def test_entity_write(self) -> None:
        api = make_fake_api()
        await api.set_state("sensor.x", "1")
        api.assert_called_exact("set_state", entity_id=ANY, state="1")
        with pytest.raises(AssertionError):
            api.assert_not_called("set_state", entity_id=ANY)

    async def test_notifier_and_return_response(self) -> None:
        api = make_fake_api()
        await api.notify("hi", "phone")
        api.assert_called_exact("notify", message="hi", notifier=ANY)
        with pytest.raises(AssertionError):
            api.assert_not_called("call_service", return_response=ANY)


class TestHelperWrites:
    async def test_none_means_cleared_not_left_out(self) -> None:
        api = make_fake_api()
        api.helper_store.seed(InputBooleanRecord(id="away", name="Away", icon="mdi:plane"))
        await api.helpers.update("away", UpdateInputBooleanParams(initial=True))
        api.assert_not_called("update_input_boolean", icon=None)
        with pytest.raises(AssertionError):
            api.assert_called("update_input_boolean", icon=None)
        await api.helpers.update("away", UpdateInputBooleanParams(icon=None))
        api.assert_called_exact("update_input_boolean", helper_id="away", icon=None)

    async def test_create_is_found_by_its_params_fields(self) -> None:
        api = make_fake_api()
        await api.helpers.create(CreateInputBooleanParams(name="Away"))
        api.assert_called("create_input_boolean", name="Away")


class TestRefusedAssertions:
    """An assertion that could never match raises, so a negative one can't pass by mistake."""

    @pytest.mark.parametrize("assertion", KWARG_ASSERTIONS)
    @pytest.mark.parametrize(
        ("method", "kwargs", "message"),
        [
            ("turn-on", {}, r"Unknown recorded API method 'turn-on'.*turn_on"),
            ("open_cover", {}, "Unknown recorded API method"),
            ("get_state", {}, "Unknown recorded API method"),
            ("set_state", {"entity": "sensor.x"}, r"'entity'.*'entity_id'"),
            ("notify", {"notifier_": "phone"}, r"'notifier_'.*'notifier'"),
            ("notify", {"notifier": "light.kitchen"}, "Invalid notifier"),
            ("create_input_boolean", {"helper_name": "Away"}, r"'helper_name'.*'name'"),
            ("turn_on", {"service": "turn_off"}, "always sends service='turn_on'"),
            ("turn_on", {"entity_id": "light.*"}, r"glob.*List the ids.*ANY"),
            ("turn_on", {"target": {"entity_id": ["light.a", "light.?"]}}, "glob"),
            ("set_state", {"entity_id": "sensor.*"}, "glob"),
            ("delete_entity", {"entity_id": "sensor.*"}, "glob"),
            ("turn_on", {"entity_id": []}, "names no ids"),
            ("turn_on", {"entity_id": 5}, "must be an id or a list of ids"),
            ("turn_on", {"entity_id": [ANY]}, "must be an id or a list of ids"),
            ("turn_on", {"target": ANY}, "Use entity_id=ANY"),
            ("notify", {"notifier": None}, "must be a notify service name"),
            ("turn_on", {"target": "light.kitchen"}, "must map target keys to ids"),
            ("turn_on", {"target": []}, "must map target keys to ids"),
            ("turn_on", {"target": ""}, "must map target keys to ids"),
            ("turn_on", {"target": False}, "must map target keys to ids"),
            ("turn_on", {"target": {"entity": "light.kitchen"}}, "Unknown target key"),
            ("turn_on", {"target": {"entity_id": "light.a"}, "entity_id": "light.b"}, "not both"),
            ("turn_on", {"target": {"entity_id": "light.a"}, "area_id": "attic"}, "not both"),
            ("turn_on", {"target": None, "entity_id": "light.a"}, "not both"),
            ("turn_on", {"target": {"entity_id": "light.a"}, "entity_id": None}, "not both"),
        ],
    )
    async def test_raises_value_error(self, assertion: str, method: str, kwargs: dict[str, Any], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            getattr(make_fake_api(), assertion)(method, **kwargs)

    async def test_call_count_and_get_calls_refuse_too(self) -> None:
        api = make_fake_api()
        with pytest.raises(ValueError, match="Unknown recorded API method"):
            api.assert_call_count("turn-on", 0)
        with pytest.raises(ValueError, match="glob"):
            api.assert_call_count("turn_on", 0, entity_id="light.*")
        with pytest.raises(ValueError, match="non-negative"):
            api.assert_call_count("turn_on", -1)
        with pytest.raises(ValueError, match="Unknown recorded API method"):
            api.get_calls("turn-on")

    async def test_service_data_names_are_not_checked(self) -> None:
        make_fake_api().assert_not_called("turn_on", custom_service_field=True)


class TestGetCalls:
    async def test_shortcut_selects_calls_in_their_recorded_form(self) -> None:
        api = make_fake_api()
        await api.turn_on("light.a")
        await api.call_service("switch", "turn_on", entity_id="switch.b")
        await api.turn_off("light.a")
        assert len(api.get_calls()) == 3
        calls = api.get_calls("turn_on")
        assert [call.method for call in calls] == ["call_service"] * 2
        assert [call.kwargs["target"]["entity_id"] for call in calls] == [["light.a"], ["switch.b"]]


class TestMessages:
    async def test_never_called(self) -> None:
        with pytest.raises(AssertionError, match="'turn_on' to have been called, but it was never called"):
            make_fake_api().assert_called_exact("turn_on")

    async def test_closest_call_differences(self) -> None:
        api = make_fake_api()
        await api.turn_on("light.hallway", brightness=100)
        await api.turn_on("light.kitchen", brightness=150)
        with pytest.raises(AssertionError) as exc_info:
            api.assert_called("turn_on", entity_id="light.kitchen", brightness=200, transition=1)
        message = str(exc_info.value)
        assert "Closest call #2" in message
        assert "missing={'transition': 1}" in message
        assert "mismatched={'brightness': {'expected': 200, 'actual': 150}}" in message

    async def test_target_difference_and_extra_arguments(self) -> None:
        api = make_fake_api()
        await api.turn_on("light.hall", brightness=100)
        with pytest.raises(AssertionError) as exc_info:
            api.assert_called_exact("turn_on", entity_id="light.kitchen")
        message = str(exc_info.value)
        assert "'expected': {'entity_id': ['light.kitchen']}, 'actual': {'entity_id': ['light.hall']}" in message
        assert "extra={'brightness': 100}" in message
