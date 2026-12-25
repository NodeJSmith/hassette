"""What FakeApi records for each write: the request, spelled with the ``Api`` method's argument names."""

import threading
from collections.abc import Awaitable, Callable
from enum import StrEnum
from types import MappingProxyType
from typing import Any, get_args

import pytest
from hassette_wire import ApiWriteKind

from hassette.models.helpers import (
    CreateInputNumberParams,
    CreateInputSelectParams,
    InputNumberRecord,
    UpdateInputNumberParams,
)
from hassette.testing import ApiCall, FakeApi, make_state_dict
from tests.support.factories import make_fake_api


class EntityId(StrEnum):
    KITCHEN = "light.kitchen"


def service_call(domain: str, service: str, target: dict[str, list[str]] | None = None, **kwargs: Any) -> ApiCall:
    """The record of a service call nobody waited for, unless ``kwargs`` say otherwise."""
    base = {"domain": domain, "service": service, "target": target, "return_response": False, "wait_for_ack": False}
    return ApiCall("call_service", base | kwargs)


# One exact record per write kind, made through the real method: ApiWrite also serves telemetry, so its shape can
# change for reasons that must not change what tests assert on.
RECORD_BY_KIND: dict[str, tuple[Callable[[FakeApi], Awaitable[Any]], ApiCall]] = {
    "call_service": (
        lambda api: api.call_service(
            "light", "turn_on", {"entity_id": "light.a", "area_id": ["hall"]}, brightness=150, flash=None
        ),
        service_call("light", "turn_on", {"entity_id": ["light.a"], "area_id": ["hall"]}, brightness=150),
    ),
    "fire_event": (
        lambda api: api.fire_event("my_event", {"zone": "kitchen"}),
        ApiCall("fire_event", {"event_type": "my_event", "event_data": {"zone": "kitchen"}}),
    ),
    "set_state": (
        lambda api: api.set_state(EntityId.KITCHEN, 5, {"unit": "W"}),
        ApiCall("set_state", {"entity_id": "light.kitchen", "state": 5, "attributes": {"unit": "W"}}),
    ),
    "delete_entity": (
        lambda api: api.delete_entity(EntityId.KITCHEN),
        ApiCall("delete_entity", {"entity_id": "light.kitchen"}),
    ),
    "helper_create": (
        lambda api: api.helpers.create(CreateInputNumberParams(name="Level", min=0, max=10)),
        ApiCall("create_input_number", {"name": "Level", "min": 0, "max": 10}),
    ),
    "helper_update": (
        lambda api: api.helpers.update("level", UpdateInputNumberParams(max=20, icon=None)),
        ApiCall("update_input_number", {"helper_id": "level", "max": 20, "icon": None}),
    ),
    "helper_delete": (
        lambda api: api.helpers.delete("input_number", "level"),
        ApiCall("delete_input_number", {"helper_id": "level"}),
    ),
}


def make_api() -> FakeApi:
    api = make_fake_api(states=[make_state_dict("light.kitchen", "on", {"brightness": 200})])
    api.helper_store.seed(InputNumberRecord(id="level", name="Level", min=0, max=5))
    return api


def test_every_write_kind_has_an_expected_record() -> None:
    assert RECORD_BY_KIND.keys() == set(get_args(ApiWriteKind))


@pytest.mark.parametrize("kind", RECORD_BY_KIND)
async def test_exact_record(kind: str) -> None:
    api = make_api()
    write, expected = RECORD_BY_KIND[kind]
    await write(api)
    assert api.calls == [expected]
    entity_id = api.calls[0].kwargs.get("entity_id")
    assert entity_id is None or type(entity_id) is str


async def test_same_request_gives_the_same_record_however_it_is_spelled() -> None:
    api = make_api()
    await api.turn_on("light.x", brightness=1)
    await api.turn_on(" Light.X ", domain="light", brightness=1, transition=None)
    await api.call_service("light", "turn_on", entity_id="light.x", brightness=1)
    await api.call_service("light", "turn_on", target={"entity_id": ["light.x"]}, brightness=1)
    assert api.calls == [service_call("light", "turn_on", {"entity_id": ["light.x"]}, brightness=1)] * 4


async def test_notify_records_the_service_call_it_makes() -> None:
    api = make_api()
    await api.notify("door open", "notify.phone", data={"push": 1})
    assert api.calls == [service_call("notify", "phone", message="door open", data={"push": 1})]


async def test_invalid_notifier_raises_and_records_nothing() -> None:
    api = make_api()
    with pytest.raises(ValueError, match="notifier"):
        await api.notify("hello", "light.kitchen")
    assert api.calls == []


@pytest.mark.parametrize("asked", [{"return_response": True}, {"wait_for_ack": True}])
async def test_wait_for_ack_is_true_whenever_the_call_waits(asked: dict[str, Any]) -> None:
    api = make_api()
    api.set_outcome("call_service", {})
    await api.call_service("script", "run", **asked)
    assert api.calls == [service_call("script", "run", None, **({"wait_for_ack": True} | asked))]


@pytest.mark.parametrize("empty", [None, {}])
async def test_empty_attributes_and_event_data_record_as_none(empty: dict[str, Any] | None) -> None:
    api = make_api()
    await api.set_state("sensor.x", "1", empty)
    await api.fire_event("my_event", empty)
    set_state, fire_event = api.calls
    assert set_state.kwargs["attributes"] is None
    assert fire_event.kwargs["event_data"] is None


@pytest.mark.parametrize("action", ["increment", "decrement", "reset"])
async def test_counter_action_records_a_waited_service_call(action: str) -> None:
    api = make_api()
    await getattr(api.helpers, action)("counter.visits")
    assert api.calls == [service_call("counter", action, {"entity_id": ["counter.visits"]}, wait_for_ack=True)]


@pytest.mark.parametrize(
    "write",
    [
        lambda api, nested: api.turn_on("light.kitchen", values=nested),
        lambda api, nested: api.call_service("light", "turn_on", values=nested),
        lambda api, nested: api.set_state("sensor.x", "1", {"values": nested}),
        lambda api, nested: api.fire_event("my_event", {"values": nested}),
        lambda api, nested: api.notify("hi", "phone", data={"values": nested}),
        lambda api, nested: api.helpers.create(CreateInputSelectParams(name="Mode", options=nested)),
    ],
    ids=["turn_on", "call_service", "set_state", "fire_event", "notify", "helper_create"],
)
async def test_record_is_unchanged_when_the_app_later_changes_what_it_passed(write: Callable[..., Any]) -> None:
    api = make_api()
    nested = ["a"]
    await write(api, nested)
    nested.append("b")
    assert "'b'" not in repr(api.calls[0].kwargs)
    assert "'a'" in repr(api.calls[0].kwargs)


async def test_read_only_mapping_records_as_a_dict() -> None:
    api = make_api()
    await api.turn_on("light.kitchen", presets=[MappingProxyType({"rgb_color": (255, 0, 0)})])
    preset = api.calls[0].kwargs["presets"][0]
    assert type(preset) is dict
    assert preset == {"rgb_color": (255, 0, 0)}


async def test_uncopyable_argument_raises_and_records_nothing() -> None:
    """A value that can't be copied raises, as Home Assistant's JSON transport would for the same payload."""
    api = make_api()
    with pytest.raises(TypeError):
        await api.fire_event("my_event", {"lock": threading.Lock()})
    assert api.calls == []


async def test_a_write_sent_through_a_transport_is_answered_but_not_recorded() -> None:
    api = make_api()
    await api.ws_send_json(type="call_service", domain="light", service="turn_on")
    await api.post_rest_request("states/sensor.x", data={"state": "1"})
    assert api.calls == []
