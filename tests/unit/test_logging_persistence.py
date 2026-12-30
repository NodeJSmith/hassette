"""Tests for LogPersistenceHandler batching/flush and the dequeue-timeout flush path.

Complements test_logging_setup.py (renderers, basic logging, noisy-library suppression),
test_logging_correlation.py (correlation filter, seq, execution_id), and
test_logging_capture_handler.py (LogCaptureHandler, queue handler pipeline).
"""

import asyncio
import logging
import queue
import time
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hassette.exceptions import WriteQueueUnavailableError
from hassette.logging_ import DEQUEUE_TIMEOUT_SECONDS, HassetteQueueListener, LogPersistenceHandler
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


class TestLogPersistenceHandlerBatching:
    """LogPersistenceHandler batches records and flushes at threshold."""

    def test_batch_flushes_at_batch_size_records(self) -> None:
        """Batch is flushed when it reaches BATCH_SIZE."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE)

            # enqueue() returns False → the whole batch is dropped after flush
            loop.run_until_complete(asyncio.sleep(0))
            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == LogPersistenceHandler.BATCH_SIZE
            assert len(handler._batch) == 0

    def test_batch_does_not_flush_below_threshold(self) -> None:
        """Batch accumulates at one record below BATCH_SIZE without flushing."""
        db_service = MagicMock()
        db_service.enqueue = MagicMock(return_value=True)
        db_service.insert_log_records = MagicMock(return_value=MagicMock())
        with _persistence_handler(db_service) as (handler, _loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE - 1)

            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 0
            assert len(handler._batch) == LogPersistenceHandler.BATCH_SIZE - 1

    def test_flush_if_pending_drains_partial_batch(self) -> None:
        """flush_if_pending() drains a partial batch."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, 10)

            handler.flush_if_pending()
            loop.run_until_complete(asyncio.sleep(0))
            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 10
            assert len(handler._batch) == 0

    def test_drops_records_on_queue_full(self) -> None:
        """Records are counted as dropped when enqueue() returns False (queue full)."""
        with _persistence_handler() as (handler, loop):
            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 0

            _emit_records(handler, 100)

            handler.flush_if_pending()
            loop.run_until_complete(asyncio.sleep(0))
            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 100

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
            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 5
            assert len(handler._batch) == 0

    def test_flush_on_closed_loop_counts_dropped(self) -> None:
        """_flush() with a closed event loop counts records as dropped instead of raising."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, 3)

            loop.close()
            handler.close()

            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == 3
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

    def test_db_write_queue_drops_increments_on_enqueue_failure(self) -> None:
        """When enqueue() returns False (queue full), db_write_queue_drops increases."""
        with _persistence_handler() as (handler, loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE)

            loop.run_until_complete(asyncio.sleep(0))

            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == LogPersistenceHandler.BATCH_SIZE

    def test_db_write_queue_drops_increments_on_db_shutdown(self) -> None:
        """When enqueue() raises WriteQueueUnavailableError (DB shut down), db_write_queue_drops increases."""
        db_service = _make_dropping_db_service(_enqueue_raising_queue_unavailable)
        with _persistence_handler(db_service) as (handler, loop):
            _emit_records(handler, LogPersistenceHandler.BATCH_SIZE)

            loop.run_until_complete(asyncio.sleep(0))

            assert handler.counters.get(PipelineCounter.LOG_DB_WRITE_QUEUE_OVERFLOW) == LogPersistenceHandler.BATCH_SIZE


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
