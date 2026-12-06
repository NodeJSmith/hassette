"""The one failure channel: every absorbed failure is logged here and handed to ``Hassette.failure_sink``.

Nothing here awaits or raises. ``deliver_failure()`` can run inside a garbage-collection finalizer (the loop
exception handler fires when an unretrieved task is collected), so it does the least it can: log, then call
the sink.

The channel logs every call; it does not de-duplicate. Each failure has exactly one reporter, by where the
reporting catch sits:

- A reporting catch covers only its own resource's work.
- An exception received from another lifecycle operation is never reported by the receiver: a child's
  ``initialize()``, a ``shutdown()`` call, the task ``start()`` returns. Those operations report their own
  failures before the exception leaves them.
- A lifecycle front door that raises on its own (``RestartRefusedError`` from the restart check) reports
  immediately before raising. ``LifecycleReentryError`` is the one exception: it is raised only from inside
  the resource's own lifecycle task, so the catch around that task's work reports it.

A site that would report what it received logs a second ERROR for the same failure, and a catch that covers
both its own work and another operation's has to be split.
"""

import contextlib
import logging
import typing
from collections.abc import Callable

from hassette.utils.exception_utils import safe_str

if typing.TYPE_CHECKING:
    import asyncio

    from hassette.core.core import Hassette
    from hassette.resources.base import Resource
    from hassette.resources.mixins import LifecycleMixin

FailureSinkT = Callable[["Resource", BaseException], None]
"""Receives each reported failure: the resource that owns the failed work, and the exception."""

# A plain stdlib logger, not a resource's: a fault while reporting must not route back through the
# resource logger that may be the cause.
_FALLBACK_LOGGER = logging.getLogger("hassette.failure_report")


def deliver_failure(hassette: "Hassette", owner: "Resource", exc: BaseException, *, note: str | None = None) -> None:
    """Log ``exc`` at ERROR through ``owner``'s lifecycle logger and hand it to ``hassette.failure_sink``.

    Every call logs and delivers: one failure path has one reporter (see the module docstring), so a second
    call for the same exception is a second report. ``note`` is the reporting site's context (what was
    running, what happens next), added to ``exc`` with ``add_note()``. A fault inside this function or the
    sink is logged on a plain stdlib logger and never raised.
    """
    try:
        if note is not None:
            with contextlib.suppress(Exception):
                exc.add_note(note)
        owner.lifecycle_logger.error("%s failed: %s", owner.unique_name, describe_exception(exc), exc_info=exc)
        sink = hassette.failure_sink
        if sink is not None:
            sink(owner, exc)
    except Exception:
        _FALLBACK_LOGGER.exception("Reporting a %s failed", type(exc).__name__)


def describe_exception(exc: BaseException) -> str:
    """``"<Type>: <message>"`` for ``exc``, or just the type name when its ``__str__`` is empty.

    A ``__str__`` that raises gives ``safe_str()``'s placeholder as the message.
    """
    text = safe_str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def report_when_done(task: "asyncio.Task[typing.Any]", owner: "LifecycleMixin", *, note: str | None = None) -> None:
    """Report ``task``'s failure with ``owner`` as soon as it ends.

    For a task the framework keeps a reference to: the loop exception handler reports a failure only when the
    task is garbage-collected, and a held task that is later drained with ``gather(..., return_exceptions=True)``
    would have its failure absorbed instead. The shutdown coordinator and body tasks use it too: their failure
    must be reported even when every caller has stopped waiting. Don't add it to a task whose awaiter reports
    the exception: that is two reporters for one failure. ``note`` is passed to ``report_failure``.
    Cancellation isn't a failure.
    """

    def report(done: "asyncio.Task[typing.Any]") -> None:
        if not done.cancelled() and (exc := done.exception()) is not None:
            owner.hassette.report_failure(owner, exc, note=note)

    task.add_done_callback(report)
