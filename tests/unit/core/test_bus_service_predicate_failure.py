"""Unit tests for BusService._record_predicate_failure and dispatch predicate-error isolation."""

import time
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

from hassette_wire import ExecutionStatus

from hassette.bus.error_context import BusErrorContext
from hassette.core.bus_service import BusService
from hassette.testing import create_state_change_event
from tests.support.factories import make_hassette_event
from tests.support.helpers import create_listener

if TYPE_CHECKING:
    from hassette.bus.listeners import Listener


def make_bus_service() -> tuple[BusService, MagicMock]:
    """Build a BusService with mocked dependencies for unit testing."""
    hassette = MagicMock()
    hassette.session_id = 42
    hassette.try_session_id.return_value = 42
    hassette.config.lifecycle.max_concurrent_dispatches = 10
    hassette.config.lifecycle.event_handler_timeout_seconds = 30.0
    hassette.config.logging.bus_service = "INFO"
    hassette.config.logging.all_hass_events = False
    hassette.config.logging.all_hassette_events = False
    hassette.config.bus_excluded_domains = []
    hassette.config.bus_excluded_entities = []

    executor = MagicMock()
    executor.enqueue_record = MagicMock()

    bs = object.__new__(BusService)
    bs.hassette = hassette
    bs._executor = executor
    bs.logger = MagicMock()
    bs.task_bucket = MagicMock()

    return bs, executor


def make_listener_with_error_handler(error_handler=None, app_resolver=None) -> "Listener":
    listener = create_listener(
        topic="test.pred",
        error_handler=error_handler,
        app_error_handler_resolver=app_resolver,
    )
    listener.mark_registered(99)
    return listener


class TestRecordPredicateFailure:
    def test_enqueues_error_record_with_correct_fields(self) -> None:
        bs, executor = make_bus_service()
        listener = make_listener_with_error_handler()
        event = make_hassette_event(topic="test.pred")
        exc = ValueError("boom")

        start_ts = time.time()
        bs._record_predicate_failure(listener, "test.pred", event, exc, start_ts, is_synthetic=False)

        executor.enqueue_record.assert_called_once()
        record = executor.enqueue_record.call_args[0][0]
        assert record.kind == "handler"
        assert record.status is ExecutionStatus.ERROR
        assert record.error_type == "ValueError"
        assert record.error_message == "boom"
        assert record.listener_id == 99
        assert record.session_id == 42
        assert record.execution_id is not None

    def test_error_message_includes_exception_notes(self) -> None:
        bs, executor = make_bus_service()
        listener = make_listener_with_error_handler()
        exc = ValueError("boom")
        exc.add_note("predicate context")

        bs._record_predicate_failure(
            listener, "test.pred", make_hassette_event(topic="test.pred"), exc, time.time(), is_synthetic=False
        )

        record = executor.enqueue_record.call_args[0][0]
        assert record.error_message == "boom\npredicate context"

    def test_records_trigger_summary_of_the_breaking_event(self) -> None:
        bs, executor = make_bus_service()
        listener = make_listener_with_error_handler()
        event = create_state_change_event(entity_id="light.office", old_value="off", new_value="on")

        bs._record_predicate_failure(listener, "test.pred", event, ValueError("boom"), time.time(), is_synthetic=False)

        record = executor.enqueue_record.call_args[0][0]
        assert record.trigger_entity_id == "light.office"
        assert record.trigger_topic == "hass.event.state_changed"
        assert (record.trigger_old_value, record.trigger_new_value) == ("off", "on")
        assert record.trigger_context_id == event.payload.context.id
        assert record.trigger_origin == "LOCAL"

    def test_session_id_fallback_on_runtime_error(self) -> None:
        bs, executor = make_bus_service()
        bs.hassette.try_session_id = MagicMock(return_value=None)

        listener = make_listener_with_error_handler()
        event = make_hassette_event(topic="test.pred")

        bs._record_predicate_failure(listener, "test.pred", event, ValueError("x"), time.time(), is_synthetic=False)

        record = executor.enqueue_record.call_args[0][0]
        assert record.session_id is None

    def test_invokes_per_listener_error_handler(self) -> None:
        bs, executor = make_bus_service()

        async def on_error(ctx: BusErrorContext) -> None:
            pass

        listener = make_listener_with_error_handler(error_handler=on_error)
        event = make_hassette_event(topic="test.pred")

        bs._record_predicate_failure(listener, "test.pred", event, ValueError("x"), time.time(), is_synthetic=False)

        # Spawned in the listener's owner's bucket, not the service's (spec 170 D2).
        executor.spawn_error_handler.assert_called_once()
        handler, _ctx, owner_bucket = executor.spawn_error_handler.call_args.args
        assert handler is on_error
        assert owner_bucket is listener.invoker.task_bucket

    def test_invokes_app_level_error_handler_as_fallback(self) -> None:
        bs, executor = make_bus_service()

        async def app_handler(ctx: BusErrorContext) -> None:
            pass

        listener = make_listener_with_error_handler(app_resolver=lambda: app_handler)
        event = make_hassette_event(topic="test.pred")

        bs._record_predicate_failure(listener, "test.pred", event, ValueError("x"), time.time(), is_synthetic=False)

        # Spawned in the listener's owner's bucket, not the service's (spec 170 D2).
        executor.spawn_error_handler.assert_called_once()
        handler, _ctx, owner_bucket = executor.spawn_error_handler.call_args.args
        assert handler is app_handler
        assert owner_bucket is listener.invoker.task_bucket

    def test_no_error_handler_skips_spawn(self) -> None:
        bs, executor = make_bus_service()
        listener = make_listener_with_error_handler()
        event = make_hassette_event(topic="test.pred")

        bs._record_predicate_failure(listener, "test.pred", event, ValueError("x"), time.time(), is_synthetic=False)

        executor.spawn_error_handler.assert_not_called()


class TestDispatchPredicateRecordingIsolation:
    async def test_record_failure_caught_by_inner_try_except(self) -> None:
        """The inner try/except around _record_predicate_failure swallows its exceptions."""
        bs, _executor = make_bus_service()
        bs.router = MagicMock()
        bs._event_filter = MagicMock()
        bs._event_filter.should_skip.return_value = False
        bs._dispatch_semaphore = MagicMock()
        bs._dispatch_semaphore.locked.return_value = False
        bs._dispatch_semaphore.acquire = AsyncMock()

        def raising_pred(_ev: object) -> bool:
            raise ValueError("pred boom")

        listener = create_listener(where=raising_pred)
        bs.router.get_topic_listeners.return_value = [listener]
        event = make_hassette_event(topic="test.pred")

        with (
            patch.object(bs, "_record_predicate_failure", side_effect=RuntimeError("record crash")) as record,
            patch.object(bs, "expand_topics", return_value=["test.pred"]),
        ):
            # dispatch() returning normally proves the recording crash was isolated
            await bs.dispatch("test.pred", event)

        record.assert_called_once()
