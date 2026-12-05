"""The one failure channel: every absorbed failure is logged here once and handed to ``Hassette.failure_sink``.

Nothing here awaits or raises. ``report_failure()`` can run inside a garbage-collection finalizer (the loop
exception handler fires when an unretrieved task is collected), so it does the least it can: log, mark, call
the sink.
"""

import logging
import typing
from collections.abc import Callable

if typing.TYPE_CHECKING:
    from hassette.core.core import Hassette
    from hassette.resources.base import Resource

FailureSinkT = Callable[["Resource", BaseException], None]
"""Receives each reported failure once: the resource that owns the failed work, and the exception."""

_REPORTED_ATTR = "__hassette_failure_reported__"
"""Marker set on an exception once it has been reported. Exceptions can't be weakly referenced, so the
mark lives on the exception itself."""

# A plain stdlib logger, not a resource's: a fault while reporting must not route back through the
# resource logger that may be the cause.
_FALLBACK_LOGGER = logging.getLogger("hassette.failure_report")


def report_failure(hassette: "Hassette", owner: "Resource", exc: BaseException) -> None:
    """Log ``exc`` once at ERROR through ``owner``'s lifecycle logger and hand it to ``hassette.failure_sink``.

    A second report of the same exception object is dropped and logged at DEBUG. A fault inside this
    function or the sink is logged on a plain stdlib logger and never raised.
    """
    try:
        logger = owner.lifecycle_logger
        if getattr(exc, _REPORTED_ATTR, False):
            logger.debug("%s: %s already reported", owner.unique_name, type(exc).__name__)
            return
        setattr(exc, _REPORTED_ATTR, True)
        logger.error("%s failed: %s", owner.unique_name, describe_exception(exc), exc_info=exc)
        sink = hassette.failure_sink
        if sink is not None:
            sink(owner, exc)
    except Exception:
        _FALLBACK_LOGGER.exception("Reporting a %s failed", type(exc).__name__)


def was_reported(exc: BaseException) -> bool:
    """Whether ``exc`` already went through ``report_failure()``."""
    return bool(getattr(exc, _REPORTED_ATTR, False))


def describe_exception(exc: BaseException) -> str:
    """``"<Type>: <message>"`` for ``exc``, or just the type name when its ``__str__`` is empty or raises."""
    try:
        text = str(exc)
    except Exception:
        text = "<str() failed>"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__
