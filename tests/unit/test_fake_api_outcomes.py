"""``FakeApi.set_outcome``: which calls an outcome applies to, what the app sees, and which outcomes are refused."""

import asyncio
import functools
import logging
import sys
from collections.abc import Callable
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from whenever import Instant

from hassette.exceptions import (
    CommandNotSentError,
    CommandRejectedError,
    HttpRequestError,
    OutcomeUnknownError,
    ResponseLostError,
    ResponseTimeoutError,
)
from hassette.models.helpers import CreateInputBooleanParams, InputBooleanRecord, UpdateInputBooleanParams
from hassette.models.services import ServiceResponse
from hassette.testing import ApiCall, FakeApi, make_state_dict
from tests.support.factories import make_fake_api

needs_deferred_hints = pytest.mark.skipif(
    sys.version_info < (3, 14), reason="earlier versions reject the hint when defining the function"
)

LIGHT = "light.kitchen"
DOWN = CommandNotSentError("down")


def make_seeded_api() -> FakeApi:
    """A FakeApi holding a light and an ``input_boolean`` helper."""
    api = make_fake_api(states=[make_state_dict(LIGHT, "on")])
    api.helper_store.seed(InputBooleanRecord(id="away", name="Away"))
    return api


def function_from(source: str) -> Any:
    """The function ``check`` that ``source`` defines.

    Compiled from text, so linters don't reject the missing name a ``TYPE_CHECKING`` import leaves behind.
    """
    namespace: dict[str, Any] = {}
    exec(source, namespace)
    return namespace["check"]


def reported(api: FakeApi) -> Any:
    """The mock root's ``report_failure``, through which an error fails an ``AppTestHarness`` block at exit."""
    return api.hassette.report_failure


async def get_events(api: FakeApi) -> dict[str, Any]:
    """The response data of a ``calendar.get_events`` call."""
    return (await api.call_service("calendar", "get_events", return_response=True)).response


class TestWhichCalls:
    async def test_covers_only_calls_that_match_the_arguments(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_off", DOWN, entity_id="light.porch")
        await api.turn_off(LIGHT)
        await api.turn_on("light.porch")
        with pytest.raises(CommandNotSentError):
            await api.turn_off("light.porch")
        api.assert_call_count("turn_off", 2)

    async def test_a_shortcut_covers_the_same_call_made_through_call_service(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_off", DOWN)
        with pytest.raises(CommandNotSentError):
            await api.call_service("light", "turn_off", target={"entity_id": LIGHT})

    async def test_call_service_covers_the_shortcuts_but_no_other_write(self) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", DOWN)
        with pytest.raises(CommandNotSentError):
            await api.notify("hello", "phone")
        await api.fire_event("my_event")

    async def test_any_service_field_can_narrow_it(self) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", DOWN, method="fast", outcome="open")
        await api.call_service("cover", "move", method="slow", outcome="open")
        with pytest.raises(CommandNotSentError):
            await api.call_service("cover", "move", method="fast", outcome="open")

    async def test_every_matching_call_gets_a_single_outcome(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", DOWN)
        for _ in range(3):
            with pytest.raises(CommandNotSentError):
                await api.turn_on(LIGHT)

    async def test_a_list_is_used_up_and_then_stops_applying(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", [None, DOWN], entity_id=LIGHT)
        await api.turn_on(LIGHT)
        await api.turn_on("light.porch")
        with pytest.raises(CommandNotSentError):
            await api.turn_on(LIGHT)
        await api.turn_on(LIGHT)

    async def test_the_next_newest_outcome_applies_after_a_list(self) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", {"events": ["general"]})
        api.set_outcome("call_service", [{"events": ["first"]}])
        assert await get_events(api) == {"events": ["first"]}
        assert await get_events(api) == {"events": ["general"]}

    async def test_the_newest_match_wins_and_none_is_the_normal_answer(self) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", DOWN)
        api.set_outcome("turn_on", None, entity_id=LIGHT)
        await api.turn_on(LIGHT)
        with pytest.raises(CommandNotSentError):
            await api.turn_on("light.porch")
        api.set_outcome("call_service", None)
        await api.turn_on("light.porch")

    async def test_a_list_entry_is_used_up_by_a_write_that_fails_before_it_is_sent(self) -> None:
        api = make_seeded_api()
        api.set_outcome("update_input_boolean", [DOWN])
        with pytest.raises(CommandRejectedError, match="not found"):
            await api.helpers.update("missing", UpdateInputBooleanParams(initial=True))
        await api.helpers.update("away", UpdateInputBooleanParams(initial=True))


class TestWhenItApplies:
    @pytest.mark.parametrize(
        ("method", "send"),
        [
            ("set_state", lambda api: api.set_state(LIGHT, "off")),
            ("delete_entity", lambda api: api.delete_entity(LIGHT)),
            ("create_input_boolean", lambda api: api.helpers.create(CreateInputBooleanParams(name="Guests"))),
            ("update_input_boolean", lambda api: api.helpers.update("away", UpdateInputBooleanParams(initial=True))),
            ("delete_input_boolean", lambda api: api.helpers.delete("input_boolean", "away")),
        ],
    )
    async def test_a_failed_write_is_recorded_and_changes_nothing(
        self, method: str, send: Callable[[FakeApi], Any]
    ) -> None:
        api = make_seeded_api()
        states, helpers = await api.get_states_raw(), await api.helpers.list("input_boolean")
        api.set_outcome(method, ResponseTimeoutError("no answer"))

        # Not CommandNotSentError, which is how the error would arrive if the read before the write had raised it.
        with pytest.raises(ResponseTimeoutError):
            await send(api)

        api.assert_called(method)
        assert await api.get_states_raw() == states
        assert await api.helpers.list("input_boolean") == helpers

    async def test_fire_event_can_fail(self) -> None:
        api = make_seeded_api()
        api.set_outcome("fire_event", DOWN, event_type="my_event")
        with pytest.raises(CommandNotSentError):
            await api.fire_event("my_event")

    async def test_a_helper_rejection_arrives_rewrapped_with_its_code(self) -> None:
        api = make_seeded_api()
        api.set_outcome("create_input_boolean", CommandRejectedError("no", code="home_assistant_error"))
        with pytest.raises(CommandRejectedError, match=r"input_boolean/create failed .*: no") as caught:
            await api.helpers.create(CreateInputBooleanParams(name="Guests"))
        assert caught.value.code == "home_assistant_error"

    async def test_concurrent_writes_each_get_their_own_outcome(self) -> None:
        api = make_seeded_api()
        api.set_outcome("set_state", HttpRequestError(500, "boom", method="POST", url="states/x"), entity_id="sensor.b")
        results = await asyncio.gather(
            *(api.set_state(entity_id, "1") for entity_id in ("sensor.a", "sensor.b", "sensor.c")),
            return_exceptions=True,
        )
        assert [isinstance(result, HttpRequestError) for result in results] == [False, True, False]


class TestFunctions:
    async def test_receives_the_recorded_call_at_the_moment_it_is_made(self) -> None:
        api = make_seeded_api()
        seen: list[tuple[ApiCall, int]] = []
        api.set_outcome("turn_on", lambda call: seen.append((call, len(api.calls))))
        await api.turn_on(LIGHT)
        assert seen == [(api.calls[0], 1)]

    async def test_an_async_function_can_return_data_or_raise(self) -> None:
        api = make_seeded_api()

        async def answer(call: ApiCall) -> dict[str, Any]:
            if call.kwargs.get("days") == 7:
                raise DOWN
            return {"events": []}

        api.set_outcome("call_service", answer)
        assert await get_events(api) == {"events": []}
        with pytest.raises(CommandNotSentError):
            await api.call_service("calendar", "get_events", return_response=True, days=7)

    async def test_an_async_mock_works_as_the_function(self) -> None:
        api = make_seeded_api()
        watcher = AsyncMock(return_value=None)
        api.set_outcome("turn_on", watcher)
        await api.turn_on(LIGHT)
        watcher.assert_awaited_once_with(api.calls[0])

    async def test_a_decorator_that_supplies_an_argument_is_accepted(self) -> None:
        api = make_seeded_api()
        seen: list[tuple[ApiCall, str]] = []

        def watch(call: ApiCall, label: str) -> None:
            seen.append((call, label))

        @functools.wraps(watch)
        def with_label(call: ApiCall) -> None:
            watch(call, "porch")

        api.set_outcome("turn_on", with_label)
        await api.turn_on(LIGHT)
        assert seen == [(api.calls[0], "porch")]

    @needs_deferred_hints
    async def test_a_type_hint_that_does_not_exist_at_runtime_is_accepted(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", function_from("def check(call: OnlyForTypeCheckers): raise RuntimeError('ran')"))
        with pytest.raises(RuntimeError, match="ran"):
            await api.turn_on(LIGHT)

    @needs_deferred_hints
    def test_a_type_hint_that_does_not_exist_at_runtime_does_not_hide_an_extra_argument(self) -> None:
        with pytest.raises(TypeError, match="called with one argument"):
            make_seeded_api().set_outcome(
                "turn_on", function_from("def check(call: OnlyForTypeCheckers, required): pass")
            )

    async def test_a_write_it_makes_does_not_get_the_outer_outcome(self) -> None:
        api = make_seeded_api()

        async def write_another(_call: ApiCall) -> None:
            await api.set_state("sensor.log", "written")

        api.set_outcome("fire_event", write_another)
        await api.fire_event("my_event")
        assert [call.method for call in api.calls] == ["fire_event", "set_state"]
        assert (await api.get_state_raw("sensor.log"))["state"] == "written"

    @pytest.mark.parametrize(
        ("result", "fix"),
        [
            (ServiceResponse.model_construct(response={}), r"\.response instead"),
            (MagicMock(), r"AsyncMock\(return_value=None\)"),
            (True, "got bool"),
            ({"at": Instant.now()}, "JSON"),
        ],
    )
    async def test_an_unusable_result_raises_and_is_reported(self, result: Any, fix: str) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", AsyncMock(return_value=result))
        with pytest.raises(TypeError, match=fix) as caught:
            await api.turn_on(LIGHT)
        reported(api).assert_called_once_with(api, caught.value)

    async def test_a_mapping_for_a_write_without_a_response_raises(self) -> None:
        api = make_seeded_api()
        api.set_outcome("fire_event", lambda _call: {})
        with pytest.raises(TypeError, match="'fire_event', which returns no service data"):
            await api.fire_event("my_event")

    async def test_a_type_error_of_its_own_is_not_reported(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", AsyncMock(side_effect=TypeError("mine")))
        with pytest.raises(TypeError, match="mine"):
            await api.turn_on(LIGHT)
        reported(api).assert_not_called()


class TestResponses:
    async def test_the_app_gets_its_own_copy_each_time(self) -> None:
        api = make_seeded_api()
        data = {"events": [{"summary": "Dentist"}]}
        api.set_outcome("call_service", MappingProxyType(data))
        (await get_events(api))["events"].clear()
        assert await get_events(api) == {"events": [{"summary": "Dentist"}]}

    @pytest.mark.parametrize("asked", [{}, {"wait_for_ack": True}])
    async def test_a_call_that_did_not_ask_gets_none(self, asked: dict[str, Any]) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", {"events": []})
        assert await api.call_service("calendar", "get_events", **asked) is None

    @pytest.mark.parametrize("outcome", ["unset", None, [None], lambda _call: None])
    async def test_asking_for_data_nobody_supplied_raises_and_is_reported(self, outcome: Any) -> None:
        api = make_seeded_api()
        if outcome != "unset":
            api.set_outcome("call_service", outcome)
        with pytest.raises(NotImplementedError, match=r'set_outcome\("call_service", .*service="get_events"') as caught:
            await get_events(api)
        api.assert_called("call_service", service="get_events")
        reported(api).assert_called_once_with(api, caught.value)

    async def test_empty_data_is_an_answer(self) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", {}, service="get_events")
        assert await get_events(api) == {}


class TestCallsNobodyWaitsFor:
    @pytest.mark.parametrize(
        "error",
        [
            CommandRejectedError("no such light", code="not_found"),
            ResponseTimeoutError("late"),
            ResponseLostError("gone"),
            OutcomeUnknownError("unknown"),
        ],
    )
    @pytest.mark.parametrize("supply", [lambda e: e, lambda e: [e], lambda e: AsyncMock(side_effect=e)])
    async def test_an_error_from_the_reply_is_only_logged(
        self, error: Exception, supply: Callable[[Exception], Any], caplog: pytest.LogCaptureFixture
    ) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", supply(error))
        with caplog.at_level(logging.WARNING):
            await api.turn_on(LIGHT)
        [message] = [record.getMessage() for record in caplog.records if "wait_for_ack=True" in record.getMessage()]
        assert "light.turn_on" in message
        assert type(error).__name__ in message

    @pytest.mark.parametrize("error", [CommandRejectedError("no"), ResponseTimeoutError("late")])
    async def test_a_call_that_waits_raises_it(self, error: Exception) -> None:
        api = make_seeded_api()
        api.set_outcome("call_service", error)
        with pytest.raises(type(error)):
            await api.call_service("light", "turn_on", wait_for_ack=True)

    @pytest.mark.parametrize("error", [DOWN, RuntimeError("other")])
    async def test_any_other_error_is_raised(self, error: Exception) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", error)
        with pytest.raises(type(error)):
            await api.turn_on(LIGHT)


class TestRefusedOutcomes:
    @pytest.mark.parametrize("read", ["get_history", "get_state", "render_template"])
    def test_a_read_points_to_a_mock(self, read: str) -> None:
        with pytest.raises(ValueError, match=rf"harness\.api\.{read} = AsyncMock"):
            make_fake_api().set_outcome(read, [])

    @pytest.mark.parametrize(
        ("method", "kwargs", "hint"),
        [
            ("turn_onto", {}, "turn_on"),
            ("set_state", {"entity": LIGHT}, "entity_id"),
            ("turn_on", {"service": "toggle"}, "leave service out"),
            ("turn_on", {"entity_id": "light.*"}, "glob"),
        ],
    )
    def test_a_name_that_never_matches(self, method: str, kwargs: dict[str, Any], hint: str) -> None:
        with pytest.raises(ValueError, match=hint):
            make_fake_api().set_outcome(method, None, **kwargs)

    @pytest.mark.parametrize("method", ["turn_on", "notify", "set_state", "create_input_boolean"])
    @pytest.mark.parametrize("outcome", [{}, [None, {}]])
    def test_a_mapping_for_anything_but_call_service(self, method: str, outcome: Any) -> None:
        with pytest.raises(TypeError, match="returns no service data"):
            make_fake_api().set_outcome(method, outcome)

    @pytest.mark.parametrize(
        ("outcome", "hint"),
        [
            (CommandRejectedError, "Pass an instance"),
            (HttpRequestError, "Pass an instance"),
            (ServiceResponse.model_construct(response={}), r"\.response instead"),
            (ServiceResponse, "must be an exception"),
            ("down", "got str"),
            ((None, DOWN), "got tuple"),
            ([[DOWN]], "got list"),
            ({"at": Instant.now()}, "JSON"),
            (lambda: None, "one argument, the recorded ApiCall"),
            (lambda _domain, _service, **_kwargs: None, "one argument, the recorded ApiCall"),
        ],
    )
    def test_a_value_no_call_can_use(self, outcome: Any, hint: str) -> None:
        with pytest.raises(TypeError, match=hint):
            make_fake_api().set_outcome("call_service", outcome)

    async def test_an_exception_class_that_needs_no_arguments_works(self) -> None:
        api = make_seeded_api()
        api.set_outcome("turn_on", CommandNotSentError)
        with pytest.raises(CommandNotSentError):
            await api.turn_on(LIGHT)
