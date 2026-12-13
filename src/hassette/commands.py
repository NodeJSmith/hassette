"""Command dataclasses for the command executor.

This module is a dependency-free leaf (stdlib + ``hassette_wire`` + ``hassette.types``) so that
neither ``bus/`` nor ``scheduler/`` has to import ``core/`` at runtime to get
these types.  ``Listener``, ``Job``, and ``Event`` are used only as
field type annotations and are therefore imported under ``TYPE_CHECKING`` only —
their string-literal annotations are safe because these are plain frozen
dataclasses (no Pydantic, no ``get_type_hints()`` at runtime).
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hassette_wire import SourceTier

from hassette.types import AsyncHandlerType

if TYPE_CHECKING:
    from hassette.bus.listeners import Listener
    from hassette.events.base import AnyEvent
    from hassette.scheduler.classes import Job
    from hassette.types.types import BusErrorHandlerType, SchedulerErrorHandlerType


@dataclass(frozen=True)
class InvokeHandler:
    """Command to invoke a listener handler for an event."""

    listener: "Listener"
    """The listener to invoke."""

    event: "AnyEvent"
    """The event to pass to the handler."""

    topic: str
    """The event topic this handler is being invoked for."""

    listener_id: int | None
    """FK to the listeners table; None when the listener hasn't been registered yet."""

    source_tier: SourceTier
    """Whether this invocation originates from a user app or the framework itself.

    Required (no default) to prevent silent miscategorization.
    """

    effective_timeout: float | None
    """Per-execution timeout in seconds, or None for no timeout.

    Required (no default) to prevent silent omission at construction sites.
    ``None`` means no deadline is enforced (``asyncio.timeout(None)`` is a no-op).
    """

    app_level_error_handler: "BusErrorHandlerType | None" = None
    """App-level error handler resolved at dispatch time from Bus._error_handler.

    Populated by ``Delivery.invoke`` (``bus/delivery.py``) as a fallback when
    the listener has no per-registration error handler. None when no app-level handler set.
    """

    is_synthetic: bool = False
    """True when the event was synthesized by hassette (e.g., immediate=True initial fire).

    The event is built from the cached state and carries that state's real context, so the
    record keeps the context id but labels the run with origin ``HASSETTE_SYNTHETIC``.
    """


@dataclass(frozen=True)
class ExecuteJob:
    """Command to execute a scheduled job."""

    job: "Job"
    """The scheduled job to execute."""

    callable: AsyncHandlerType
    """The async callable to invoke."""

    job_db_id: int | None
    """FK to the scheduled_jobs table; None when the job hasn't been registered yet."""

    source_tier: SourceTier
    """Whether this execution originates from a user app or the framework itself.

    Required (no default) to prevent silent miscategorization.
    """

    effective_timeout: float | None
    """Per-execution timeout in seconds, or None for no timeout.

    Required (no default) to prevent silent omission at construction sites.
    ``None`` means no deadline is enforced (``asyncio.timeout(None)`` is a no-op).
    """

    app_level_error_handler: "SchedulerErrorHandlerType | None" = None
    """App-level error handler resolved at dispatch time from Scheduler._error_handler.

    Populated by SchedulerService.run_job() as a fallback when the job has no
    per-registration error handler. None when the Scheduler has no app-level handler set.
    """

    trigger_mode: str | None = None
    """How this execution was triggered (e.g., "manual" for a run-now request).

    None for regular scheduled fires. Threaded through from
    ``SchedulerService.run_job_with_guard()`` so manual triggers can be
    recorded distinctly from scheduled fires in the ``ExecutionRecord``.
    """
