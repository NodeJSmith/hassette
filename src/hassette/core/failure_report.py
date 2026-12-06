"""The one failure channel: every absorbed failure is logged here once and handed to ``Hassette.failure_sink``.

Nothing here awaits or raises. ``deliver_failure()`` can run inside a garbage-collection finalizer (the loop
exception handler fires when an unretrieved task is collected), so it does the least it can: log, mark, call
the sink.
"""

import contextlib
import logging
import typing
import weakref
from collections.abc import Callable

if typing.TYPE_CHECKING:
    import asyncio

    from hassette.core.core import Hassette
    from hassette.resources.base import Resource
    from hassette.resources.mixins import LifecycleMixin

FailureSinkT = Callable[["Resource", BaseException], None]
"""Receives each reported failure once: the resource that owns the failed work, and the exception."""

_REPORTED_ATTR = "__hassette_failure_reported__"
"""Marker set on an exception once it has been reported: a weak reference to the ``Hassette`` that reported it.

Exceptions can't be weakly referenced, so the mark lives on the exception itself. It names the reporting
instance so an exception object reused across instances (a shared test fixture, one per test harness) is
reported once per instance, and the weak reference keeps the mark from holding a stopped instance alive."""

# A plain stdlib logger, not a resource's: a fault while reporting must not route back through the
# resource logger that may be the cause.
_FALLBACK_LOGGER = logging.getLogger("hassette.failure_report")


def deliver_failure(hassette: "Hassette", owner: "Resource", exc: BaseException, *, note: str | None = None) -> None:
    """Log ``exc`` once at ERROR through ``owner``'s lifecycle logger and hand it to ``hassette.failure_sink``.

    ``note`` is the reporting site's context (what was running, what happens next); it is added to ``exc``
    with ``add_note()`` only when this report is the one that logs it. A second report of the same exception
    object to the same ``hassette`` is dropped, note included, and logged at DEBUG. An exception raised more
    than once as the same object is therefore reported only the first time in each ``Hassette`` instance. An
    exception that can't take the marker attribute (a frozen or slotted one) is reported every time, without its
    note. A fault inside this function or the sink is logged on a plain stdlib logger and never raised.
    """
    try:
        logger = owner.lifecycle_logger
        reported_by = getattr(exc, _REPORTED_ATTR, None)
        if isinstance(reported_by, weakref.ref) and reported_by() is hassette:
            logger.debug("%s: %s already reported", owner.unique_name, type(exc).__name__)
            return
        # An exception that refuses new attributes (frozen or slotted) is still reported, unmarked and unannotated.
        with contextlib.suppress(Exception):
            setattr(exc, _REPORTED_ATTR, weakref.ref(hassette))
        if note is not None:
            with contextlib.suppress(Exception):
                exc.add_note(note)
        logger.error("%s failed: %s", owner.unique_name, describe_exception(exc), exc_info=exc)
        sink = hassette.failure_sink
        if sink is not None:
            sink(owner, exc)
    except Exception:
        _FALLBACK_LOGGER.exception("Reporting a %s failed", type(exc).__name__)


def describe_exception(exc: BaseException) -> str:
    """``"<Type>: <message>"`` for ``exc``, or just the type name when its ``__str__`` is empty or raises."""
    try:
        text = str(exc)
    except Exception:
        text = "<str() failed>"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def report_when_done(task: "asyncio.Task[typing.Any]", owner: "LifecycleMixin", *, note: str | None = None) -> None:
    """Report ``task``'s failure with ``owner`` as soon as it ends.

    For a task the framework keeps a reference to: the loop exception handler reports a failure only when the
    task is garbage-collected, and a held task that is later drained with ``gather(..., return_exceptions=True)``
    would have its failure absorbed instead. Lifecycle coordinator tasks use it too, since every joiner may cancel
    its own wait. ``note`` is passed to ``report_failure``. Cancellation isn't a failure.
    """

    def report(done: "asyncio.Task[typing.Any]") -> None:
        if not done.cancelled() and (exc := done.exception()) is not None:
            owner.hassette.report_failure(owner, exc, note=note)

    task.add_done_callback(report)
