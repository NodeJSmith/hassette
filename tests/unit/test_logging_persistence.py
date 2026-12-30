"""Tests for LogPersistenceHandler batching/flush and the dequeue-timeout flush path.

Complements test_logging_setup.py (renderers, basic logging, noisy-library suppression),
test_logging_correlation.py (correlation filter, seq, execution_id), and
test_logging_capture_handler.py (LogCaptureHandler, queue handler pipeline).
"""

import asyncio
import inspect
import logging
import queue
import time
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from io import StringIO
from logging.handlers import BufferingHandler
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import structlog

from hassette.exceptions import HassetteBlockingIOWarning, WriteQueueUnavailableError
from hassette.logging_ import (
    DEQUEUE_TIMEOUT_SECONDS,
    PY_WARNINGS_LOGGER_NAME,
    HassetteQueueListener,
    LogPersistenceHandler,
)
from hassette.logging_setup import (
    _showwarning,  # pyright: ignore[reportPrivateUsage]
    enable_basic_logging,
)
from hassette.pipeline_counters import PipelineCounter, PipelineCounters
from tests.support.log_factories import make_log_record


def _enqueue_returning_false(coro: Coroutine[Any, Any, Any]) -> bool:
    """Stand in for a full DB write queue: refuse the coroutine and report the drop."""
    coro.close()
    return False


def _enqueue_raising_queue_unavailable(coro: Coroutine[Any, Any, Any]) -> bool:
    """Stand in for a shut-down DB service: refuse the coroutine and raise."""
    coro.close()
    raise WriteQueueUnavailableError("DB shut down")


def _make_dropping_db_service(
    enqueue_side_effect: Callable[[Coroutine[Any, Any, Any]], bool] = _enqueue_returning_false,
) -> MagicMock:
    """Return a db_service mock whose enqueue() refuses coroutines, so emitted records are dropped.

    Defaults to simulating a full queue (enqueue returns False). Pass
    _enqueue_raising_queue_unavailable to simulate a shut-down service instead.
    """
    db_service = MagicMock()
    db_service.insert_log_records = MagicMock(return_value=MagicMock())
    db_service.enqueue = MagicMock(side_effect=enqueue_side_effect)
    return db_service


@contextmanager
def _persistence_handler(
    db_service: MagicMock | None = None,
) -> Generator[tuple[LogPersistenceHandler, asyncio.AbstractEventLoop], None, None]:
    """Set up a LogPersistenceHandler with a throwaway event loop.

    Yields ``(handler, loop)``. One test (``test_flush_on_closed_loop_counts_dropped``)
    intentionally closes the loop before the contextmanager exits — the ``is_closed()``
    guard in ``finally`` tolerates that. Another test (``test_dequeue_timeout_triggers_flush_if_pending``)
    manages the loop entirely on its own because it also needs a ``HassetteQueueListener``.
    """
    loop = asyncio.new_event_loop()
    if db_service is None:
        db_service = _make_dropping_db_service()
    handler = LogPersistenceHandler(db_service, loop, PipelineCounters())
    try:
        yield handler, loop
    finally:
        if not loop.is_closed():
            loop.close()


def _emit_records(handler: LogPersistenceHandler, count: int) -> None:
    """Emit ``count`` synthetic log records into ``handler``."""
    for i in range(count):
        handler.emit(make_log_record(msg=f"msg{i}"))


def _dropped(handler: LogPersistenceHandler) -> int:
    """Records ``handler`` counted as never reaching the DB write queue."""
    return handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW)


class TestLogPersistenceHandlerBatching:
    """LogPersistenceHandler batches records and flushes at threshold."""

    def test_batch_flushes_at_batch_size_records(self) -> None:
        """Batch is flushed when it reaches BATCH_SIZE."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE)

            # enqueue() returns False → the whole batch is dropped after flush
            loop.run_until_complete(asyncio.sleep(0))
            assert _dropped(handler) == LogPersistenceHandler.BATCH_SIZE
            assert len(handler._batch) == 0

    def test_batch_does_not_flush_below_threshold(self) -> None:
        """Batch accumulates at one record below BATCH_SIZE without flushing."""
        db_service = MagicMock()
        db_service.enqueue = MagicMock(return_value=True)
        db_service.insert_log_records = MagicMock(return_value=MagicMock())
        with _persistence_handler(db_service) as (handler, _loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE - 1)

            assert _dropped(handler) == 0
            assert len(handler._batch) == LogPersistenceHandler.BATCH_SIZE - 1

    def test_flush_if_pending_drains_partial_batch(self) -> None:
        """flush_if_pending() drains a partial batch."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, 10)

            handler.flush_if_pending()
            loop.run_until_complete(asyncio.sleep(0))
            assert _dropped(handler) == 10
            assert len(handler._batch) == 0

    def test_drops_records_on_queue_full(self) -> None:
        """Records are counted as dropped when enqueue() returns False (queue full)."""
        with _persistence_handler() as (handler, loop):
            assert _dropped(handler) == 0

            _emit_records(handler, 100)

            handler.flush_if_pending()
            loop.run_until_complete(asyncio.sleep(0))
            assert _dropped(handler) == 100

    def test_batches_records_at_every_level(self) -> None:
        """The handler has no level floor of its own: a DEBUG record a logger emitted is stored (spec 148 D2)."""
        db_service = MagicMock()
        with _persistence_handler(db_service) as (handler, _loop):
            handler.emit(make_log_record(level=logging.DEBUG, msg="debug msg"))

            assert len(handler._batch) == 1

    def test_close_flushes_pending(self) -> None:
        """close() calls flush_if_pending() before closing."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, 5)

            handler.close()
            loop.run_until_complete(asyncio.sleep(0))
            assert _dropped(handler) == 5
            assert len(handler._batch) == 0

    def test_flush_on_closed_loop_counts_dropped(self) -> None:
        """_flush() with a closed event loop counts records as dropped instead of raising."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, 3)

            loop.close()
            handler.close()

            assert _dropped(handler) == 3
            assert len(handler._batch) == 0

    def test_drops_a_record_without_author_alone(self) -> None:
        """A record that skipped LogIdentityFilter is dropped on its own; it never reaches the batch.

        ``log_records.author`` is NOT NULL, so a NULL author in the batch would fail the whole insert.
        """
        with _persistence_handler() as (handler, _loop):
            stamped = make_log_record(lineno=1, msg="stamped")
            unstamped = make_log_record(lineno=2, msg="unstamped", author=None)

            with patch.object(handler, "handleError") as handle_error:
                handler.emit(unstamped)
                handler.emit(stamped)

            handle_error.assert_called_once_with(unstamped)
            assert [row["message"] for row in handler._batch] == ["stamped"]


class TestRecordCallSite:
    """``record_to_dict`` stores the file name and line of the code that logged, never a directory."""

    def test_stores_the_file_name_without_its_directory(self) -> None:
        record = make_log_record(pathname="/home/someone/apps/stair_lights.py", lineno=44)

        with _persistence_handler() as (handler, _loop):
            row = handler.record_to_dict(record)

        assert (row["file_name"], row["lineno"]) == ("stair_lights.py", 44)

    @pytest.mark.parametrize("log_name", ["stdlib", "structlog"])
    def test_names_the_callers_file_and_line(self, log_name: str) -> None:
        name = f"hassette.test_call_site.{log_name}"
        enable_basic_logging("INFO", stream=StringIO())
        # structlog's logger goes first: only a stdlib logger it creates knows to skip structlog's own frames.
        structlog_logger = structlog.stdlib.get_logger(name).bind() if log_name == "structlog" else None
        stdlib_logger = logging.getLogger(name)
        stdlib_logger.setLevel(logging.INFO)
        collected = BufferingHandler(capacity=10)
        stdlib_logger.addHandler(collected)
        logger = structlog_logger or stdlib_logger
        try:
            line = inspect.currentframe().f_lineno + 1  # pyright: ignore[reportOptionalMemberAccess]
            logger.info("here")
        finally:
            stdlib_logger.removeHandler(collected)
        [record] = collected.buffer
        record.author = "app"  # pyright: ignore[reportAttributeAccessIssue]

        with _persistence_handler() as (handler, _loop):
            row = handler.record_to_dict(record)

        assert (row["file_name"], row["lineno"]) == (Path(__file__).name, line)

    def test_captured_warning_names_where_it_was_raised(self) -> None:
        """The record is created inside Hassette's warning hook, which is not the line to report."""
        warnings_logger = logging.getLogger(PY_WARNINGS_LOGGER_NAME)
        collected = BufferingHandler(capacity=10)
        warnings_logger.addHandler(collected)
        try:
            _showwarning(UserWarning("careful"), UserWarning, "/home/someone/apps/stair_lights.py", 44)
        finally:
            warnings_logger.removeHandler(collected)
        [record] = collected.buffer
        record.author = "app"  # pyright: ignore[reportAttributeAccessIssue]

        with _persistence_handler() as (handler, _loop):
            row = handler.record_to_dict(record)

        assert (row["file_name"], row["lineno"], row["func_name"]) == ("stair_lights.py", 44, "")


class TestCapturedBlockingIOWarning:
    """Hassette's own blocking-IO warning stores one line, with its stack in the ``stack`` column."""

    STACK = 'Loop thread stack:\n  File "apps/door.py", line 3, in on_door (door)'

    def capture(self, warning: Warning) -> tuple[dict[str, Any], str]:
        """Send ``warning`` through Hassette's warning hook; return the stored row and the console output."""
        stream = StringIO()
        enable_basic_logging("INFO", log_format="console", stream=stream)
        warnings_logger = logging.getLogger(PY_WARNINGS_LOGGER_NAME)
        collected = BufferingHandler(capacity=10)
        warnings_logger.addHandler(collected)
        try:
            _showwarning(warning, type(warning), "/srv/hassette/core/loop_watchdog.py", 480)
        finally:
            warnings_logger.removeHandler(collected)
        [record] = collected.buffer
        record.author = "framework"  # pyright: ignore[reportAttributeAccessIssue]
        with _persistence_handler() as (handler, _loop):
            return handler.record_to_dict(record), stream.getvalue()

    def test_stores_one_line_and_the_stack_apart(self) -> None:
        row, console = self.capture(HassetteBlockingIOWarning("Event loop stalled", stack=self.STACK))

        assert row["message"] == "HassetteBlockingIOWarning: Event loop stalled"
        assert row["stack"] == self.STACK
        assert (row["file_name"], row["lineno"]) == ("loop_watchdog.py", 480)
        assert "Event loop stalled" in console
        assert self.STACK in console

    def test_without_a_stack_stores_one_line(self) -> None:
        row, _ = self.capture(HassetteBlockingIOWarning("Blocking I/O detected"))

        assert row["message"] == "HassetteBlockingIOWarning: Blocking I/O detected"
        assert row["stack"] is None

    def test_other_warnings_keep_their_origin_and_source_line(self) -> None:
        row, _ = self.capture(UserWarning("careful"))

        assert row["message"].startswith("/srv/hassette/core/loop_watchdog.py:480: UserWarning: careful")
        assert row["stack"] is None


class TestRecordLevelNormalization:
    """``record_to_dict`` stores the highest standard level at or below the record's number, or DEBUG below that."""

    @pytest.mark.parametrize(
        ("levelno", "levelname", "expected"),
        [
            (0, "NOTSET", "DEBUG"),
            (5, "TRACE", "DEBUG"),
            (logging.DEBUG, "DEBUG", "DEBUG"),
            (15, "VERBOSE", "DEBUG"),
            (logging.INFO, "INFO", "INFO"),
            (25, "SUCCESS", "INFO"),
            (35, "Level 35", "WARNING"),
            (logging.WARNING, "WARNING", "WARNING"),
            (logging.ERROR, "ERROR", "ERROR"),
            (45, "ALERT", "ERROR"),
            (logging.CRITICAL, "CRITICAL", "CRITICAL"),
            (60, "FATAL_PLUS", "CRITICAL"),
            # logging.addLevelName can rename a standard number; the row still gets the standard name
            (logging.INFO, "NOTE", "INFO"),
        ],
    )
    def test_level_comes_from_the_number(self, levelno: int, levelname: str, expected: str) -> None:
        record = make_log_record(level=levelno)
        record.levelname = levelname
        handler = LogPersistenceHandler(db_service=MagicMock(), loop=MagicMock(), counters=PipelineCounters())

        assert handler.record_to_dict(record)["level"] == expected


class TestLogPersistenceDropCountWithDB:
    """LogPersistenceHandler counts drops caused by DB queue-full backpressure."""

    def test_db_write_queue_drops_increments_on_db_shutdown(self) -> None:
        """When enqueue() raises WriteQueueUnavailableError (DB shut down), db_write_queue_drops increases."""
        db_service = _make_dropping_db_service(_enqueue_raising_queue_unavailable)
        with _persistence_handler(db_service) as (handler, loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE)

            loop.run_until_complete(asyncio.sleep(0))

            assert _dropped(handler) == LogPersistenceHandler.BATCH_SIZE


class TestDequeueTimeoutFlush:
    """HassetteQueueListener dequeue-timeout triggers flush_if_pending on idle."""

    def test_dequeue_timeout_triggers_flush_if_pending(self) -> None:
        """After DEQUEUE_TIMEOUT_SECONDS idle, the listener thread calls flush_if_pending on handlers."""
        # Does not use _persistence_handler: the loop must close after listener.stop()
        # but before assertions, which doesn't fit the contextmanager's finally cleanup.
        q: queue.Queue[logging.LogRecord] = queue.Queue()
        loop = asyncio.new_event_loop()
        db_service = _make_dropping_db_service()
        persistence = LogPersistenceHandler(db_service, loop, PipelineCounters())

        listener = HassetteQueueListener(q, persistence)
        listener.start()

        # Enqueue a single record (below BATCH_SIZE, won't auto-flush)
        q.put(make_log_record(level=logging.WARNING, msg="timeout test"))

        # Poll until the dequeue-timeout flush lands. The drop is counted inside a callback the
        # listener thread schedules onto ``loop``, so each iteration runs the loop briefly.
        deadline = time.monotonic() + DEQUEUE_TIMEOUT_SECONDS * 10
        try:
            while (
                persistence.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) < 1
                and time.monotonic() < deadline
            ):
                loop.run_until_complete(asyncio.sleep(0.01))
        finally:
            listener.stop()
            loop.run_until_complete(asyncio.sleep(0))
            loop.close()

        # The record was flushed by the timeout, then dropped (enqueue returns False)
        assert persistence.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 1, (
            f"dequeue-timeout flush did not happen within {DEQUEUE_TIMEOUT_SECONDS * 10:.1f}s"
        )
        assert len(persistence._batch) == 0
