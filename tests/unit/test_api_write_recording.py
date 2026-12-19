"""Each named Api write records one row at send and resolves it by one owner (spec 149 D1, D3, D4, D8).

The transport is mocked at the root's ``api_service.ws_conn`` (WebSocket) or ``rest_request`` (REST), and the
recorder's repository is a mock, so these tests pin what each write records and which outcome each failure
maps to, not the SQL.
"""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from pydantic import SecretStr

from hassette.api import Api
from hassette.api.helpers import HelperClient
from hassette.api.writes import ApiWrite, RestRequest, WsRequest
from hassette.context import CURRENT_EXECUTION_ID
from hassette.core.api_write_recorder import API_WRITE_DATA_MAX_CHARS, ApiWriteRecorder, ApiWriteRow
from hassette.core.pipeline_counters import PipelineCounter, PipelineCounters
from hassette.exceptions import (
    CommandNotSentError,
    CommandRejectedError,
    EntityNotFoundError,
    HttpRequestError,
    OutcomeUnknownError,
    ResponseLostError,
    ResponseTimeoutError,
    WriteQueueUnavailableError,
)
from hassette.models.entities import LightEntity
from hassette.models.helpers import CreateInputBooleanParams, UpdateInputBooleanParams
from hassette.task_bucket.task_bucket import TaskBucket
from hassette.testing import make_light_state_dict, make_state_dict
from tests.support.factories import make_app, make_sync_executor
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.conftest import api_state_proxy, json_response, make_api, rest_by_method

if TYPE_CHECKING:
    from hassette.events import HassStateDict

APP_KEY = "porch"
INSTANCE = "main"


@pytest.fixture(autouse=True)
def _drain(drain_forgotten_await_handles: None) -> None:
    """Drain dropped handles after each test (shared fixture in tests/unit/conftest.py)."""


class Recorded:
    """An app-owned Api whose recorder's repository and transport are mocks, plus what it recorded."""

    def __init__(self) -> None:
        self.api = make_api()
        hassette: Any = self.api.hassette
        hassette.pipeline_counters = PipelineCounters()
        hassette.config.lifecycle.command_executor_capacity_warn_rate_limit_seconds = 30.0
        hassette.try_session_id.return_value = 7
        hassette.database_service.enqueue = MagicMock(return_value=True)
        self.repository = MagicMock()
        """The recorder's repository, kept as a mock-typed reference for assertions."""
        # ApiWriteRecorder.repository builds a fresh repository per access, so a per-call subclass pins
        # one double for this recorder only (as executor_with_repository_double() does for the executor).
        repository = self.repository
        recorder_cls = type(
            "_TestApiWriteRecorder", (ApiWriteRecorder,), {"repository": property(lambda _s: repository)}
        )
        self.recorder = recorder_cls(hassette)
        hassette.api_write_recorder = self.recorder
        self.api.record_writes_for(APP_KEY, INSTANCE)
        # Use the real transport methods, over a mocked connection.
        del self.api.ws_send_and_wait
        del self.api.ws_send_json
        self.ws = MagicMock()
        self.ws.is_connected = True
        self.ws.send_and_wait = AsyncMock(return_value={"context": {"id": "ctx-1"}})
        self.ws.send_json = AsyncMock()
        self.ws.send_fire_and_forget = AsyncMock()
        hassette.api_service.ws_conn = self.ws

    @property
    def rows(self) -> list[ApiWriteRow]:
        return [c.args[0] for c in self.repository.insert_api_write.call_args_list]

    @property
    def row(self) -> ApiWriteRow:
        (row,) = self.rows
        return row

    @property
    def outcomes(self) -> list[dict[str, Any]]:
        return [c.kwargs for c in self.repository.update_api_write_outcome.call_args_list]


@pytest.fixture
def rec() -> Recorded:
    return Recorded()


class TestWhatEachWriteRecords:
    async def test_call_service_normalizes_target_and_keeps_secrets_masked(self, rec: Recorded) -> None:
        await rec.api.call_service(
            "lock",
            "unlock",
            target={"entity_id": "lock.front"},
            area_id="porch",
            code=SecretStr("1234"),
        )

        row = rec.row
        assert (row.kind, row.operation) == ("call_service", "lock.unlock")
        assert row.target == {"entity_id": ["lock.front"], "area_id": ["porch"]}
        assert row.data == '{"code":"**********"}'
        assert (row.app_key, row.instance_name, row.session_id) == (APP_KEY, INSTANCE, 7)

    async def test_entity_id_in_service_data_lands_in_target(self, rec: Recorded) -> None:
        await rec.api.call_service("light", "turn_on", entity_id="light.a, Light.B", brightness=10)

        assert rec.row.target == {"entity_id": ["light.a", "light.b"]}
        assert rec.row.data == '{"brightness":10}'

    async def test_target_replaces_the_same_key_in_service_data(self, rec: Recorded) -> None:
        await rec.api.call_service("light", "turn_on", target={"entity_id": "light.a"}, entity_id="light.z")

        assert rec.row.target == {"entity_id": ["light.a"]}
        assert rec.row.data is None

    async def test_turn_on_records_once_as_call_service(self, rec: Recorded) -> None:
        await rec.api.turn_on("light.kitchen")

        assert (rec.row.kind, rec.row.operation, rec.row.target) == (
            "call_service",
            "light.turn_on",
            {"entity_id": ["light.kitchen"]},
        )

    async def test_fire_event_records_event_type_and_data(self, rec: Recorded) -> None:
        await rec.api.fire_event("doorbell", {"who": "mail"})

        assert (rec.row.kind, rec.row.operation, rec.row.target, rec.row.data) == (
            "fire_event",
            "doorbell",
            None,
            '{"who":"mail"}',
        )

    async def test_fire_event_keeps_secrets_masked(self, rec: Recorded) -> None:
        await rec.api.fire_event("keypad", {"pin": SecretStr("1234"), "codes": [SecretStr("5678")]})

        assert rec.row.data == '{"pin":"**********","codes":["**********"]}'

    async def test_helper_writes(self, rec: Recorded) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.return_value = {"id": "away", "name": "Away"}
        await rec.api.helpers.create(CreateInputBooleanParams(name="Away"))
        # update reads the stored item with input_boolean/list first; reads record nothing.
        rec.ws.send_and_wait.side_effect = lambda **kw: (
            [{"id": "away", "name": "Away"}] if kw["type"].endswith("/list") else {"id": "away", "name": "Gone"}
        )
        await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))
        rec.ws.send_and_wait.side_effect = None
        rec.ws.send_and_wait.return_value = None
        await rec.api.helpers.delete("input_boolean", "away")

        assert [(r.kind, r.operation, r.target, r.data) for r in rec.rows] == [
            ("helper_create", "input_boolean", None, '{"name":"Away"}'),
            ("helper_update", "input_boolean", {"helper_id": ["away"]}, '{"name":"Gone"}'),
            ("helper_delete", "input_boolean", {"helper_id": ["away"]}, None),
        ]

    async def test_helper_update_of_an_unknown_id_is_not_sent(self, rec: Recorded) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.return_value = []

        with pytest.raises(CommandRejectedError):
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert [(r.kind, o["outcome"]) for r, o in zip(rec.rows, rec.outcomes, strict=True)] == [
            ("helper_update", "not_sent")
        ]

    async def test_helper_update_whose_stored_read_fails_is_not_sent(self, rec: Recorded) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.side_effect = CommandNotSentError("down")

        with pytest.raises(CommandNotSentError):
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert [(r.kind, o["outcome"]) for r, o in zip(rec.rows, rec.outcomes, strict=True)] == [
            ("helper_update", "not_sent")
        ]

    @pytest.mark.parametrize("read_exc", [ResponseLostError("lost"), ResponseTimeoutError("slow")])
    async def test_helper_update_whose_stored_read_has_no_answer_is_not_sent(
        self, rec: Recorded, read_exc: BaseException
    ) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.side_effect = read_exc

        with pytest.raises(CommandNotSentError) as exc_info:
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert exc_info.value.__cause__ is read_exc
        assert [(r.kind, o["outcome"]) for r, o in zip(rec.rows, rec.outcomes, strict=True)] == [
            ("helper_update", "not_sent")
        ]

    @pytest.mark.parametrize("read_exc", [CommandRejectedError("nope", code="denied"), asyncio.CancelledError()])
    async def test_helper_update_read_failure_that_is_not_unknown_passes_through(
        self, rec: Recorded, read_exc: BaseException
    ) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.side_effect = read_exc

        with pytest.raises(type(read_exc)) as exc_info:
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert getattr(exc_info.value, "code", None) == getattr(read_exc, "code", None)
        assert [o["outcome"] for o in rec.outcomes] == ["not_sent"]

    @pytest.mark.parametrize("send_exc", [ResponseLostError("lost"), ResponseTimeoutError("slow")])
    async def test_helper_update_sent_without_an_answer_raises_unchanged(
        self, rec: Recorded, send_exc: OutcomeUnknownError
    ) -> None:
        """Only the read before the write becomes CommandNotSentError; the sent update's own error stays as is."""
        attach_helper_client(rec)

        rec.ws.send_and_wait.side_effect = answer_after_list([{"id": "away", "name": "Away"}], send_exc)

        with pytest.raises(type(send_exc)) as exc_info:
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert exc_info.value is send_exc
        assert rec.outcomes == []  # sent: the pending-reply entry owns the row

    async def test_helper_update_not_found_message_names_the_helper(self, rec: Recorded) -> None:
        attach_helper_client(rec)
        rec.ws.send_and_wait.return_value = []

        with pytest.raises(CommandRejectedError) as exc_info:
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert str(exc_info.value) == "input_boolean helper 'away' not found"
        assert exc_info.value.code == "not_found"
        assert exc_info.value.__cause__ is None

    async def test_helper_update_rejection_names_the_merged_fields_without_values(self, rec: Recorded) -> None:
        attach_helper_client(rec)
        rejection = CommandRejectedError("bad value", code="invalid_format")

        stored = [{"id": "away", "name": "Away", "icon": "mdi:secret-icon"}]
        rec.ws.send_and_wait.side_effect = answer_after_list(stored, rejection)

        with pytest.raises(CommandRejectedError) as exc_info:
            await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))

        assert str(exc_info.value) == (
            "input_boolean/update failed (fields: ['icon', 'input_boolean_id', 'name']): bad value"
        )
        assert exc_info.value.code == "invalid_format"
        assert exc_info.value.__cause__ is rejection

    async def test_data_is_cut_at_the_limit(self, rec: Recorded) -> None:
        await rec.api.fire_event("big", {"text": "x" * (API_WRITE_DATA_MAX_CHARS * 2)})

        assert rec.row.data is not None
        assert len(rec.row.data) == API_WRITE_DATA_MAX_CHARS
        assert rec.row.data.endswith("…")

    async def test_execution_id_is_captured_at_send(self, rec: Recorded) -> None:
        token = CURRENT_EXECUTION_ID.set("exec-1")
        try:
            await rec.api.fire_event("doorbell")
        finally:
            CURRENT_EXECUTION_ID.reset(token)

        assert rec.row.execution_id == "exec-1"

    async def test_execution_id_reaches_a_write_scheduled_through_run_sync_from_a_worker(self, rec: Recorded) -> None:
        """The sync facade's hop: worker thread -> ``TaskBucket.run_sync`` -> write on the loop."""
        executor = make_sync_executor()
        bucket = TaskBucket(make_mock_hassette(), sync_executor=executor)
        bucket.hassette.config.lifecycle.run_sync_timeout_seconds = 5

        def sync_handler() -> None:
            bucket.run_sync(rec.api.fire_event("doorbell"))

        token = CURRENT_EXECUTION_ID.set("exec-sync")
        try:
            await bucket.run_in_thread(sync_handler)
        finally:
            CURRENT_EXECUTION_ID.reset(token)
            executor.shutdown_pool(timeout=5)

        assert rec.row.execution_id == "exec-sync"

    async def test_unowned_api_records_nothing(self, rec: Recorded) -> None:
        rec.api._write_owner = None

        await rec.api.fire_event("doorbell")

        rec.repository.insert_api_write.assert_not_called()
        assert rec.ws.send_and_wait.await_args is not None
        assert rec.ws.send_and_wait.await_args.kwargs["on_resolve"] is None

    async def test_unowned_api_sends_every_write_and_returns_as_usual(self, rec: Recorded) -> None:
        rec.api._write_owner = None
        attach_helper_client(rec)
        state_body = {"state": "on", "context": {"id": "ctx-5"}}
        post_resp = AsyncMock()
        post_resp.json = AsyncMock(return_value=state_body)
        rec.api.rest_request = rest_by_method(
            get=EntityNotFoundError("new"), post=post_resp, delete=MagicMock(status=204)
        )

        def answer_write(**kw: Any) -> Any:
            if kw["type"].startswith("input_boolean/"):
                return {"id": "away", "name": "Away"}
            return {"context": {"id": "ctx-1"}, "response": {}}

        rec.ws.send_and_wait.side_effect = answer_after_list([{"id": "away", "name": "Away"}], answer_write)

        assert await rec.api.call_service("light", "turn_on") is None
        rec.ws.send_json.assert_awaited_once()  # untracked: nothing waits on the reply
        rec.ws.send_fire_and_forget.assert_not_awaited()
        assert await rec.api.call_service("counter", "increment", wait_for_ack=True) is None
        assert (await rec.api.call_service("script", "x", return_response=True)) is not None
        assert await rec.api.fire_event("doorbell") == {"context": {"id": "ctx-1"}, "response": {}}
        assert await rec.api.set_state("sensor.x", "on") == state_body
        assert await rec.api.delete_entity("sensor.x") is None
        assert (await rec.api.helpers.create(CreateInputBooleanParams(name="Away"))).id == "away"
        assert (await rec.api.helpers.update("away", UpdateInputBooleanParams(name="Gone"))).id == "away"
        await rec.api.helpers.delete("input_boolean", "away")

        rec.repository.insert_api_write.assert_not_called()
        assert all(c.kwargs["on_resolve"] is None for c in rec.ws.send_and_wait.await_args_list)

    async def test_entity_fetched_by_the_app_records_its_actions(self, rec: Recorded) -> None:
        """An entity's actions go through the Api that fetched it, so they're the app's recorded writes."""
        rec.api.get_state_raw = AsyncMock(return_value=make_light_state_dict("light.porch"))
        light = await rec.api.get_entity("light.porch", LightEntity)

        await light.turn_on()

        assert light.api is rec.api
        assert (rec.row.app_key, rec.row.kind, rec.row.operation) == (APP_KEY, "call_service", "light.turn_on")
        assert rec.row.target == {"entity_id": ["light.porch"]}
        rec.ws.send_fire_and_forget.assert_awaited_once()

    async def test_insert_is_enqueued_before_the_send(self, rec: Recorded) -> None:
        """FIFO order on the write queue then puts the insert ahead of any update the reply causes."""
        order: list[str] = []
        rec.repository.insert_api_write.side_effect = lambda _row: order.append("insert")
        rec.ws.send_and_wait.side_effect = lambda **_: order.append("send")

        await rec.api.fire_event("doorbell")

        assert order == ["insert", "send"]


class TestWebSocketOwnership:
    async def test_fire_and_forget_call_hands_its_record_to_the_transport(self, rec: Recorded) -> None:
        await rec.api.call_service("light", "turn_on", target={"entity_id": "light.a"})

        rec.ws.send_json.assert_not_awaited()
        assert rec.ws.send_fire_and_forget.await_args is not None
        on_resolve = rec.ws.send_fire_and_forget.await_args.args[0]
        assert on_resolve.__self__.fire_and_forget is True  # a rejection is logged, since nobody waits
        assert rec.outcomes == []  # the caller writes nothing; the entry resolves it later
        on_resolve("success", context_id="ctx-9")
        assert rec.outcomes == [
            {
                "outcome": "success",
                "context_id": "ctx-9",
                "error_code": None,
                "error_message": None,
                "resolved_ts": rec.outcomes[0]["resolved_ts"],
            }
        ]

    @pytest.mark.parametrize("wait", [{"wait_for_ack": True}, {"return_response": True}])
    async def test_awaited_call_hands_its_record_to_the_transport(self, rec: Recorded, wait: dict) -> None:
        rec.ws.send_and_wait.return_value = {"context": {"id": "ctx-1"}, "response": {}}

        await rec.api.call_service("script", "turn_on", **wait)

        assert rec.ws.send_and_wait.await_args is not None
        assert rec.ws.send_and_wait.await_args.kwargs["retry_on_timeout"] is False
        assert rec.ws.send_and_wait.await_args.kwargs["on_resolve"].__self__.fire_and_forget is False
        assert rec.outcomes == []

    @pytest.mark.parametrize(
        "exc",
        [
            CommandRejectedError("nope", code="not_found"),
            ResponseTimeoutError("slow"),
            ResponseLostError("gone"),
            asyncio.CancelledError(),
        ],
        ids=["rejected", "timeout", "lost", "cancelled"],
    )
    async def test_caller_writes_nothing_once_sent(self, rec: Recorded, exc: BaseException) -> None:
        rec.ws.send_and_wait.side_effect = exc

        with pytest.raises(type(exc)):
            await rec.api.fire_event("doorbell")

        assert rec.outcomes == []

    async def test_a_failed_send_is_the_transports_to_record(self, rec: Recorded) -> None:
        """Once the write reaches the transport, its entry owns the record, including not_sent (websocket_io)."""
        rec.ws.send_and_wait.side_effect = CommandNotSentError("down")

        with pytest.raises(CommandNotSentError):
            await rec.api.fire_event("doorbell")

        assert rec.ws.send_and_wait.await_args is not None
        assert rec.ws.send_and_wait.await_args.kwargs["on_resolve"] is not None
        assert rec.outcomes == []

    async def test_disconnected_api_records_not_sent_for_fire_and_forget(self, rec: Recorded) -> None:
        rec.ws.is_connected = False

        with pytest.raises(CommandNotSentError):
            await rec.api.call_service("light", "turn_on")

        assert [o["outcome"] for o in rec.outcomes] == ["not_sent"]
        rec.ws.send_fire_and_forget.assert_not_awaited()


def attach_helper_client(rec: Recorded) -> None:
    """Give ``rec.api`` a ``HelperClient``, bypassing Resource wiring: only ``_api`` and ``logger`` are read."""
    helpers = HelperClient.__new__(HelperClient)
    helpers._api = rec.api
    helpers.logger = rec.api.logger
    rec.api.helpers = helpers


def answer_after_list(stored: list[dict[str, Any]], then: BaseException | Callable[..., Any]) -> Callable[..., Any]:
    """A ``send_and_wait`` side effect: a helper ``<domain>/list`` read returns ``stored``; any other command
    raises ``then`` if it is an exception, else returns ``then(**payload)``.
    """

    def answer(**kw: Any) -> Any:
        if kw["type"].endswith("/list"):
            return stored
        if isinstance(then, BaseException):
            raise then
        return then(**kw)

    return answer


def begin_light_write(rec: Recorded, *, fire_and_forget: bool) -> Any:
    """Begin a ``light.turn_on`` write under execution ``exec-7``, straight on the recorder."""
    token = CURRENT_EXECUTION_ID.set("exec-7")
    try:
        return rec.recorder.begin(
            api_logger=rec.api.logger,
            app_key=APP_KEY,
            instance_name=INSTANCE,
            kind="call_service",
            operation="light.turn_on",
            target={"entity_id": ["light.secret_room"]},
            data=None,
            fire_and_forget=fire_and_forget,
        )
    finally:
        CURRENT_EXECUTION_ID.reset(token)


class TestRejectedCallWarning:
    async def test_fire_and_forget_rejection_warns_under_its_execution(self, rec: Recorded) -> None:
        seen: list[str | None] = []
        rec.api.logger = MagicMock()
        rec.api.logger.warning.side_effect = lambda *_a, **_k: seen.append(CURRENT_EXECUTION_ID.get())
        handle = begin_light_write(rec, fire_and_forget=True)

        handle.resolve("rejected", error_code="not_found", error_message="no such service")

        assert seen == ["exec-7"]
        assert CURRENT_EXECUTION_ID.get() is None
        rendered = rec.api.logger.warning.call_args.args[0] % rec.api.logger.warning.call_args.args[1:]
        assert "light.turn_on" in rendered
        assert "not_found" in rendered
        assert "exec-7" in rendered
        assert handle.write_id in rendered
        assert "secret_room" not in rendered

    async def test_awaited_rejection_does_not_warn(self, rec: Recorded) -> None:
        rec.api.logger = MagicMock()
        handle = begin_light_write(rec, fire_and_forget=False)

        handle.resolve("rejected", error_code="not_found", error_message="x")

        rec.api.logger.warning.assert_not_called()


class TestResolveOnce:
    async def test_send_failing_after_the_connection_dropped_keeps_connection_lost(self, rec: Recorded) -> None:
        """The connection drops while the frame is still being sent: fail_all resolves the row first, then
        the send raises CommandNotSentError, and that second resolution must not overwrite the first.
        """

        async def drop_mid_send(on_resolve: Any, **_data: Any) -> None:
            on_resolve("connection_lost")  # fail_all reaching the registered entry
            raise CommandNotSentError("WebSocket closed while sending")

        rec.ws.send_fire_and_forget.side_effect = drop_mid_send

        with pytest.raises(CommandNotSentError):
            await rec.api.call_service("light", "turn_on", target={"entity_id": "light.porch"})

        assert [o["outcome"] for o in rec.outcomes] == ["connection_lost"]

    async def test_rejected_warning_logs_once_when_resolved_twice(self, rec: Recorded) -> None:
        rec.api.logger = MagicMock()
        handle = begin_light_write(rec, fire_and_forget=True)

        handle.resolve("rejected", error_code="not_found", error_message="x")
        handle.resolve("rejected", error_code="not_found", error_message="x")

        rec.api.logger.warning.assert_called_once()
        assert [o["outcome"] for o in rec.outcomes] == ["rejected"]


class TestRestOwnership:
    async def test_set_state_records_target_and_returned_context(self, rec: Recorded) -> None:
        response = AsyncMock()
        response.json = AsyncMock(return_value={"state": "on", "context": {"id": "ctx-5"}})
        rec.api.rest_request = rest_by_method(get=EntityNotFoundError("new"), post=response)

        await rec.api.set_state("sensor.x", "on", {"unit": "W"})

        assert (rec.row.kind, rec.row.operation, rec.row.target) == ("set_state", None, {"entity_id": ["sensor.x"]})
        assert rec.row.data == '{"state":"on","attributes":{"unit":"W"}}'
        assert [(o["outcome"], o["context_id"]) for o in rec.outcomes] == [("success", "ctx-5")]

    async def test_set_state_keeps_secrets_masked(self, rec: Recorded) -> None:
        response = AsyncMock()
        response.json = AsyncMock(return_value={"state": "armed", "context": {"id": "ctx-6"}})
        rec.api.rest_request = rest_by_method(get=EntityNotFoundError("new"), post=response)

        await rec.api.set_state("sensor.alarm", SecretStr("1234"), {"code": SecretStr("5678")})

        assert rec.row.data == '{"state":"**********","attributes":{"code":"**********"}}'

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (CommandNotSentError("no session"), ("not_sent", None)),
            (EntityNotFoundError("gone"), ("rejected", "404")),
            (HttpRequestError(400, "Bad Request", method="POST", url="states/x"), ("rejected", "400")),
            (ResponseTimeoutError("slow"), ("connection_lost", None)),
            (aiohttp.ClientPayloadError("cut"), ("connection_lost", None)),
            (asyncio.CancelledError(), ("connection_lost", None)),
        ],
        ids=["not-sent", "404", "http-error", "timeout", "body-read", "cancelled"],
    )
    async def test_post_failure_maps_to_one_outcome(
        self, rec: Recorded, exc: BaseException, expected: tuple[str, str | None]
    ) -> None:
        rec.api.rest_request = rest_by_method(get=EntityNotFoundError("new"), post=exc)

        with pytest.raises(type(exc)):
            await rec.api.set_state("sensor.x", "on")

        assert [(o["outcome"], o["error_code"]) for o in rec.outcomes] == [expected]

    @pytest.mark.parametrize(
        ("post", "expected"),
        [(None, ("success", None)), (CommandNotSentError("no session"), ("not_sent", None))],
        ids=["success", "not-sent"],
    )
    async def test_cache_hit_sends_one_recorded_post(
        self, rec: Recorded, post: BaseException | None, expected: tuple[str, str | None]
    ) -> None:
        """A FRESH cache hit has no read step, and the POST's outcome is recorded the same way."""
        api_state_proxy(rec.api).states["sensor.x"] = cast(
            "HassStateDict", make_state_dict("sensor.x", "off", attributes={"a": 1})
        )
        rec.api.rest_request = rest_by_method(post=post or json_response(make_state_dict("sensor.x", "on")))

        if post is None:
            await rec.api.set_state("sensor.x", "on")
        else:
            with pytest.raises(type(post)):
                await rec.api.set_state("sensor.x", "on")

        assert [(o["outcome"], o["error_code"]) for o in rec.outcomes] == [expected]

    async def test_body_that_fails_to_parse_is_connection_lost(self, rec: Recorded) -> None:
        """The POST was sent, so a body that can't be read or parsed leaves the outcome unknown."""
        response = AsyncMock()
        response.json = AsyncMock(side_effect=aiohttp.ContentTypeError(MagicMock(), ()))
        rec.api.rest_request = rest_by_method(get=EntityNotFoundError("new"), post=response)

        with pytest.raises(aiohttp.ContentTypeError):
            await rec.api.set_state("sensor.x", "on")

        assert [o["outcome"] for o in rec.outcomes] == ["connection_lost"]

    async def test_failed_preliminary_get_is_not_sent(self, rec: Recorded) -> None:
        rec.api.rest_request = rest_by_method(get=ResponseTimeoutError("slow"))

        with pytest.raises(CommandNotSentError) as exc_info:
            await rec.api.set_state("sensor.x", "on")

        assert isinstance(exc_info.value.__cause__, ResponseTimeoutError)
        assert [o["outcome"] for o in rec.outcomes] == ["not_sent"]

    @pytest.mark.parametrize(
        "read_exc",
        [HttpRequestError(500, "boom", method="GET", url="/states/sensor.x"), asyncio.CancelledError()],
    )
    async def test_preliminary_get_failure_that_is_not_unknown_passes_through(
        self, rec: Recorded, read_exc: BaseException
    ) -> None:
        rec.api.rest_request = rest_by_method(get=read_exc)

        with pytest.raises(type(read_exc)) as exc_info:
            await rec.api.set_state("sensor.x", "on")

        assert exc_info.value is read_exc
        assert [o["outcome"] for o in rec.outcomes] == ["not_sent"]

    async def test_delete_entity_records_success(self, rec: Recorded) -> None:
        response = MagicMock(status=204)
        rec.api.rest_request = rest_by_method(delete=response)

        await rec.api.delete_entity("sensor.x")

        assert (rec.row.kind, rec.row.target) == ("delete_entity", {"entity_id": ["sensor.x"]})
        assert [o["outcome"] for o in rec.outcomes] == ["success"]

    async def test_delete_entity_records_success_before_its_status_check(self, rec: Recorded) -> None:
        """Home Assistant answered without an error status, so the write succeeded even when the check raises."""
        rec.api.rest_request = rest_by_method(delete=MagicMock(status=200, reason="OK"))

        with pytest.raises(RuntimeError, match="200"):
            await rec.api.delete_entity("sensor.x")

        assert [o["outcome"] for o in rec.outcomes] == ["success"]

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (CommandNotSentError("no session"), "not_sent"),
            (EntityNotFoundError("gone"), "rejected"),
            (ResponseLostError("gone"), "connection_lost"),
        ],
        ids=["not-sent", "404", "lost"],
    )
    async def test_delete_failure_maps_to_one_outcome(self, rec: Recorded, exc: BaseException, expected: str) -> None:
        rec.api.rest_request = rest_by_method(delete=exc)

        with pytest.raises(type(exc)):
            await rec.api.delete_entity("sensor.x")

        assert [o["outcome"] for o in rec.outcomes] == [expected]


class TestMalformedWrite:
    async def test_write_with_nothing_to_send_raises_before_recording(self, rec: Recorded) -> None:
        with pytest.raises(TypeError, match="no request and no prepare"):
            await rec.api.send_write(ApiWrite(kind="fire_event", operation="doorbell"))

        rec.repository.insert_api_write.assert_not_called()
        rec.ws.send_and_wait.assert_not_awaited()


class TestDrops:
    def test_full_queue_counts_and_warns_once_per_episode(self, rec: Recorded) -> None:
        rec.api.hassette.database_service.enqueue = MagicMock(return_value=False)
        rec.recorder.logger = MagicMock()

        for _ in range(3):
            rec.recorder.enqueue(MagicMock())

        assert rec.api.hassette.pipeline_counters.get(PipelineCounter.API_WRITE_RECORD_DROPPED) == 3
        rec.recorder.logger.warning.assert_called_once()

    def test_queue_not_live_drops_quietly(self, rec: Recorded) -> None:
        rec.api.hassette.database_service.enqueue = MagicMock(side_effect=WriteQueueUnavailableError("not ready"))

        rec.recorder.enqueue(MagicMock())

        assert rec.api.hassette.pipeline_counters.get(PipelineCounter.API_WRITE_RECORD_DROPPED) == 0


def test_app_turns_on_recording_for_its_own_api() -> None:
    app = make_app(app_key=APP_KEY, instance_name=INSTANCE)

    assert app.api._write_owner == (APP_KEY, INSTANCE)


def test_api_built_outside_an_app_records_nothing() -> None:
    hassette = make_mock_hassette(sealed=False)

    assert Api(hassette, parent=None)._write_owner is None


@pytest.mark.parametrize(
    "write",
    [
        ApiWrite(
            kind="call_service",
            operation="lock.unlock",
            data={"code": SecretStr("1234")},
            request=WsRequest({"type": "call_service", "service_data": {"code": "1234"}}),
        ),
        ApiWrite(
            kind="set_state",
            operation=None,
            data={"state": SecretStr("1234")},
            request=RestRequest("POST", "states/lock.front", body={"state": "1234"}, parse_json=True),
        ),
    ],
    ids=["ws", "rest"],
)
def test_api_write_repr_keeps_the_unwrapped_request_out(write: ApiWrite) -> None:
    """A write in a log line or an assertion diff shows its masked data, never the plaintext sent to HA."""
    assert "1234" not in repr(write)
    assert "1234" not in repr(write.request)
    assert "**********" in repr(write)  # SecretStr's own masked repr
