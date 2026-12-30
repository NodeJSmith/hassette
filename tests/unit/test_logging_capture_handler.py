"""Tests for LogCaptureHandler, HassetteQueueHandler, and the queue handler pipeline.

Complements test_logging_setup.py (renderers, basic logging, noisy-library suppression),
test_logging_correlation.py (correlation filter, seq, execution_id), and
test_logging_persistence.py (LogPersistenceHandler batching/flush).
"""

import logging
import queue
from unittest.mock import MagicMock

import pytest
from hassette_wire import LogHintWsMessage

from hassette.logging_ import HassetteQueueHandler, LogCaptureHandler
from hassette.pipeline_counters import PipelineCounter, PipelineCounters
from tests.support.log_factories import build_log_entry, make_log_record, make_recording_log_capture_handler
from tests.unit.conftest import LoggingPipelineFixture


class TestLogCaptureHandlerStillCaptures:
    """LogCaptureHandler still captures records after structlog migration."""

    def test_capture_handler_captures_records(self, logging_pipeline: LoggingPipelineFixture) -> None:
        """LogCaptureHandler captures records via the pipeline."""
        initial_count = len(logging_pipeline.capture.captured)
        child = logging.getLogger("hassette.test_capture")
        child.info("captured message")
        # Stop listener to flush all pending records
        logging_pipeline.listener.stop()
        logging_pipeline.listener.start()

        entries = logging_pipeline.capture.captured
        assert len(entries) == initial_count + 1
        assert entries[-1].message == "captured message"

    def test_capture_handler_reads_author_from_record(self) -> None:
        """LogCaptureHandler reads author from record attribute (not prefix-matching)."""
        record = make_log_record(name="hassette.apps.my_app", pathname="test.py", lineno=1, msg="test msg")
        record.author = "app"

        entry = build_log_entry(record)

        assert entry.author == "app"

    def test_entry_requires_author(self) -> None:
        """A record that skipped LogIdentityFilter has no author, and building an entry from it fails."""
        record = make_log_record(name="hassette.core", pathname="test.py", lineno=1, msg="framework msg", author=None)

        with pytest.raises(AttributeError, match="author"):
            build_log_entry(record)

    def test_no_register_app_logger_method(self) -> None:
        """register_app_logger() is removed from LogCaptureHandler."""
        handler = LogCaptureHandler()
        assert not hasattr(handler, "register_app_logger")

    def test_no_resolve_app_key_method(self) -> None:
        """_resolve_app_key() is removed from LogCaptureHandler."""
        handler = LogCaptureHandler()
        assert not hasattr(handler, "_resolve_app_key")


class TestLogCaptureHandlerPopulatesCorrelationFields:
    """LogCaptureHandler.emit() populates correlation fields from record attributes."""

    def test_emit_reads_execution_id_from_record(self) -> None:
        record = make_log_record(name="hassette.test")
        record.execution_id = "exec-999"  # pyright: ignore[reportAttributeAccessIssue]

        entry = build_log_entry(record)

        assert entry.execution_id == "exec-999"

    def test_emit_reads_instance_name_from_record(self) -> None:
        record = make_log_record(name="hassette.test")
        record.instance_name = "myapp_0"  # pyright: ignore[reportAttributeAccessIssue]

        entry = build_log_entry(record)

        assert entry.instance_name == "myapp_0"

    def test_emit_execution_id_none_when_missing(self) -> None:
        record = make_log_record(name="hassette.test")

        entry = build_log_entry(record)

        assert entry.execution_id is None


class TestQueueHandlerPipeline:
    """Records flow through the QueueHandler → QueueListener pipeline."""

    def test_hassette_logger_uses_queue_handler(self, logging_pipeline: LoggingPipelineFixture) -> None:
        """logging_pipeline installs a HassetteQueueHandler on the hassette logger, as LoggingService does.

        Note: other handlers may also be installed (e.g. by enable_basic_logging in
        other tests — we just verify a HassetteQueueHandler is present).
        """
        handler_types = [type(h).__name__ for h in logging_pipeline.logger.handlers]
        assert "HassetteQueueHandler" in handler_types

    def test_records_flow_through_stream_and_capture_handlers(self, logging_pipeline: LoggingPipelineFixture) -> None:
        """Records reach stream and capture handlers via the pipeline."""
        logging_pipeline.logger.setLevel(logging.INFO)
        child = logging.getLogger("hassette.test_all_handlers")
        child.info("pipeline test")
        logging_pipeline.listener.stop()

        try:
            assert "pipeline test" in logging_pipeline.stream.getvalue()

            entries = logging_pipeline.capture.captured
            assert any(e.message == "pipeline test" for e in entries)
        finally:
            logging_pipeline.listener.start()

    def test_shutdown_flushes_all_pending_records(self, logging_pipeline: LoggingPipelineFixture) -> None:
        """After stopping the listener, all enqueued records appear in handler output."""
        logging_pipeline.logger.setLevel(logging.INFO)
        child = logging.getLogger("hassette.test_shutdown_flush")
        for i in range(20):
            child.info("record_%d", i)
        logging_pipeline.listener.stop()

        try:
            output = logging_pipeline.stream.getvalue()
            for i in range(20):
                assert f"record_{i}" in output, f"record_{i} missing from output after listener stop"
        finally:
            logging_pipeline.listener.start()


class TestHassetteQueueHandlerDrops:
    """HassetteQueueHandler counts records the bounded log queue could not accept."""

    def test_records_enqueue_without_dropping_when_space_remains(self) -> None:
        """A record that fits in the queue is enqueued and not counted as dropped."""
        q: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=2)
        handler = HassetteQueueHandler(q, PipelineCounters())

        handler.emit(make_log_record())

        assert handler.counters.get(PipelineCounter.LOG_QUEUE_OVERFLOW) == 0
        assert q.qsize() == 1

    def test_counts_drops_when_queue_is_full(self) -> None:
        """Records emitted against a full queue increment log_queue_drops instead of raising."""
        q: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=2)
        handler = HassetteQueueHandler(q, PipelineCounters())

        for i in range(5):
            handler.emit(make_log_record(msg=f"msg{i}"))

        assert q.qsize() == 2
        assert handler.counters.get(PipelineCounter.LOG_QUEUE_OVERFLOW) == 3

    def test_drop_does_not_reach_handle_error(self) -> None:
        """A full queue is a counted drop, not a handler error written to stderr."""
        q: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=1)
        handler = HassetteQueueHandler(q, PipelineCounters())
        errors: list[logging.LogRecord] = []
        handler.handleError = errors.append  # pyright: ignore[reportAttributeAccessIssue]

        for i in range(3):
            handler.emit(make_log_record(msg=f"msg{i}"))

        assert errors == []
        assert handler.counters.get(PipelineCounter.LOG_QUEUE_OVERFLOW) == 2


def make_wired_capture_handler(
    handler: LogCaptureHandler | None = None,
) -> tuple[LogCaptureHandler, MagicMock, MagicMock]:
    """Build (or wire an existing) LogCaptureHandler with set_broadcast() pointed at a
    running-loop mock — the setup every emit()/broadcast test in this file needs.

    Returns (handler, loop, broadcast_fn).
    """
    if handler is None:
        handler = LogCaptureHandler()
    loop = MagicMock()
    loop.is_running.return_value = True
    broadcast_fn = MagicMock()
    handler.set_broadcast(broadcast_fn, loop)
    return handler, loop, broadcast_fn


class TestLogCaptureHandlerShutdownGuard:
    """LogCaptureHandler.shutting_down prevents broadcast during shutdown."""

    def test_shutting_down_skips_broadcast(self) -> None:
        """When shutting_down is True, emit() still captures but skips call_soon_threadsafe."""
        handler, loop, _broadcast_fn = make_wired_capture_handler(make_recording_log_capture_handler())

        handler.shutting_down = True
        record = make_log_record(msg="shutdown msg")
        handler.emit(record)

        entries = handler.captured  # pyright: ignore[reportAttributeAccessIssue]
        assert len(entries) == 1
        assert entries[0].message == "shutdown msg"
        loop.call_soon_threadsafe.assert_not_called()

    def test_not_shutting_down_broadcasts(self) -> None:
        """When shutting_down is False, emit() broadcasts via call_soon_threadsafe."""
        handler, loop, _broadcast_fn = make_wired_capture_handler()

        record = make_log_record(msg="live msg")
        handler.emit(record)

        loop.call_soon_threadsafe.assert_called_once()


class TestLogCaptureHandlerHints:
    """emit() broadcasts a hint for a record at any level while hints are enabled, and none once disabled.

    The persistence handler stores every record it receives (spec 148 D2), so a hint can't promise a record the
    hint-triggered ``/logs/recent`` refetch won't find, unless persistence failed to start.
    """

    def test_debug_record_broadcasts_by_default(self) -> None:
        """A DEBUG record notifies: there is no level floor."""
        handler, loop, _broadcast_fn = make_wired_capture_handler()

        handler.emit(make_log_record(level=logging.DEBUG))

        loop.call_soon_threadsafe.assert_called_once()

    def test_disabled_hints_suppress_every_record(self) -> None:
        """With hints disabled (persistence down), even an ERROR record sends no hint."""
        handler, loop, _broadcast_fn = make_wired_capture_handler()
        handler.hints_enabled = False

        handler.emit(make_log_record(level=logging.ERROR))

        loop.call_soon_threadsafe.assert_not_called()


class TestLogCaptureHandlerCoalescing:
    """A burst of records costs at most one pending hint: a hint only asks clients to refetch."""

    def test_records_while_a_hint_is_pending_schedule_none(self) -> None:
        handler, loop, _broadcast_fn = make_wired_capture_handler()

        for _ in range(5):
            handler.emit(make_log_record(level=logging.DEBUG))

        loop.call_soon_threadsafe.assert_called_once()

    def test_a_record_after_the_pending_hint_runs_schedules_a_new_one(self) -> None:
        handler, loop, broadcast_fn = make_wired_capture_handler()
        handler.emit(make_log_record(level=logging.DEBUG))

        loop.call_soon_threadsafe.call_args.args[0]()
        handler.emit(make_log_record(level=logging.DEBUG))

        assert loop.call_soon_threadsafe.call_count == 2
        broadcast_fn.assert_called_once()

    def test_a_failed_schedule_does_not_silence_later_hints(self) -> None:
        """A loop that closed after the running check can't clear the flag, so emit() resets it itself."""
        handler, loop, _broadcast_fn = make_wired_capture_handler()
        loop.call_soon_threadsafe.side_effect = [RuntimeError("Event loop is closed"), None]

        handler.emit(make_log_record(level=logging.DEBUG))
        handler.emit(make_log_record(level=logging.DEBUG))

        assert loop.call_soon_threadsafe.call_count == 2


def emit_and_capture_broadcast(handler: LogCaptureHandler, loop: MagicMock, broadcast_fn: MagicMock) -> dict:
    """Emit one record and return the envelope dict passed to the broadcast fn.

    emit() schedules a closure via call_soon_threadsafe; this runs it so broadcast_fn(payload) fires.
    """
    record = make_log_record(name="hassette.test", msg="live msg")
    handler.emit(record)

    scheduled = loop.call_soon_threadsafe.call_args.args[0]
    scheduled()

    broadcast_fn.assert_called_once()
    return broadcast_fn.call_args.args[0]


class TestLogCaptureHandlerBroadcastEnvelope:
    """The live log broadcast envelope matches the LogHintWsMessage schema the frontend validates against."""

    def test_broadcast_envelope_is_a_minimal_hint(self) -> None:
        """The envelope carries only a type and a top-level timestamp — no log data."""
        handler, loop, broadcast_fn = make_wired_capture_handler()

        payload = emit_and_capture_broadcast(handler, loop, broadcast_fn)

        assert payload == {"type": "log_hint", "timestamp": payload["timestamp"]}
        assert isinstance(payload["timestamp"], float)

    def test_broadcast_envelope_validates_against_log_hint_ws_message(self) -> None:
        """The envelope round-trips through LogHintWsMessage, the model the frontend schema is generated from."""
        handler, loop, broadcast_fn = make_wired_capture_handler()

        payload = emit_and_capture_broadcast(handler, loop, broadcast_fn)

        LogHintWsMessage.model_validate(payload)
