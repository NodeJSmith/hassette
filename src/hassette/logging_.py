import asyncio
import copy
import itertools
import logging
import logging.handlers
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath
from typing import TYPE_CHECKING, Any, Literal

import structlog
import structlog.contextvars
from hassette_wire import LogAuthor

from hassette.const import HASSETTE_LOGGER_NAME
from hassette.context import CURRENT_EXECUTION_ID
from hassette.exceptions import WriteQueueUnavailableError
from hassette.logging_processors import (
    SEQ_ATTR,
    WARNING_CATEGORY_ATTR,
    WARNING_FILENAME_ATTR,
    persisted_exc_text,
    persisted_level,
    persisted_message,
    structlog_event_dict,
)
from hassette.utils.stack_frames import HASSETTE_PACKAGE_DIR

if TYPE_CHECKING:
    from hassette.core.database_service import DatabaseService

DEQUEUE_TIMEOUT_SECONDS = 0.2

# logging.captureWarnings(True) routes warnings.warn(...) calls (e.g.
# HassetteBlockingIOWarning) to this logger. It must stay wired to the same handlers
# as HASSETTE_LOGGER_NAME — see install_warning_capture() in logging_setup.py and LoggingService in
# logging_service.py, which keep both loggers in sync through both phases of the logging model.
PY_WARNINGS_LOGGER_NAME = "py.warnings"
LOGGER_NAMES = (HASSETTE_LOGGER_NAME, PY_WARNINGS_LOGGER_NAME)

# Names LoggingConfig.extra_loggers may not contain. Two distinct hazards:
# - HASSETTE_LOGGER_NAME/PY_WARNINGS_LOGGER_NAME (LOGGER_NAMES) are already managed outright by
#   enable_basic_logging()/LoggingService — letting a user re-adopt them via extra_loggers would
#   silently override level/handler wiring the framework depends on (e.g. py.warnings must stay
#   independent of log_level — see install_warning_capture() in logging_setup.py).
# - "root" is Python's stdlib special case for the process-global root logger:
#   logging.getLogger("root") returns the same object as logging.getLogger() — the identical
#   trap that makes an empty string do this too (see LoggingConfig.extra_loggers' docstring).
#   Adopting it would clear the root logger's handlers process-wide and route every propagating
#   logger through Hassette's pipeline, not just reconfigure one named logger.
# Enforced in LoggingConfig.reject_reserved_logger_name (config/models.py); this is the single
# source of truth both that validator and this module read from.
RESERVED_EXTRA_LOGGER_NAMES = frozenset({*LOGGER_NAMES, "root"})

# Top-level packages whose loggers and warning classes are Hassette's own (the workspace members ship in lockstep).
FRAMEWORK_PACKAGE_NAMES = frozenset({"hassette", "hassette_wire", "hassette_client"})

_LOG_IDENTITY_ATTR = "_hassette_log_identity"
# Set by LogIdentityFilter on every record it resolves, so a second pass leaves the record alone.
_IDENTITY_RESOLVED_ATTR = "_hassette_identity_resolved"

LogFormat = Literal["auto", "console", "compact", "json"]


def _extract_correlation_attrs(record: logging.LogRecord) -> dict[str, Any]:
    """Extract the identity and correlation attributes the handler filters stamped on a LogRecord."""
    return {
        "app_key": getattr(record, "app_key", None),
        # Read directly: LogIdentityFilter stamps every record, and log_records.author is NOT NULL. A record
        # that skipped the filter raises AttributeError here, which LogPersistenceHandler.emit routes to
        # handleError, so it fails alone instead of failing the whole batch insert.
        "author": record.author,  # pyright: ignore[reportAttributeAccessIssue]
        "execution_id": getattr(record, "execution_id", None),
        "instance_name": getattr(record, "instance_name", None),
        "seq": getattr(record, SEQ_ATTR, 0),
    }


class LogCaptureHandler(logging.Handler):
    """Captures log records and broadcasts a hint to WS clients.

    A hint promises the frontend a fetchable record, so hints follow what ``LogPersistenceHandler``
    actually persists: every record it receives, whatever its level. ``LoggingService`` turns hints off
    (``hints_enabled``) when the persistence handler couldn't be created, since no hint could then be
    followed by a successful fetch.

    Hints are coalesced: while one is scheduled and hasn't run yet, further records send none, since a hint only
    tells clients to refetch and the pending one's refetch already covers them. A burst of lines therefore costs the
    event loop at most one pending broadcast, not one per line, and the hint's ``timestamp`` is that of the burst's
    first record.
    """

    _broadcast_fn: Callable[[dict], None] | None
    _loop: asyncio.AbstractEventLoop | None
    hints_enabled: bool
    """False when nothing persists, so no hint is sent; set by ``LoggingService.on_initialize()``."""

    shutting_down: bool

    _hint_pending: bool
    """Set on the emitting thread when a hint is scheduled. Only the scheduled callback clears it, on the loop, just
    before the broadcast; a failed schedule or a re-wired loop resets it."""

    def __init__(self) -> None:
        super().__init__()
        self._broadcast_fn = None
        self._loop = None
        self.shutting_down = False
        self.hints_enabled = True
        self._hint_pending = False

    def set_broadcast(self, fn: Callable[[dict], None], loop: asyncio.AbstractEventLoop) -> None:
        """Called by RuntimeQueryService after initialization to wire up WS broadcast."""
        self._broadcast_fn = fn
        self._loop = loop
        self._hint_pending = False

    def emit(self, record: logging.LogRecord) -> None:
        """Schedule a ``log_hint`` broadcast on the event loop for ``record``, unless one is already pending.

        Does nothing while shutting down, before ``set_broadcast`` has wired a running loop, or while
        hints are disabled.
        """
        if self.shutting_down or not self.hints_enabled or self._hint_pending:
            return
        if self._broadcast_fn and self._loop and self._loop.is_running():
            fn = self._broadcast_fn
            loop = self._loop
            # LogHintWsMessage carries no log data — clients fetch the new record via the REST API; building
            # the full record here (message formatting, traceback rendering) is avoided.
            payload = {"type": "log_hint", "timestamp": record.created}

            def _send_hint() -> None:
                # Cleared before the broadcast, so a record emitted from here on schedules a new hint;
                # one emitted earlier is already covered by this hint's refetch.
                self._hint_pending = False
                fn(payload)

            self._hint_pending = True
            try:
                loop.call_soon_threadsafe(_send_hint)
            except RuntimeError:
                # The loop closed after the is_running() check; the callback that would clear the flag never runs.
                self._hint_pending = False


@dataclass(frozen=True)
class LogIdentity:
    """Who wrote a logger's lines, and which app instance owns it.

    Fixed on a logger object when its resource builds it (``set_logger_identity``). An owner of
    ``None`` means the logger belongs to no app, so its lines take their subject from bound
    context instead.
    """

    author: LogAuthor
    app_key: str | None = None
    instance_name: str | None = None


def set_logger_identity(logger: logging.Logger, identity: LogIdentity) -> None:
    """Fix ``identity`` on ``logger``, replacing any identity a previous resource left there."""
    setattr(logger, _LOG_IDENTITY_ATTR, identity)


def apply_log_level(logger: logging.Logger, level: str | int, owner_name: str) -> None:
    """Set ``logger``'s level, falling back to INFO (and saying so) when ``level`` is invalid."""
    try:
        logger.setLevel(level)
    except (ValueError, TypeError) as exc:
        logger.error("Invalid log level %r for %s; falling back to INFO: %s", level, owner_name, exc)
        logger.setLevel(logging.INFO)


def get_logger_identity(logger: logging.Logger) -> LogIdentity | None:
    """Return the identity on ``logger`` or its nearest identified ancestor, or None."""
    current: logging.Logger | None = logger
    while current is not None:
        identity = getattr(current, _LOG_IDENTITY_ATTR, None)
        if identity is not None:
            return identity
        current = current.parent
    return None


def namespace_author(logger_name: str) -> LogAuthor:
    """Author for a logger nothing identified: framework under a ``FRAMEWORK_PACKAGE_NAMES`` package, app otherwise."""
    return "framework" if logger_name.partition(".")[0] in FRAMEWORK_PACKAGE_NAMES else "app"


def warning_author(category: type[Warning] | None, filename: str | None) -> LogAuthor:
    """Author for a captured warning: framework for Hassette's warning classes or a warning raised in hassette."""
    if category is not None and category.__module__.partition(".")[0] in FRAMEWORK_PACKAGE_NAMES:
        return "framework"
    if filename and PurePath(filename).is_relative_to(HASSETTE_PACKAGE_DIR):
        return "framework"
    return "app"


def _record_logger(record: logging.LogRecord) -> logging.Logger | None:
    # Look the logger up without creating one: a record can name a logger nobody registered
    # (LogRecord built by hand, or replayed from another process).
    logger = logging.Logger.manager.loggerDict.get(record.name)
    return logger if isinstance(logger, logging.Logger) else None


class LogIdentityFilter(logging.Filter):
    """Stamps each record's author and subject from the logger that wrote it.

    Attached to both output paths: the console stream handler ``enable_basic_logging`` installs
    (Phase 1, before the resource tree exists) and the queue handler ``LoggingService`` swaps in
    (Phase 2), so both phases see the same identity. The writing logger's owner wins over bound
    context; an ownerless logger (shared services, user module loggers, libraries) takes its subject
    from an ``app_key`` passed in ``extra=``, else from context.

    Idempotent: Phase 2 moves the stream handler under the queue listener, whose thread has no
    bound context, so a record this filter already resolved on the caller's thread is left alone.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Stamp the record's author and subject (``app_key``, ``instance_name``) once.

        The subject comes from the writing logger's owner, else from an ``app_key`` the call passed in ``extra=``
        (pass ``instance_name`` with it; the pair is taken together, never mixed with context), else from bound
        context.

        Returns:
            Always True; this filter annotates records and never drops them.
        """
        if getattr(record, _IDENTITY_RESOLVED_ATTR, False):
            return True
        setattr(record, _IDENTITY_RESOLVED_ATTR, True)

        logger = _record_logger(record)
        identity = get_logger_identity(logger) if logger is not None else None

        if identity is not None:
            author = identity.author
        elif record.name == PY_WARNINGS_LOGGER_NAME:
            author = warning_author(
                getattr(record, WARNING_CATEGORY_ATTR, None), getattr(record, WARNING_FILENAME_ATTR, None)
            )
        else:
            author = namespace_author(record.name)
        record.author = author  # pyright: ignore[reportAttributeAccessIssue]

        if identity is not None and identity.app_key is not None:
            record.app_key = identity.app_key  # pyright: ignore[reportAttributeAccessIssue]
            record.instance_name = identity.instance_name  # pyright: ignore[reportAttributeAccessIssue]
        elif getattr(record, "app_key", None) is not None:
            # An ownerless logger naming its subject with ``extra=`` (a shared service logging about one instance)
            # keeps it: the call site knows the subject better than whatever context happens to be bound.
            record.instance_name = getattr(record, "instance_name", None)  # pyright: ignore[reportAttributeAccessIssue]
        else:
            ctx = structlog.contextvars.get_contextvars()
            record.app_key = ctx.get("app_key")  # pyright: ignore[reportAttributeAccessIssue]
            record.instance_name = ctx.get("instance_name")  # pyright: ignore[reportAttributeAccessIssue]
        return True


class CorrelationFilter(logging.Filter):
    """Stamps correlation IDs and seq on log records before they leave the calling context.

    Attached to the ``QueueHandler`` (not the logger) so it runs for records propagated from
    child loggers. Reads context vars in the calling thread before the background-thread handoff.

    Stamps:
        - ``execution_id``: from ``CURRENT_EXECUTION_ID`` context var.
        - ``execution_kind``, ``listener_id``, ``job_id``: from structlog context vars
          (bound by command_executor dispatch points).
        - ``seq``: monotonic sequence number for ordering within a session.

    Author and subject are ``LogIdentityFilter``'s job.
    """

    _seq: itertools.count

    def __init__(self) -> None:
        super().__init__()
        self._seq = itertools.count(1)

    def filter(self, record: logging.LogRecord) -> bool:
        """Stamp the execution ID, execution kind, listener and job IDs, and the next ``seq`` on the record.

        Returns:
            Always True; this filter annotates records and never drops them.
        """
        ctx = structlog.contextvars.get_contextvars()
        record.execution_id = CURRENT_EXECUTION_ID.get(None)  # pyright: ignore[reportAttributeAccessIssue]
        record.execution_kind = ctx.get("execution_kind")  # pyright: ignore[reportAttributeAccessIssue]
        record.listener_id = ctx.get("listener_id")  # pyright: ignore[reportAttributeAccessIssue]
        record.job_id = ctx.get("job_id")  # pyright: ignore[reportAttributeAccessIssue]
        setattr(record, SEQ_ATTR, next(self._seq))
        return True


class HassetteQueueHandler(logging.handlers.QueueHandler):
    """QueueHandler that counts records dropped when the bounded log queue is full.

    The stdlib handler routes ``queue.Full`` into ``handleError()``, which loses the drop.
    Counting it here lets operators tell log-queue saturation (tune ``log_queue_max``) apart
    from DB-write-queue saturation, which ``LogPersistenceHandler`` counts separately.
    """

    def __init__(self, queue: queue.Queue[logging.LogRecord]) -> None:
        super().__init__(queue)
        self._dropped = 0
        self._dropped_lock = threading.Lock()

    @property
    def log_queue_drops(self) -> int:
        """Cumulative count of records dropped because the log queue was full."""
        with self._dropped_lock:
            return self._dropped

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        """Queue a copy of the record with a stdlib caller's message args merged in, and nothing else rendered.

        The stdlib ``prepare()`` renders the whole record so it can cross a process boundary. This queue
        never leaves the process, and rendering here would fold the stack and traceback into the message
        and stringify a structlog-native event dict. Anything that depends on the caller's frame is already
        resolved: stdlib captures ``exc_info`` and ``stack_info`` when it creates the record, and the native
        chain runs ``StackInfoRenderer`` and ``resolve_exc_info``. Args are merged now so an argument mutated
        after the call can't change the logged message. A native event dict's values are not copied: an object
        the caller mutates right after logging it can render with the later value.
        """
        record = copy.copy(record)  # other handlers on the caller's side still hold the original
        if structlog_event_dict(record) is None:  # a native record has no args, and getMessage() would stringify it
            record.msg, record.args = record.getMessage(), None
        return record

    def enqueue(self, record: logging.LogRecord) -> None:
        """Put the record on the queue without blocking, counting it as dropped when the queue is full."""
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            with self._dropped_lock:
                self._dropped += 1


class HassetteQueueListener(logging.handlers.QueueListener):
    """QueueListener with dequeue-timeout for periodic batch flushing.

    The default QueueListener blocks forever on dequeue(). This subclass adds a timeout
    so the listener thread periodically wakes up and flushes partial batches in handlers that
    support ``flush_if_pending()``.
    """

    def dequeue(self, block: bool) -> logging.LogRecord:
        """Return the next record, waiting at most ``DEQUEUE_TIMEOUT_SECONDS`` when ``block`` is set.

        Raises:
            queue.Empty: When no record arrives in time, which makes ``_monitor`` flush partial batches.
        """
        return self.queue.get(block=block, timeout=DEQUEUE_TIMEOUT_SECONDS)  # pyright: ignore[reportCallIssue]

    def enqueue_sentinel(self) -> None:
        """Put the stop sentinel with a blocking put, so it is delivered even when the bounded queue is full."""
        # Blocking put — put_nowait raises queue.Full on a bounded queue during burst logging,
        # preventing sentinel delivery and hanging thread.join() in stop().
        self.queue.put(self._sentinel)  # pyright: ignore[reportAttributeAccessIssue]

    # Stdlib QueueListener._monitor plus the flush_if_pending call on queue.Empty. Re-diff it against
    # logging.handlers.QueueListener._monitor when the supported Python range changes.
    def _monitor(self) -> None:
        log_queue = self.queue
        has_task_done = hasattr(log_queue, "task_done")
        while True:
            try:
                record = self.dequeue(True)
                if record is self._sentinel:  # pyright: ignore[reportAttributeAccessIssue]
                    if has_task_done:
                        log_queue.task_done()  # pyright: ignore[reportAttributeAccessIssue]
                    break
                self.handle(record)
                if has_task_done:
                    log_queue.task_done()  # pyright: ignore[reportAttributeAccessIssue]
            except queue.Empty:
                for handler in self.handlers:
                    if hasattr(handler, "flush_if_pending"):
                        handler.flush_if_pending()  # pyright: ignore[reportAttributeAccessIssue]


class LogPersistenceHandler(logging.Handler):
    """Batches log records for async DB persistence.

    Receives ``db_service`` and ``loop`` at construction — ready to persist immediately.
    """

    _db_service: "DatabaseService"
    _loop: asyncio.AbstractEventLoop
    _batch: list[dict]
    _dropped: int

    BATCH_SIZE: int = 50

    def __init__(
        self,
        db_service: "DatabaseService",
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        super().__init__()
        self._db_service = db_service
        self._loop = loop
        self._batch = []
        self._dropped = 0
        self._dropped_lock = threading.Lock()

    @property
    def db_write_queue_drops(self) -> int:
        """Cumulative count of records dropped because the DB write queue was full or gone."""
        with self._dropped_lock:
            return self._dropped

    def emit(self, record: logging.LogRecord) -> None:
        """Add ``record`` to the batch, flushing once it reaches ``BATCH_SIZE``.

        Every record that reaches this handler is stored: there is no persistence floor apart from the
        loggers' own levels. A record that fails to convert is routed to ``handleError`` and left out of the batch.
        """
        try:
            row = self.record_to_dict(record)
        except Exception:
            self.handleError(record)
            return
        self._batch.append(row)
        if len(self._batch) >= self.BATCH_SIZE:
            self._flush()

    def flush_if_pending(self) -> None:
        """Flush the current batch to the DB write queue if it holds any records."""
        if self._batch:
            self._flush()

    def _flush(self) -> None:
        batch = self._batch
        self._batch = []

        def _do_enqueue() -> None:
            try:
                if not self._db_service.enqueue(self._db_service.insert_log_records(batch)):
                    self.record_drop(len(batch))
            except WriteQueueUnavailableError:
                self.record_drop(len(batch))

        try:
            self._loop.call_soon_threadsafe(_do_enqueue)
        except RuntimeError:
            self.record_drop(len(batch))

    def record_drop(self, count: int) -> None:
        """Add ``count`` records to the cumulative drop count."""
        with self._dropped_lock:
            self._dropped += count

    def record_to_dict(self, record: logging.LogRecord) -> dict[str, Any]:
        """Convert a record into a ``log_records`` row, including its identity and correlation attributes.

        Raises:
            AttributeError: If the record has no ``author``, meaning ``LogIdentityFilter`` never ran on it.
        """
        return {
            "timestamp": record.created,
            "level": persisted_level(record),
            "logger_name": record.name,
            "func_name": record.funcName or "",
            "lineno": record.lineno,
            "message": persisted_message(record),
            "exc_info": persisted_exc_text(record),
            **_extract_correlation_attrs(record),
        }

    def close(self) -> None:
        """Flush any batched records, then close the handler.

        The flush only schedules the DB write; it may not run if the event loop is already stopping.
        """
        # LoggingService.on_shutdown() flushes pending records before stopping.
        self.flush_if_pending()
        super().close()
