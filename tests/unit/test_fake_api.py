"""FakeApi: which requests it answers, what it answers with, and that it stays in step with ``Api``."""

import copy
import inspect
import re
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from hassette_codegen.sync_facade import LIFECYCLE_METHODS
from whenever import Instant

from hassette.api import Api
from hassette.api.helpers import HelperClient
from hassette.exceptions import CommandNotSentError, EntityNotFoundError, HttpRequestError
from hassette.models.entities.light import LightEntity
from hassette.models.helpers import CreateInputBooleanParams, InputBooleanRecord, UpdateInputBooleanParams
from hassette.testing import ApiCall, FakeApi, make_state_dict
from hassette.testing.api_call import API_WRITES, SHORTCUTS
from tests.support.factories import make_fake_api
from tests.unit.conftest import public_async_methods

START = "2026-01-01T00:00:00+00:00"
LIGHT = "light.kitchen"

# Every public async method of Api and HelperClient, with arguments to call it with. A new method fails
# test_every_public_method_is_classified until it is added to the table that describes it.
ANSWERED_READS: dict[str, tuple[Any, ...]] = {
    "entity_exists": (LIGHT,),
    "get_attribute": (LIGHT, "brightness"),
    "get_entity": (LIGHT, LightEntity),
    "get_entity_or_none": (LIGHT, LightEntity),
    "get_notify_services": (),
    "get_state": (LIGHT,),
    "get_state_or_none": (LIGHT,),
    "get_state_raw": (LIGHT,),
    "get_state_value": (LIGHT,),
    "get_states": (),
    "get_states_raw": (),
}
UNANSWERED_READS: dict[str, tuple[Any, ...]] = {
    "get_calendar_events": ("calendar.home", START, START),
    "get_calendars": (),
    "get_camera_image": ("camera.porch",),
    "get_config": (),
    "get_histories": ([LIGHT], START),
    "get_history": (LIGHT, START),
    "get_logbook": (LIGHT, START, START),
    "get_panels": (),
    "get_services": (),
    "render_template": ("{{ 1 }}",),
}
WRITES: dict[str, tuple[Any, ...]] = {
    "call_service": ("light", "turn_on"),
    "delete_entity": (LIGHT,),
    "fire_event": ("my_event",),
    "notify": ("hello", "phone"),
    "set_state": (LIGHT, "off"),
    "toggle": (LIGHT,),
    "turn_off": (LIGHT,),
    "turn_on": (LIGHT,),
}
# Internal steps the methods above run through; each has its own tests below or is a one-line delegate to one.
TRANSPORT_METHODS = frozenset(
    {
        "delete_rest_request",
        "get_rest_request",
        "post_rest_request",
        "rest_request",
        "send_write",
        "ws_send_and_wait",
        "ws_send_json",
    }
)
HELPER_READS: dict[str, tuple[Any, ...]] = {"list": ("input_boolean",)}
HELPER_WRITES: dict[str, tuple[Any, ...]] = {
    "create": (CreateInputBooleanParams(name="Guest Mode"),),
    "decrement": ("counter.visits",),
    "delete": ("input_boolean", "vacation_mode"),
    "increment": ("counter.visits",),
    "reset": ("counter.visits",),
    "update": ("vacation_mode", UpdateInputBooleanParams(initial=True)),
}

OVERRIDDEN_METHODS = [
    name for name, member in vars(FakeApi).items() if inspect.isfunction(member) and hasattr(Api, name)
]


def make_seeded_api() -> FakeApi:
    """A FakeApi holding a light and an ``input_boolean`` helper."""
    api = make_fake_api(states=[make_state_dict(LIGHT, "on", {"brightness": 200})])
    api.helper_store.seed(InputBooleanRecord(id="vacation_mode", name="Vacation Mode"))
    return api


class TestStaysInStepWithApi:
    """A new ``Api`` method, or a changed override, can't quietly behave differently on the fake."""

    def test_every_public_method_is_classified(self) -> None:
        classified = ANSWERED_READS.keys() | UNANSWERED_READS.keys() | WRITES.keys() | TRANSPORT_METHODS
        assert public_async_methods(Api) - LIFECYCLE_METHODS == classified
        assert public_async_methods(HelperClient) - LIFECYCLE_METHODS == HELPER_READS.keys() | HELPER_WRITES.keys()

    @pytest.mark.parametrize("name", ANSWERED_READS)
    async def test_answered_read_returns_seeded_data_and_records_nothing(self, name: str) -> None:
        api = make_seeded_api()
        api.notify_services = ["phone"]
        assert await getattr(api, name)(*ANSWERED_READS[name])
        assert api.calls == []

    @pytest.mark.parametrize("name", UNANSWERED_READS)
    async def test_unanswered_read_raises_instead_of_returning_made_up_data(self, name: str) -> None:
        api = make_seeded_api()
        with pytest.raises(NotImplementedError, match=r"FakeApi has no answer for .*mock the Api method"):
            await getattr(api, name)(*UNANSWERED_READS[name])

    @pytest.mark.parametrize("name", WRITES)
    async def test_write_is_answered_and_recorded(self, name: str) -> None:
        api = make_seeded_api()
        await getattr(api, name)(*WRITES[name])
        assert len(api.calls) == 1
        api.assert_called(name)

    @pytest.mark.parametrize("name", [*HELPER_READS, *HELPER_WRITES])
    async def test_helper_method_is_answered_and_only_writes_are_recorded(self, name: str) -> None:
        api = make_seeded_api()
        await getattr(api.helpers, name)(*(HELPER_READS | HELPER_WRITES)[name])
        assert len(api.calls) == (1 if name in HELPER_WRITES else 0)

    def test_assertion_names_are_the_apis_writes(self) -> None:
        """A write missing from the recorded names or the shortcut table couldn't be asserted on."""
        assert WRITES.keys() == API_WRITES | SHORTCUTS.keys()

    @pytest.mark.parametrize("name", OVERRIDDEN_METHODS)
    def test_override_keeps_the_signature(self, name: str) -> None:
        real, fake = getattr(Api, name), getattr(FakeApi, name)

        def shape(function: Callable[..., Any]) -> list[tuple[Any, ...]]:
            return [(p.name, p.kind, p.default) for p in inspect.signature(function).parameters.values()]

        def returns(function: Callable[..., Any]) -> str:
            # One module may quote an annotation, or import its names unqualified, where the other doesn't.
            annotation = inspect.formatannotation(inspect.signature(function).return_annotation).strip("'")
            return re.sub(r"\b(?:\w+\.)+", "", annotation)

        assert shape(fake) == shape(real)
        assert returns(fake) == returns(real)


class TestStateReads:
    async def test_missing_entity_raises_or_returns_none(self) -> None:
        api = make_fake_api()
        for read in (api.get_state, api.get_state_raw):
            with pytest.raises(EntityNotFoundError, match=r"AppTestHarness\.set_state"):
                await read("light.missing")
        assert await api.get_state_or_none("light.missing") is None
        assert await api.get_entity_or_none("light.missing", LightEntity) is None
        assert await api.entity_exists("light.missing") is False

    async def test_typed_reads_convert_the_seeded_state(self) -> None:
        api = make_seeded_api()
        assert (await api.get_state(LIGHT)).value is True
        entity = await api.get_entity(LIGHT, LightEntity)
        assert isinstance(entity, LightEntity)
        assert [state.entity_id for state in await api.get_states()] == [LIGHT]

    async def test_raw_reads_are_detached_from_the_seeded_state(self) -> None:
        api = make_seeded_api()
        seeded = await api.get_state_raw(LIGHT)
        for raw in (await api.get_state_raw(LIGHT), *await api.get_states_raw()):
            assert raw == seeded
            raw["attributes"]["brightness"] = 1
        assert await api.get_state_raw(LIGHT) == seeded

    async def test_typed_reads_are_detached_from_the_seeded_state(self) -> None:
        seeded = make_state_dict(LIGHT, "on", {"schedule": {"days": ["mon"]}})
        api = make_fake_api(states=[copy.deepcopy(seeded)])
        typed_states = [await api.get_state(LIGHT), *await api.get_states()]
        schedules = [state.attributes.extras["schedule"] for state in typed_states]
        schedules.append(await api.get_attribute(LIGHT, "schedule"))
        for schedule in schedules:
            assert schedule == {"days": ["mon"]}
            schedule["days"].append("tue")
        assert await api.get_state_raw(LIGHT) == seeded


class TestWriteReplies:
    async def test_service_call_returns_none_unless_a_response_is_asked_for(self) -> None:
        api = make_fake_api()
        assert await api.call_service("light", "turn_on") is None
        assert await api.call_service("light", "turn_on", wait_for_ack=True) is None

    async def test_set_state_returns_the_merged_state_stamped_now_and_stores_it(self) -> None:
        api = make_seeded_api()
        started = Instant.now()

        reply = await api.set_state(LIGHT, "off", {"color_mode": "xy"})

        assert (reply["entity_id"], reply["state"]) == (LIGHT, "off")
        assert reply["attributes"] == {"brightness": 200, "color_mode": "xy"}
        assert Instant.parse_iso(reply["last_updated"]) >= started.round("second", mode="floor")
        assert await api.get_state_raw(LIGHT) == reply

    async def test_set_state_keeps_last_changed_when_the_value_is_the_same(self) -> None:
        seeded = make_state_dict(LIGHT, "on", last_changed=START, last_updated=START)
        api = make_fake_api(states=[seeded])
        assert (await api.set_state(LIGHT, "on", {"brightness": 1}))["last_changed"] == START
        assert (await api.set_state(LIGHT, "off"))["last_changed"] != START

    async def test_set_state_creates_an_unseeded_entity_and_sends_text(self) -> None:
        reply = await make_fake_api().set_state("sensor.new", 21.5)
        assert (reply["state"], reply["attributes"]) == ("21.5", {})

    async def test_set_state_reply_holds_what_json_carries(self) -> None:
        at = Instant.from_utc(2026, 1, 1)
        reply = await make_fake_api().set_state("sensor.new", at, {"at": at, "rgb_color": (255, 0, 0)})
        assert reply["state"] == str(at)
        assert reply["attributes"] == {"at": str(at), "rgb_color": [255, 0, 0]}

    @pytest.mark.parametrize(
        "send",
        [
            lambda api: api.fire_event("my_event", {"at": Instant.now()}),
            lambda api: api.call_service("script", "run", ids={1, 2}),
            lambda api: api.call_service("script", "run", ids={1, 2}, wait_for_ack=True),
        ],
        ids=["fire_event", "call_service", "waited_call_service"],
    )
    async def test_data_json_cannot_encode_raises_as_the_real_transport_does(
        self, send: Callable[[FakeApi], Any]
    ) -> None:
        api = make_fake_api()
        with pytest.raises(TypeError, match="not JSON serializable"):
            await send(api)
        assert len(api.calls) == 1

    async def test_set_state_without_a_value_is_rejected_as_home_assistant_does(self) -> None:
        with pytest.raises(HttpRequestError, match="No state specified"):
            await make_fake_api().set_state("sensor.new", None)

    async def test_delete_entity_removes_the_seeded_state(self) -> None:
        api = make_seeded_api()
        await api.delete_entity(LIGHT)
        assert not await api.entity_exists(LIGHT)

    async def test_deleting_a_missing_entity_raises_and_is_still_recorded(self) -> None:
        api = make_fake_api()
        with pytest.raises(EntityNotFoundError):
            await api.delete_entity("sensor.missing")
        api.assert_called("delete_entity", entity_id="sensor.missing")

    @pytest.mark.parametrize(
        ("send", "named"),
        [
            (lambda api: api.ws_send_and_wait(type="config/area_registry/list"), "config/area_registry/list"),
            (lambda api: api.ws_send_and_wait(type="input_boolean/import"), "input_boolean/import"),
            (lambda api: api.ws_send_json(type="subscribe_events"), "subscribe_events"),
            (lambda api: api.rest_request("get", "/config"), "GET /config"),
            (lambda api: api.rest_request("PUT", f"states/{LIGHT}"), f"PUT states/{LIGHT}"),
        ],
    )
    async def test_unknown_request_error_names_the_request(self, send: Callable[[FakeApi], Any], named: str) -> None:
        with pytest.raises(NotImplementedError, match=re.escape(named)):
            await send(make_fake_api())


class TestMockedMethods:
    async def test_mock_replaces_a_method_for_callers_inside_api(self) -> None:
        """A mocked ``call_service`` receives the app's ``turn_on``, and the fake records nothing."""
        api = make_fake_api()
        api.call_service = AsyncMock()
        await api.turn_on(LIGHT)
        api.call_service.assert_awaited_once_with(domain="light", service="turn_on", target={"entity_id": LIGHT})
        assert api.calls == []


class TestClearCalls:
    async def test_forgets_calls_and_keeps_what_the_test_arranged(self) -> None:
        api = make_seeded_api()
        api.notify_services = ["phone"]
        api.set_outcome("turn_on", [None, CommandNotSentError("down")])
        await api.turn_on(LIGHT)

        api.clear_calls()

        assert api.calls == []
        assert await api.get_notify_services() == ["phone"]
        assert [helper.id for helper in await api.helpers.list("input_boolean")] == ["vacation_mode"]
        assert await api.entity_exists(LIGHT)
        # The first entry was used up before the clear, so the second is next.
        with pytest.raises(CommandNotSentError):
            await api.turn_on(LIGHT)
        assert len(api.calls) == 1

    async def test_leaves_a_saved_calls_list_alone(self) -> None:
        api = make_fake_api()
        await api.turn_on(LIGHT)
        saved = api.calls
        api.clear_calls()
        assert [type(call) for call in saved] == [ApiCall]


async def test_get_notify_services_returns_the_seeded_names_sorted() -> None:
    api = make_fake_api()
    api.notify_services = ["phone", "alexa"]
    assert await api.get_notify_services() == ["alexa", "phone"]
