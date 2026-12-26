"""Coverage-focused unit tests for WebsocketService.

Targets branches not already exercised by test_ws_connection_state.py,
test_websocket_readiness_events.py, and tests/integration/websocket/:
cleanup() teardown branches, the recv-task done callback,
subscribe_events() payload construction, connect_ws()'s non-refused error path,
send_json()'s send-failure redaction,
raw_recv()'s binary/unexpected-type branches, PendingResponses.respond_if_necessary()'s guard
branches, and a handful of one-line property delegations.
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import WSMessageTypeError, WSMsgType
from aiohttp.client_exceptions import ClientConnectorError

import hassette.core.websocket.io as websocket_io_module
from hassette.core.websocket.service import WebsocketService
from hassette.exceptions import CommandNotSentError, CommandRejectedError, ResponseTimeoutError, WebsocketClosedError
from hassette.testing import EventCapture
from hassette.testing._ws_mocks import build_fake_ws, mark_websocket_service_connected
from hassette.types import Topic
from hassette.types.enums import ConnectionState
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.websocket_mocks import awaited_future

from .conftest import cleanup_disconnected, last_sent_msg_id, run_cleanup

SECRET_VALUE = "hunter2-do-not-log"


class TestTimeoutAndLogLevelProperties:
    def test_properties_delegate_to_config(self, websocket_service: WebsocketService) -> None:
        """config_log_level reads from config."""
        assert websocket_service.config_log_level == websocket_service.hassette.config.logging.websocket


class TestConnectWsErrorHandling:
    async def test_connect_ws_reraises_client_connector_error_without_refused_cause(
        self, websocket_service: WebsocketService
    ) -> None:
        """connect_ws re-raises ClientConnectorError as-is, leaving classification to serve()'s loop."""
        fake_session = MagicMock()
        other_cause = OSError("dns lookup failed")
        connector_error = ClientConnectorError.__new__(ClientConnectorError)
        connector_error.__cause__ = other_cause
        fake_session.ws_connect = AsyncMock(side_effect=connector_error)

        with pytest.raises(ClientConnectorError) as exc_info:
            await websocket_service.connect_ws(fake_session)

        assert exc_info.value is connector_error


class TestSubscribeEvents:
    async def test_subscribe_events_without_event_type_omits_filter(self, websocket_service: WebsocketService) -> None:
        """subscribe_events sends a bare subscribe_events payload when no event_type is given."""
        captured: dict = {}

        async def fake_send_json(**data):
            captured.update(data)
            msg_id = data["id"]
            fut = awaited_future(websocket_service, msg_id)
            if not fut.done():
                fut.set_result(None)

        websocket_service._send_ready_event.set()
        websocket_service.send_json = AsyncMock(side_effect=fake_send_json)

        sub_id = await websocket_service.subscribe_events()

        assert captured["type"] == "subscribe_events"
        assert "event_type" not in captured
        assert captured["id"] == sub_id

    async def test_subscribe_events_with_event_type_includes_filter(self, websocket_service: WebsocketService) -> None:
        """subscribe_events includes the event_type filter in the payload when given."""
        captured: dict = {}

        async def fake_send_json(**data):
            captured.update(data)
            msg_id = data["id"]
            fut = awaited_future(websocket_service, msg_id)
            if not fut.done():
                fut.set_result(None)

        websocket_service._send_ready_event.set()
        websocket_service.send_json = AsyncMock(side_effect=fake_send_json)

        sub_id = await websocket_service.subscribe_events(event_type="state_changed")

        assert captured["event_type"] == "state_changed"
        assert captured["id"] == sub_id


class TestSendAndWaitCallerProvidedId:
    async def test_uses_caller_provided_id_instead_of_generating_one(self, websocket_service: WebsocketService) -> None:
        """send_and_wait uses an explicitly-passed id (as subscribe_events does) rather than allocating one."""

        async def resolve_immediately(**data):
            awaited_future(websocket_service, data["id"]).set_result({"ok": True})

        websocket_service.send_json = AsyncMock(side_effect=resolve_immediately)

        result = await websocket_service.send_and_wait(type="subscribe_events", id=99)

        assert result == {"ok": True}
        sent_id = last_sent_msg_id(websocket_service)
        assert sent_id == 99


class TestSendAndWaitRetryOnTimeout:
    async def test_retry_on_timeout_false_sends_exactly_once(
        self, websocket_service: WebsocketService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-idempotent command is not re-sent when its response envelope never arrives.

        A retry allocates a fresh message id and re-sends the payload, so Home Assistant applies
        the command a second time. For a command HA may already have applied before the envelope
        was lost (counter.increment), that turns one timeout into a duplicated side effect.
        """
        monkeypatch.setattr(websocket_io_module, "RESPONSE_TIMEOUT_SECONDS", 0)
        websocket_service.send_json = AsyncMock()

        with pytest.raises(ResponseTimeoutError):
            await websocket_service.send_and_wait(
                type="call_service", domain="counter", service="increment", retry_on_timeout=False
            )

        assert websocket_service.send_json.await_count == 1, "a timed-out non-idempotent command must not be re-sent"

    async def test_retry_on_timeout_true_resends(
        self, websocket_service: WebsocketService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The default keeps the existing retry behavior for idempotent reads."""
        monkeypatch.setattr(websocket_io_module, "RESPONSE_TIMEOUT_SECONDS", 0)
        websocket_service.send_json = AsyncMock()

        with patch("hassette.core.websocket.io.MAX_RETRY_ATTEMPTS", 2), pytest.raises(ResponseTimeoutError):
            await websocket_service.send_and_wait(type="get_states")

        assert websocket_service.send_json.await_count == 2


class TestBeforeShutdown:
    async def test_before_shutdown_sends_connection_lost_event(self, websocket_service: WebsocketService) -> None:
        """before_shutdown fires the WEBSOCKET_DISCONNECTED event via send_connection_lost_event."""
        # send_connection_lost_event() gates on has_ever_connected, not is_ready() — simulate a
        # prior successful connection so the event actually fires.
        mark_websocket_service_connected(websocket_service, reason="test: pre-shutdown ready state")
        capture = EventCapture()
        capture.install(websocket_service.hassette)

        await websocket_service.before_shutdown()

        assert Topic.HASSETTE_EVENT_WEBSOCKET_DISCONNECTED in capture.topics


class TestSendConnectionEstablishedEvent:
    async def test_sends_connected_topic(self, websocket_service: WebsocketService) -> None:
        """send_connection_established_event fires exactly one WEBSOCKET_CONNECTED event."""
        capture = EventCapture()
        capture.install(websocket_service.hassette)

        await websocket_service.send_connection_established_event()

        assert len(capture.events) == 1
        assert capture.events[0].topic == Topic.HASSETTE_EVENT_WEBSOCKET_CONNECTED


class TestCleanup:
    async def test_cleanup_sets_exception_on_pending_futures_and_clears_them(
        self, websocket_service: WebsocketService
    ) -> None:
        """cleanup() resolves every pending response future with WebsocketClosedError."""
        fut = websocket_service.hassette.loop.create_future()
        websocket_service._pending.register(7, fut, "get_states")
        await cleanup_disconnected(websocket_service)

        assert fut.done()
        assert isinstance(fut.exception(), WebsocketClosedError)
        assert websocket_service._pending.entries == {}

    async def test_cleanup_attempts_unsubscribe_for_each_subscription_and_clears_ids(
        self, websocket_service: WebsocketService
    ) -> None:
        """cleanup() calls send_json(unsubscribe_events) once per active subscription, then clears the set."""
        websocket_service._ws = build_fake_ws()
        websocket_service._subscription_ids = {1, 2}
        websocket_service._session = None
        websocket_service._recv_task = None

        send_json_mock = AsyncMock()
        websocket_service.send_json = send_json_mock

        await run_cleanup(websocket_service)

        assert send_json_mock.await_count == 2
        called_subscriptions = {call.kwargs["subscription"] for call in send_json_mock.await_args_list}
        assert called_subscriptions == {1, 2}
        assert websocket_service._subscription_ids == set()

    async def test_cleanup_skips_unsubscribe_when_websocket_already_closed(
        self, websocket_service: WebsocketService
    ) -> None:
        """cleanup() skips the unsubscribe loop (and leaves subscription_ids untouched) when ws.closed is True."""
        websocket_service._ws = build_fake_ws(is_closed=True)
        websocket_service._subscription_ids = {1}
        websocket_service._session = None
        websocket_service._recv_task = None

        send_json_mock = AsyncMock()
        websocket_service.send_json = send_json_mock

        await run_cleanup(websocket_service)

        send_json_mock.assert_not_awaited()
        assert websocket_service._subscription_ids == {1}, "skipped branch must not clear subscription_ids"

    async def test_cleanup_cancels_recv_task_closes_ws_and_session(self, websocket_service: WebsocketService) -> None:
        """cleanup() cancels the recv task, closes an open websocket, and closes the session."""
        fake_ws = build_fake_ws(is_closed=False)
        websocket_service._ws = fake_ws
        websocket_service._subscription_ids = set()

        recv_task = asyncio.create_task(asyncio.sleep(100))
        websocket_service._recv_task = recv_task

        fake_session = MagicMock()
        fake_session.close = AsyncMock()
        websocket_service._session = fake_session

        await run_cleanup(websocket_service)

        assert websocket_service._recv_task is None
        assert recv_task.cancelled()
        cast("MagicMock", fake_ws).close.assert_awaited_once()
        fake_session.close.assert_awaited_once()

    async def test_cleanup_unsubscribe_loop_actually_reaches_the_socket(
        self, websocket_service: WebsocketService
    ) -> None:
        """cleanup()'s best-effort unsubscribe loop must run while the send-ready gate is open.

        Regression test: `_send_ready_event.clear()` used to run before the unsubscribe loop, so
        every `send_json()` call inside it raised `CommandNotSentError` immediately — silently
        swallowed by `with suppress(Exception)` — and the "best-effort unsubscribe" loop never
        actually sent anything to the websocket. Unlike
        `test_cleanup_attempts_unsubscribe_for_each_subscription_and_clears_ids` above (which mocks
        `send_json` directly and so never exercises the `_send_ready_event` gate), this test uses
        the real `send_json` path and asserts on the underlying
        fake websocket's `send_json`.
        """
        fake_ws = build_fake_ws(is_closed=False)
        websocket_service._ws = fake_ws
        websocket_service._subscription_ids = {1, 2}
        websocket_service._session = None
        websocket_service._recv_task = None
        # Simulate a live, connected socket — the gate a real cleanup() call would see.
        websocket_service._send_ready_event.set()

        await run_cleanup(websocket_service)

        assert cast("MagicMock", fake_ws).send_json.await_count == 2, (
            "expected send_json to actually reach the websocket for each subscription, not be "
            "swallowed by the send-ready gate closing too early"
        )
        sent_subscriptions = {
            call.args[0]["subscription"] for call in cast("MagicMock", fake_ws).send_json.await_args_list
        }
        assert sent_subscriptions == {1, 2}


class TestRecvTaskDeathDuringObserverNotification:
    """A dead recv task must be visible immediately, even while mark_connected() is in an observer.

    `mark_connected()` awaits `connected_observers.notify()` before it returns, and `serve()`
    can't notice the recv task died until `mark_connected()` returns and it awaits the task.
    If the recv task dies while a slow observer
    (e.g. StateProxy's initial sync) is still running, `get_connected_generation()` must reflect
    the disconnect immediately — not only after the whole notification pass completes.
    """

    async def test_recv_task_death_invalidates_generation_before_slow_observer_returns(
        self, websocket_service: WebsocketService
    ) -> None:
        observer_entered = asyncio.Event()
        observer_may_continue = asyncio.Event()

        async def slow_observer(generation: int) -> None:  # noqa: ARG001
            observer_entered.set()
            await observer_may_continue.wait()

        websocket_service.connected_observers.add(slow_observer)

        fail_trigger = asyncio.Event()

        async def failing_recv_loop() -> None:
            await fail_trigger.wait()
            raise WebsocketClosedError("peer gone")

        websocket_service.recv_loop = failing_recv_loop  # pyright: ignore[reportAttributeAccessIssue]
        websocket_service.subscribe_events = AsyncMock(return_value=42)  # pyright: ignore[reportAttributeAccessIssue]
        websocket_service.send_connection_established_event = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]
        # mark_connected transitions to CONNECTED; CONNECTING is the valid predecessor.
        websocket_service._connection_state = ConnectionState.CONNECTING

        recv_task = await websocket_service.start_recv_and_subscribe()
        mark_connected_task = asyncio.create_task(websocket_service.mark_connected(recv_task))

        # Deterministic gate: wait for the observer to actually be parked, not a scheduler-tick guess.
        await asyncio.wait_for(observer_entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not mark_connected_task.done(), "mark_connected must still be parked in the observer"

        # Kill the recv task while the observer is still parked.
        fail_trigger.set()
        with pytest.raises(WebsocketClosedError):
            await asyncio.wait_for(recv_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await asyncio.sleep(0)  # let the recv task's done-callback actually run

        # The regression assertion: the connection must already look invalid here, even though
        # connected_observers.notify() (and therefore mark_connected()) has not returned.
        assert websocket_service.get_connected_generation() is None, (
            "recv task death must invalidate the connection generation immediately, not only "
            "after the slow observer returns"
        )
        assert websocket_service.is_connected is False

        # Let the observer (and mark_connected) finish so the test cleans up.
        observer_may_continue.set()
        await asyncio.wait_for(mark_connected_task, timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def dispatch_and_render_error(service: WebsocketService, frame: dict[str, Any]) -> tuple[Mock, str]:
    """Dispatch ``frame`` on a connected service with its logger mocked; return the mock and the one ERROR line."""
    logger_mock = Mock()
    mark_websocket_service_connected(service, reason="test: events dispatch only once connected")

    with patch.object(service, "logger", logger_mock):
        await service.dispatch(frame)

    logger_mock.error.assert_called_once()
    msg, *args = logger_mock.error.call_args.args
    return logger_mock, msg % tuple(args)


def feed_frame(service: WebsocketService, msg_type: WSMsgType, data: object) -> AsyncMock:
    """Make the next raw_recv() receive one frame, and return the mock standing in for dispatch()."""
    fake_ws = build_fake_ws()
    fake_ws.receive = AsyncMock(return_value=SimpleNamespace(type=msg_type, data=data))
    service._ws = fake_ws
    dispatch_mock = AsyncMock()
    service.dispatch = dispatch_mock
    return dispatch_mock


class TestRawRecvEdgeCases:
    async def test_raw_recv_raises_when_ws_not_established(self, websocket_service: WebsocketService) -> None:
        """raw_recv raises RuntimeError immediately when self._ws is None."""
        websocket_service._ws = None

        with pytest.raises(RuntimeError, match="not established"):
            await websocket_service.raw_recv()

    async def test_raw_recv_ignores_binary_frame(self, websocket_service: WebsocketService) -> None:
        """raw_recv logs and returns without dispatching for a BINARY frame."""
        dispatch_mock = feed_frame(websocket_service, WSMsgType.BINARY, b"\x00\x01")

        await websocket_service.raw_recv()

        dispatch_mock.assert_not_awaited()

    async def test_raw_recv_binary_frame_log_omits_frame_contents(self, websocket_service: WebsocketService) -> None:
        """raw_recv's binary-frame warning names the frame length, never the frame contents."""
        sentinel = b"s3cret-sentinel-value"
        feed_frame(websocket_service, WSMsgType.BINARY, sentinel)
        logger_mock = Mock()

        with patch.object(websocket_service, "logger", logger_mock):
            await websocket_service.raw_recv()

        logger_mock.warning.assert_called_once()
        msg, *args = logger_mock.warning.call_args.args
        rendered = msg % tuple(args)
        assert "s3cret-sentinel-value" not in rendered
        assert str(len(sentinel)) in rendered

    async def test_raw_recv_ignores_unexpected_message_type(self, websocket_service: WebsocketService) -> None:
        """raw_recv logs and returns without dispatching or raising for an unhandled frame type."""
        dispatch_mock = feed_frame(websocket_service, WSMsgType.PONG, None)

        await websocket_service.raw_recv()

        dispatch_mock.assert_not_awaited()

    async def test_raw_recv_swallows_invalid_json_without_dispatching(
        self, websocket_service: WebsocketService
    ) -> None:
        """raw_recv catches JSONDecodeError on malformed TEXT frames and skips dispatch."""
        dispatch_mock = feed_frame(websocket_service, WSMsgType.TEXT, "{not valid json")

        await websocket_service.raw_recv()

        dispatch_mock.assert_not_awaited()

    async def test_raw_recv_invalid_json_log_omits_frame_contents(self, websocket_service: WebsocketService) -> None:
        """raw_recv's invalid-JSON log names the frame length, never the frame contents."""
        sentinel = "s3cret-sentinel-value"
        frame = '{"type": "result", "result": {"initial": "' + sentinel + '"'  # truncated frame
        feed_frame(websocket_service, WSMsgType.TEXT, frame)
        logger_mock = Mock()

        with patch.object(websocket_service, "logger", logger_mock):
            await websocket_service.raw_recv()

        logger_mock.exception.assert_called_once()
        msg, *args = logger_mock.exception.call_args.args
        rendered = msg % tuple(args)
        assert sentinel not in rendered
        assert str(len(frame)) in rendered

    async def test_raw_recv_drops_non_object_json_without_dispatching(
        self, websocket_service: WebsocketService
    ) -> None:
        """A TEXT frame that is valid JSON but not an object is logged and dropped before dispatch."""
        dispatch_mock = feed_frame(websocket_service, WSMsgType.TEXT, "[]")
        logger_mock = Mock()

        with patch.object(websocket_service, "logger", logger_mock):
            await websocket_service.raw_recv()

        dispatch_mock.assert_not_awaited()
        logger_mock.warning.assert_called_once()
        msg, *args = logger_mock.warning.call_args.args
        assert "list" in msg % tuple(args)


class TestDispatchSuppressesErrors:
    async def test_dispatch_suppresses_exceptions_from_hass_event_handling(
        self, websocket_service: WebsocketService
    ) -> None:
        """dispatch() does not propagate exceptions raised while handling an 'event' message."""
        failing_dispatch = AsyncMock(side_effect=RuntimeError("boom"))
        with patch.object(websocket_service, "dispatch_hass_event", failing_dispatch):
            await websocket_service.dispatch({"type": "event", "event": {}})  # must not raise

        failing_dispatch.assert_awaited_once()

    async def test_dispatch_failure_log_omits_message_payload(self, websocket_service: WebsocketService) -> None:
        """dispatch()'s failure log names the message type, id, and exception type, never payload values.

        The malformed ``time_fired`` makes event parsing raise an exception whose message quotes the raw
        value, so this also covers the exception text, not just the format arguments.
        """
        sentinel = "s3cret-sentinel-value"
        logger_mock, rendered = await dispatch_and_render_error(
            websocket_service,
            {
                "type": "event",
                "id": 42,
                "event": {
                    "event_type": "state_changed",
                    "origin": "LOCAL",
                    "context": {"id": "ctx", "parent_id": None, "user_id": None},
                    "time_fired": sentinel,
                    "data": {"entity_id": "input_text.pw", "old_state": None, "new_state": None},
                },
            },
        )

        logger_mock.exception.assert_not_called()
        assert "exc_info" not in logger_mock.error.call_args.kwargs
        assert sentinel not in rendered
        assert "'event' (id 42)" in rendered
        assert "ValueError" in rendered

    async def test_dispatch_failure_log_names_event_type_and_missing_fields(
        self, websocket_service: WebsocketService
    ) -> None:
        """A typed event missing a required field is logged with its event type and the field name, never values."""
        sentinel = "s3cret-sentinel-value"
        _, rendered = await dispatch_and_render_error(
            websocket_service,
            {
                "type": "event",
                "id": 43,
                "event": {
                    "event_type": "component_loaded",
                    "origin": "LOCAL",
                    "context": {"id": "ctx", "parent_id": None, "user_id": None},
                    "time_fired": "2026-11-17T12:00:00+00:00",
                    "data": {"unexpected": sentinel},
                },
            },
        )

        assert sentinel not in rendered
        assert "event_type='component_loaded'" in rendered
        assert "ComponentLoadedPayload is missing required field(s) component" in rendered

    @pytest.mark.parametrize("event", ["not-a-dict", None, {"event_type": {"nested": "value"}}])
    async def test_dispatch_failure_log_survives_malformed_event_frame(
        self, websocket_service: WebsocketService, event: Any
    ) -> None:
        """A frame whose ``event`` isn't a dict, or whose event_type isn't a string, is logged without raising."""
        _, rendered = await dispatch_and_render_error(websocket_service, {"type": "event", "id": 44, "event": event})

        assert "'event' (id 44)" in rendered
        assert "event_type=" not in rendered

    async def test_dispatch_ignores_unknown_message_type(self, websocket_service: WebsocketService) -> None:
        """dispatch() falls through to the 'other' match case for a type it doesn't recognize."""
        respond_mock = Mock()
        websocket_service._pending.respond_if_necessary = respond_mock

        await websocket_service.dispatch({"type": "totally_unknown_type"})

        respond_mock.assert_not_called()


class TestRespondIfNecessaryGuards:
    def test_ignores_message_without_id(self, websocket_service: WebsocketService) -> None:
        """respond_if_necessary warns and returns without touching futures when id is missing."""
        fut = websocket_service.hassette.loop.create_future()
        websocket_service._pending.register(1, fut, "get_states")

        websocket_service._pending.respond_if_necessary({"type": "result", "success": True})

        assert not fut.done()
        assert 1 in websocket_service._pending.entries

    def test_missing_id_warning_omits_the_result(
        self, websocket_service: WebsocketService, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The missing-id warning names the message type but not its result, which may be sensitive."""
        websocket_service._pending.respond_if_necessary(
            {"type": "result", "success": True, "result": {"initial": SECRET_VALUE}}
        )

        [warning] = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert "without ID: 'result'" in warning
        assert SECRET_VALUE not in caplog.text

    def test_ignores_unmatched_id(self, websocket_service: WebsocketService) -> None:
        """respond_if_necessary is a no-op when the message id has no pending future."""
        fut = websocket_service.hassette.loop.create_future()
        websocket_service._pending.register(1, fut, "get_states")

        websocket_service._pending.respond_if_necessary({"type": "result", "id": 999, "success": True})

        assert not fut.done()

    def test_skips_already_done_future(self, websocket_service: WebsocketService) -> None:
        """respond_if_necessary leaves an already-resolved future untouched."""
        fut = websocket_service.hassette.loop.create_future()
        fut.set_result("first result")
        websocket_service._pending.register(3, fut, "get_states")

        websocket_service._pending.respond_if_necessary(
            {"type": "result", "id": 3, "success": False, "error": {"message": "late error"}}
        )

        assert fut.result() == "first result"

    def test_error_without_code_field_defaults_to_none(self, websocket_service: WebsocketService) -> None:
        """respond_if_necessary sets code=None on the exception when HA's error envelope omits 'code'."""
        fut = websocket_service.hassette.loop.create_future()
        websocket_service._pending.register(5, fut, "get_states")

        websocket_service._pending.respond_if_necessary(
            {"type": "result", "id": 5, "success": False, "error": {"message": "no code field here"}}
        )

        exc = fut.exception()
        assert isinstance(exc, CommandRejectedError)
        assert exc.code is None


class TestAuthenticateUnexpectedResponse:
    async def test_raises_on_unexpected_auth_response_type(self, websocket_service: WebsocketService) -> None:
        """Authenticate raises RuntimeError when HA sends neither auth_ok nor auth_invalid."""
        fake_ws = build_fake_ws()
        fake_ws.receive_json = AsyncMock(side_effect=[{"type": "auth_required"}, {"type": "something_else"}])
        websocket_service._ws = fake_ws

        with pytest.raises(RuntimeError, match="Unexpected authentication response"):
            await websocket_service.authenticate()

    async def test_non_text_frame_on_an_open_socket_is_not_reported_as_a_close(
        self, websocket_service: WebsocketService
    ) -> None:
        """A binary frame during auth is a protocol surprise, so WSMessageTypeError propagates unchanged."""
        fake_ws = build_fake_ws()
        fake_ws.receive_json = AsyncMock(side_effect=WSMessageTypeError("binary frame"))
        websocket_service._ws = fake_ws

        with pytest.raises(WSMessageTypeError):
            await websocket_service.authenticate()


class TestSendJsonFailureRedaction:
    """Send-failure logs and errors name only the command type and id, never payload values."""

    @pytest.fixture
    def failing_socket(self, websocket_service: WebsocketService) -> WebsocketService:
        fake_ws = build_fake_ws()
        fake_ws.send_json = AsyncMock(side_effect=RuntimeError("boom"))
        websocket_service._ws = fake_ws
        websocket_service._send_ready_event.set()
        return websocket_service

    async def test_send_failure_propagates_without_payload_values(self, failing_socket: WebsocketService) -> None:
        """A non-connection write failure propagates as itself, so no hassette message can leak the payload."""
        with pytest.raises(RuntimeError) as exc_info:
            await failing_socket.send_json(
                type="input_text/create", id=42, name="vault", mode="password", initial=SECRET_VALUE
            )

        assert str(exc_info.value) == "boom"

    async def test_not_sent_error_omits_payload_values(self, failing_socket: WebsocketService) -> None:
        assert failing_socket._ws is not None
        failing_socket._ws.send_json = AsyncMock(side_effect=ConnectionError("Connection lost"))

        with pytest.raises(CommandNotSentError) as exc_info:
            await failing_socket.send_json(
                type="input_text/create", id=42, name="vault", mode="password", initial=SECRET_VALUE
            )

        assert str(exc_info.value) == "'input_text/create' (id 42): not sent, the WebSocket connection was lost"
        assert SECRET_VALUE not in str(exc_info.value)

    async def test_send_logs_omit_payload_values(
        self, failing_socket: WebsocketService, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG, logger=failing_socket.logger.name)

        with pytest.raises(RuntimeError):
            await failing_socket.send_json(type="input_text/create", id=42, mode="password", initial=SECRET_VALUE)

        ws_records = [r for r in caplog.records if r.name == failing_socket.logger.name]
        assert any(r.levelno == logging.ERROR for r in ws_records), "expected the send failure to be logged"
        assert any(r.levelno == logging.DEBUG for r in ws_records), "expected the send attempt to be logged"
        for record in ws_records:
            assert SECRET_VALUE not in record.getMessage()
            assert "input_text/create" in record.getMessage()
