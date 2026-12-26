"""The one failure channel: every absorbed failure is logged here and handed to ``Hassette.failure_sink``.

Nothing here awaits or raises. ``deliver_failure()`` can run inside a garbage-collection finalizer (the loop
exception handler fires when an unretrieved task is collected), so it does the least it can: log, then call
the sink.

The channel logs every call; it does not de-duplicate by identity. Two rules keep each failure to one report:

- **A resource's own work has one reporter, by where its catch sits.** A reporting catch covers only its own
  resource's work: a hook, a handler, a job, a task.
- **"Already reported" travels in the type.** A lifecycle operation reports its own failure, then raises
  ``ResourceFailedError`` chained from it: the init attempt (``fail_attempt()``), the shutdown coordinator, and
  a front door refusing a restart (``refuse_restart()``). Any site that later absorbs that exception, wherever
  it sits (a parent's init catch, a hook that awaited another resource, a bucket task, a bus handler or a
  scheduler job), hands it here like any other, and the channel logs one WARNING naming the failed resource
  instead of reporting it again. No receiving site needs to know which exceptions are already reported.

``LifecycleReentryError`` is raised only into the resource's own code (a lifecycle task, or a handler, job or task
it owns), so the catch around that work reports it as that resource's own failure.
"""

import contextlib
import logging
import typing
from collections.abc import Callable

from hassette.exceptions import ResourceFailedError
from hassette.utils.exception_utils import safe_str, unwrap_failure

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

    ``note`` is the reporting site's context (what was running, what happens next), added to ``exc`` with
    ``add_note()``. A ``ResourceFailedError`` was already reported where it was raised (see the module
    docstring), so it gets one WARNING on ``owner``'s lifecycle logger naming the failed resource, the original's
    type and ``note``: no traceback, no sink call, and no ``add_note()``, since other awaiters share the instance.
    A fault inside this function or the sink is logged on a plain stdlib logger and never raised.
    """
    try:
        if isinstance(exc, ResourceFailedError):
            owner.lifecycle_logger.warning(
                "%s failed: %s failed to %s (%s)%s",
                owner.unique_name,
                exc.resource_name,
                exc.operation,
                type(exc.original).__name__,
                f"; {note}" if note is not None else "",
            )
            return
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

    A ``__str__`` that raises gives ``safe_str()``'s placeholder as the message. An already-reported lifecycle
    failure is described by its root exception (``unwrap_failure()``).
    """
    exc = unwrap_failure(exc)
    text = safe_str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def report_when_done(task: "asyncio.Task[typing.Any]", owner: "LifecycleMixin", *, note: str | None = None) -> None:
    """Report ``task``'s failure with ``owner`` as soon as it ends.

    For a task the framework keeps a reference to: the loop exception handler reports a failure only when the
    task is garbage-collected, and a held task that is later drained with ``gather(..., return_exceptions=True)``
    would have its failure absorbed instead. The shutdown body task uses it too: its failure must be reported
    even when every caller has stopped waiting. Don't add it to a task whose awaiter reports
    the exception, or to a lifecycle task that raises ``ResourceFailedError`` (its failure was reported where it
    was raised; mark it retrieved instead). ``note`` is passed to ``report_failure``.
    Cancellation isn't a failure.
    """

    def report(done: "asyncio.Task[typing.Any]") -> None:
        if not done.cancelled() and (exc := done.exception()) is not None:
            owner.hassette.report_failure(owner, exc, note=note)

    task.add_done_callback(report)
