"""What happened to Hassette itself in a time range: restarts, lost connections, service failures and freezes."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict

from hassette_wire.blocking import BlockingFrameRef, HandlerRef, OpenUnattributedReason, StackFrame
from hassette_wire.enums import OpenResourceStatus
from hassette_wire.lenient import LenientValue, UnknownValue
from hassette_wire.timeline import TimelineSessionStart

OutageEnding = Literal["reconnected", "hassette_stopped", "still_down"]
"""How a lost connection stopped being lost: Hassette reconnected, or stopped while still without it; ``still_down``
for one that hasn't ended."""
OpenOutageEnding = Annotated[OutageEnding | UnknownValue, LenientValue("OutageEnding")]

ServiceFailureEnding = Literal["recovered", "hassette_stopped", "still_down"]
"""How a failed service's outage ended: it ran again, or Hassette stopped first; ``still_down`` if neither."""
OpenServiceFailureEnding = Annotated[ServiceFailureEnding | UnknownValue, LenientValue("ServiceFailureEnding")]


class ConnectionOutage(BaseModel):
    """One lost Home Assistant connection, from the drop until it came back."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    started_ts: float
    ended_ts: float | None = None
    """When it reconnected, or when Hassette stopped. ``None`` while still down."""
    duration_seconds: float | None = None
    """Until ``ended_ts``, or until now while still down. ``None`` when ``rows_missing``."""
    ending: OpenOutageEnding
    cause: str | None = None
    """Why it dropped or couldn't come back, in words. For display, not parsing."""
    rows_missing: bool = False
    """A connection change in this outage was never stored, so its length isn't known."""


class ServiceFailure(BaseModel):
    """One of Hassette's own services failing, until it ran again."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    service: str
    """The service's class name, as ``GET /api/health`` lists it."""
    started_ts: float
    ended_ts: float | None = None
    """When it ran again, or when Hassette stopped. ``None`` while still down."""
    duration_seconds: float
    """Until ``ended_ts``, or until now while still down."""
    ending: OpenServiceFailureEnding
    status: OpenResourceStatus
    """The worst status it reached: ``crashed`` or ``failed``."""
    error: str | None = None
    exception_type: str | None = None


class Freeze(BaseModel):
    """One stretch in which a piece of code held the event loop, so nothing else ran."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    ts: float
    """When the freeze was detected."""
    duration_seconds: float | None = None
    app_key: str | None = None
    """The app that caused it, when that's known."""
    instance_name: str | None = None
    handler: HandlerRef | None = None
    """The handler or job that was running, when ``app_key`` is set and its run was recorded."""
    reason: OpenUnattributedReason | None = None
    """Why no app is named: ``displaced``, code belonging to no app held the loop while a handler or job was running,
    or ``framework``, no app's handler, job or hook was found to be the cause. ``None`` when ``app_key`` is set."""
    app_frame: BlockingFrameRef | None = None
    """Innermost app-code frame in the stack, if any."""
    stack: list[StackFrame]
    """The captured stack, innermost first. Empty when none was stored."""


class DiagnosticsHistoryResponse(BaseModel):
    """What happened to Hassette in the requested range. Every list is newest first.

    Served by ``GET /api/diagnostics/history``. Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    restarts: list[TimelineSessionStart]
    """Each start that followed an earlier run, the newest 500."""
    outages: list[ConnectionOutage]
    """Lost connections that overlap the range."""
    service_failures: list[ServiceFailure]
    """Service failures that overlap the range."""
    freezes: list[Freeze]
    """The newest freezes in the range, capped."""
    freeze_count: int
    """Every freeze in the range, including any the cap left out of ``freezes``."""
