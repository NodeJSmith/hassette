"""Phase 1 of the two-phase logging model: synchronous console logging, set up before the Resource tree exists.

``LogIdentityFilter`` and the handlers, filters and identity code of Phase 2 live in ``hassette.logging_``;
``LoggingService`` builds the async pipeline from them.
"""

import logging
import sys
import threading
import warnings
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO, Any, TextIO

import structlog
import structlog.contextvars
import structlog.processors
import structlog.stdlib
from hassette_wire import LogLevel

from hassette.const import HASSETTE_LOGGER_NAME
from hassette.exceptions import HassetteBlockingIOWarning
from hassette.logging_ import PY_WARNINGS_LOGGER_NAME, LogFormat, LogIdentityFilter
from hassette.logging_processors import (
    WARNING_CATEGORY_ATTR,
    WARNING_FILENAME_ATTR,
    WARNING_LINENO_ATTR,
    add_execution_id,
    console_identity,
    console_renderer,
    extract_record_fields,
    log_with_stack,
    record_timestamper,
    resolve_exc_info,
    stack_info_to_stack,
)

# Processors both structlog-native and stdlib records run through before anything else.
SHARED_PROCESSORS = (
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
)

# Third-party loggers enable_basic_logging() quiets, because their output isn't useful at Hassette's log levels.
NOISY_LOGGER_LEVELS: dict[str, int] = {
    "requests": logging.WARNING,
    "urllib3": logging.WARNING,
    "aiohttp.access": logging.WARNING,
    "httpx2": logging.WARNING,
    "asyncio": logging.ERROR,
}


@dataclass(frozen=True)
class _ExtraLoggerSnapshot:
    """The pre-Hassette state of a ``LoggingConfig.extra_loggers`` name.

    Captured once, the first time a given name is ever adopted in this process, before
    ``_reset_logger`` touches it — so it can be restored exactly if a later
    ``enable_basic_logging()`` call (a second ``Hassette()`` constructed in the same process
    with a different or empty ``extra_loggers`` list) stops configuring that name.
    """

    level: int
    propagate: bool
    disabled: bool
    handlers: list[logging.Handler]
    # logging.Filterer.filters is list[Filter | Callable[[LogRecord], bool]] — a plain `list`
    # of that union is invariant against stdlib's own private type alias, so pyright rejects
    # round-tripping it through logger.filters either direction. Any: we only ever store and
    # replay this list verbatim, never inspect its contents.
    filters: list[Any]


# Module-level, not instance state: it tracks drift between separate enable_basic_logging() calls
# made by successive Hassette() instances in one process, which no single instance could own.
# Not safe for concurrent enable_basic_logging() calls; the diff-and-restore sequence is unlocked.
# Keyed by logger name. An entry lives only from a name's adoption until its restore, which is why
# _restore_extra_logger() pops it: a later re-adoption snapshots the logger as it is at that moment.
_extra_logger_snapshots: dict[str, _ExtraLoggerSnapshot] = {}
# The extra logger names currently attached to Hassette's pipeline, as of the most recent
# enable_basic_logging() call. Diffed against the next call's list to detect names that were
# dropped and need restoring.
_adopted_extra_loggers: set[str] = set()


def _snapshot_extra_logger(name: str) -> None:
    """Record ``name``'s current state as its restore target, if not already recorded."""
    if name in _extra_logger_snapshots:
        return
    logger = logging.getLogger(name)
    _extra_logger_snapshots[name] = _ExtraLoggerSnapshot(
        level=logger.level,
        propagate=logger.propagate,
        disabled=logger.disabled,
        handlers=list(logger.handlers),
        filters=list(logger.filters),
    )


def _restore_extra_logger(name: str) -> None:
    """Reset ``name`` back to its snapshotted pre-Hassette state.

    ``logger.handlers.clear()`` (in ``_reset_logger``) never closes the handlers it drops, so
    the original handler objects are still open and safe to reattach here. Pops the snapshot
    once replayed — see the comment on ``_extra_logger_snapshots`` for why.
    """
    snapshot = _extra_logger_snapshots.pop(name, None)
    if snapshot is None:
        return
    logger = logging.getLogger(name)
    logger.setLevel(snapshot.level)
    logger.propagate = snapshot.propagate
    logger.disabled = snapshot.disabled
    logger.handlers = list(snapshot.handlers)
    logger.filters = list(snapshot.filters)


def _reset_logger(name: str, level: int | str) -> logging.Logger:
    """Return the named logger cleared of handlers/filters, non-propagating, at ``level``.

    Called on ``HASSETTE_LOGGER_NAME`` and ``PY_WARNINGS_LOGGER_NAME``, which Hassette owns
    outright, and on every configured ``LoggingConfig.extra_loggers`` name, which it does not —
    an extra logger that already had its own handler (e.g. a library-installed ``FileHandler``)
    loses it here, in exchange for joining Hassette's structured pipeline instead.

    Also clears ``disabled`` — a very common gotcha for third-party loggers specifically,
    since ``logging.config.dictConfig()`` defaults to ``disable_existing_loggers=True`` and
    disables every logger that existed before it ran. ``Logger.handle()`` no-ops entirely on a
    disabled logger regardless of level or attached handlers, so leaving this set would make
    extra_loggers silently do nothing for exactly the kind of logger it's meant to adopt.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    logger.disabled = False
    logger.handlers.clear()
    logger.filters.clear()
    return logger


def _showwarning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: TextIO | None = None,
    line: str | None = None,
) -> None:
    """``warnings.showwarning`` replacement that logs to ``py.warnings`` with the warning's origin.

    Mirrors stdlib ``logging._showwarning`` (installed by ``logging.captureWarnings``), adding the
    category, source file and line to the record so ``LogIdentityFilter`` can tell Hassette's warnings
    from the app's and the stored line points at the warning's origin.

    A ``HassetteBlockingIOWarning`` is logged as one line, with its stack in the record's ``stack_info``. Its
    file and line are Hassette's own ``warnings.warn`` call, so they stay out of the message, as does that
    call's source line.
    """
    original = logging._warnings_showwarning  # pyright: ignore[reportAttributeAccessIssue]
    if file is not None:
        if original is not None:
            original(message, category, filename, lineno, file, line)
        return
    if isinstance(message, HassetteBlockingIOWarning):
        text, stack = f"{category.__name__}: {message.summary}", message.stack
    else:
        text, stack = warnings.formatwarning(message, category, filename, lineno, line), None
    log_with_stack(
        logging.getLogger(PY_WARNINGS_LOGGER_NAME),
        logging.WARNING,
        "%s",
        text,
        stack=stack,
        extra={WARNING_CATEGORY_ATTR: category, WARNING_FILENAME_ATTR: filename, WARNING_LINENO_ATTR: lineno},
    )


def build_formatter(log_format: LogFormat, use_json: bool, timestamp_fmt: str) -> structlog.stdlib.ProcessorFormatter:
    """Build the formatter that renders both structlog-native and stdlib records.

    Args:
        log_format: The requested format; only tells ``"compact"`` apart from ``"console"``.
        use_json: Render each record as a JSON object instead of a console line.
        timestamp_fmt: ``strftime`` format, or ``"iso"``, for a stdlib record's timestamp.
    """
    if use_json:
        # JSONRenderer can't serialize an exc_info tuple; the console renderers format it themselves.
        output_processors: list = [structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
    else:
        output_processors = [console_identity, console_renderer(compact=log_format == "compact")]

    return structlog.stdlib.ProcessorFormatter(
        # Runs on the log queue's listener thread in Phase 2, so the time comes from the record, not the clock.
        foreign_pre_chain=[*SHARED_PROCESSORS, record_timestamper(timestamp_fmt), add_execution_id],
        processors=[
            extract_record_fields,
            stack_info_to_stack,
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            *output_processors,
        ],
    )


def install_warning_capture(handler: logging.Handler) -> None:
    """Route ``warnings.warn(...)`` messages into the log pipeline through ``handler``.

    ``py.warnings`` gets the same handler as ``hassette`` — otherwise captured warnings (e.g.
    ``HassetteBlockingIOWarning``) reach a logger with no handlers of its own and, via
    propagation to root's unformatted lastResort handler, bypass the console formatter and
    never reach the capture/persistence pipeline. Its level is fixed at WARNING rather than
    ``log_level``: captureWarnings always emits at WARNING, so that's the only threshold that
    has any effect, and this must stay independent of ``log_level`` so raising ``log_level`` to
    reduce noise can't silently suppress ``HassetteBlockingIOWarning`` too —
    ``BlockingIOBehavior.IGNORE`` is the intended lever for that.
    ``LoggingService.on_initialize()``/``on_shutdown()`` (Phase 2) mirror this same wiring for
    the async pipeline.

    ``_showwarning`` then replaces stdlib's capture hook so each record carries the warning's
    category and source file for ``LogIdentityFilter``. It must run after
    ``captureWarnings(True)``, which saves the original showwarning that ``_showwarning`` and
    ``captureWarnings(False)`` fall back to. It's assigned unconditionally because
    ``captureWarnings(True)`` is a no-op when capture is already on.
    """
    logging.captureWarnings(True)
    warnings.showwarning = _showwarning
    warnings_logger = _reset_logger(PY_WARNINGS_LOGGER_NAME, logging.WARNING)
    warnings_logger.addHandler(handler)


def sync_extra_loggers(names: Iterable[str]) -> None:
    """Snapshot each newly configured extra logger and restore the ones no longer configured.

    Does not attach anything: the caller attaches them after ``quiet_noisy_loggers()``. Must run
    before ``quiet_noisy_loggers()``: a name that is *also* one of ``NOISY_LOGGER_LEVELS`` (e.g.
    ``"requests"``) would otherwise have its restore target permanently corrupted to the
    suppression default (WARNING) instead of whatever it actually was before this process touched
    it, the first time it's snapshotted.

    A name previously adopted by an earlier ``enable_basic_logging()`` call (a different
    ``Hassette()`` constructed earlier in this same process) that is not in ``names`` is restored
    to its pre-Hassette state rather than left attached to a now-orphaned handler — see
    ``_restore_extra_logger``.
    """
    new_extra_loggers = set(names)
    for name in new_extra_loggers:
        _snapshot_extra_logger(name)

    for dropped_name in _adopted_extra_loggers - new_extra_loggers:
        _restore_extra_logger(dropped_name)
    _adopted_extra_loggers.clear()
    _adopted_extra_loggers.update(new_extra_loggers)


def quiet_noisy_loggers() -> None:
    """Raise the level of overly verbose library loggers (``NOISY_LOGGER_LEVELS``)."""
    for noisy_name, noisy_level in NOISY_LOGGER_LEVELS.items():
        logging.getLogger(noisy_name).setLevel(noisy_level)


def enable_basic_logging(
    log_level: LogLevel,
    *,
    log_format: LogFormat = "auto",
    stream: IO[str] | None = None,
    extra_loggers: tuple[str, ...] | None = None,
) -> logging.StreamHandler:
    """Set up synchronous console-only structured logging.

    Phase 1 of the two-phase logging model: configures structlog and attaches a
    synchronous ``StreamHandler`` directly to the ``hassette`` logger. No queue,
    no background thread, no persistence. Available immediately — before the
    Resource tree exists.

    ``LoggingService.on_initialize()`` upgrades to the full async pipeline in Phase 2.

    Args:
        log_level: Minimum log level for the hassette logger.
        log_format: Output format selection.
            ``"console"`` always uses ConsoleRenderer (colored human-readable, one identity column).
            ``"compact"`` is ``"console"`` with a time-only timestamp and no level padding.
            ``"json"`` always uses JSONRenderer (one JSON object per line).
            ``"auto"`` checks ``stream.isatty()`` (defaults to ``sys.stdout``); it never picks ``"compact"``.
        stream: Output stream. Defaults to ``sys.stdout``.
        extra_loggers: Additional logger names (outside the ``hassette.`` tree) to attach to
            this same pipeline — see ``LoggingConfig.extra_loggers``. Each is reset and wired
            identically to the ``hassette`` logger itself.

    Returns:
        The StreamHandler attached to the hassette logger. Stored on Hassette and
        passed to LoggingService for the Phase 2 sync→async swap.
    """
    out: IO[str] = stream if stream is not None else sys.stdout

    use_json = not out.isatty() if log_format == "auto" else log_format == "json"

    # The compact format is read live on narrow screens, where the date is noise.
    timestamp_fmt = "%H:%M:%S" if log_format == "compact" else "iso"

    structlog.configure(
        processors=[
            *SHARED_PROCESSORS,
            # Stamps the current time, which is the caller's time only in the native chain. A stdlib record is
            # stamped from its own creation time instead (see foreign_pre_chain in build_formatter).
            structlog.processors.TimeStamper(fmt=timestamp_fmt, utc=False),
            add_execution_id,
            # Native chain only: it runs in the caller's frame, and the formatter runs on the log queue's
            # listener thread in Phase 2. Stdlib records capture their stack and exception at creation;
            # stack_info_to_stack moves the stack to the same ``stack`` key.
            structlog.processors.StackInfoRenderer(),
            resolve_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = build_formatter(log_format, use_json, timestamp_fmt)

    logger = _reset_logger(HASSETTE_LOGGER_NAME, log_level)

    stream_handler = logging.StreamHandler(out)
    stream_handler.setLevel(logging.NOTSET)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(LogIdentityFilter())
    logger.addHandler(stream_handler)

    install_warning_capture(stream_handler)

    sync_extra_loggers(extra_loggers or ())
    # Before the extra_loggers loop below, so that explicitly opting one of these names into
    # extra_loggers (e.g. extra_loggers=["requests"] with log_level="DEBUG") always wins.
    quiet_noisy_loggers()

    # Attach any app-author-configured extra logger names (LoggingConfig.extra_loggers) to
    # the same handler, formatter, and level as the hassette logger — lets a logger outside
    # the "hassette." tree opt into structured logging without renaming into that namespace.
    # LoggingService.on_initialize()/on_shutdown() (Phase 2) mirror this same wiring.
    for extra_name in extra_loggers or []:
        extra_logger = _reset_logger(extra_name, log_level)
        extra_logger.addHandler(stream_handler)

    sys.excepthook = lambda *args: logging.getLogger().error("Uncaught exception", exc_info=args)
    threading.excepthook = lambda args: logging.getLogger().error(
        "Uncaught thread exception",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),  # pyright: ignore[reportArgumentType]
    )

    return stream_handler
