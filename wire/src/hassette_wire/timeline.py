"""The framework timeline: what Hassette recorded happening, merged in time order.

It reports recorded rows and draws no conclusions. A missing row doesn't prove nothing happened: rows are written
best-effort, age out with retention, and near misses are stored about 30 seconds after the drop.
"""

import logging
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from hassette_wire.blocking import HandlerRef
from hassette_wire.enums import OpenResourceStatus
from hassette_wire.lenient import LenientValue, UnknownValue, is_lenient
from hassette_wire.literals import OpenExecutionKind
from hassette_wire.telemetry import ApiWrite, AppRun, ListenerMiss

LOGGER = logging.getLogger(__name__)

TimelineEntryType = Literal[
    "run", "near_miss", "write", "app", "connection", "block", "service", "session_start", "session_end"
]
"""The ``type`` of a timeline entry, and the values of the ``include`` query parameter."""

TimelineShow = Literal["failed", "timed_out", "refused", "called", "no_calls", "near_miss", "cancelled", "restart"]
"""The values of the ``show`` query parameter: a run that failed, timed out, had a call refused, made calls,
succeeded without one, or was cancelled or skipped; ``near_miss`` for near misses and ``restart`` for restarts.
``refused`` also lists refused writes that no listed run stands for, such as one made outside any run, when writes
are included."""

TimelineConnectionState = Literal["disconnected", "connecting", "waiting_for_core", "connected", "auth_failed"]
OpenTimelineConnectionState = Annotated[TimelineConnectionState | UnknownValue, LenientValue("TimelineConnectionState")]

TimelineBlockStatus = Literal["blocked", "unblocked", "removed"]
"""A block row's status. ``removed`` closes a block whose app left the enabled config."""
OpenTimelineBlockStatus = Annotated[TimelineBlockStatus | UnknownValue, LenientValue("TimelineBlockStatus")]

SessionEndKind = Literal["clean", "fatal", "unclean"]
"""How a Hassette process ended. ``clean``: stopped normally. ``fatal``: shut itself down on a fatal error.
``unclean``: it never recorded a stop (a crash, a kill or a power loss)."""
OpenSessionEndKind = Annotated[SessionEndKind | UnknownValue, LenientValue("SessionEndKind")]


class RepeatedFailure(BaseModel):
    """How often a listed failure happened: the same handler or job failing with the same error."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    count: int
    """How many runs in the requested range failed this way, the listed one included."""
    first_ts: float
    """When the first of them started."""


class TimelineRun(BaseModel):
    """One run of a handler or job."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["run"] = "run"
    ts: float
    """When the run started."""
    app_key: str
    instance_name: str
    run: AppRun
    repeats: RepeatedFailure | None = None
    """With ``fold_failures``, on the newest of several identical failures: the ones it stands for."""


class TimelineNearMiss(BaseModel):
    """One hour of one reason a listener dropped events (see ``ListenerMiss``)."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["near_miss"] = "near_miss"
    ts: float
    """``miss.last_ts``, the last drop. The row is listed when its drops overlap the requested range, so this can
    be past ``until``, and ``miss.count`` covers drops outside the range too."""
    app_key: str
    instance_name: str
    handler: HandlerRef
    miss: ListenerMiss


class TimelineWrite(BaseModel):
    """One write an app made to Home Assistant.

    A write made by a listed run is also among that run's calls, though ``AppRun.calls`` is capped.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["write"] = "write"
    ts: float
    """When the write was sent."""
    app_key: str
    instance_name: str
    write: ApiWrite


class TimelineAppStatus(BaseModel):
    """An app instance changed status."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["app"] = "app"
    ts: float
    app_key: str
    instance_name: str
    from_status: OpenResourceStatus | None = None
    to_status: OpenResourceStatus
    exception_type: str | None = None
    """The failure's exception class name, on a failed instance."""
    needs_restart_reason: str | None = None
    """Why the instance needs a Hassette restart, when the change says it does."""
    pending_tasks: list[str] | None = None
    """Tasks still pending when the flagged teardown ended."""


class TimelineConnection(BaseModel):
    """The Home Assistant WebSocket connection changed state."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["connection"] = "connection"
    ts: float
    from_status: OpenTimelineConnectionState | None = None
    to_status: OpenTimelineConnectionState
    cause: str | None = None
    """Why the connection failed, in words. For display, not parsing."""
    core_state: str | None = None
    """Home Assistant's core state, while waiting for it."""
    close_code: int | None = None
    """The socket's close code, when the connection dropped."""


class TimelineBlock(BaseModel):
    """An app was blocked from starting, or unblocked."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["block"] = "block"
    ts: float
    app_key: str
    to_status: OpenTimelineBlockStatus
    """``removed`` closes a block whose app left the enabled config."""
    reason: str | None = None


class TimelineService(BaseModel):
    """One of Hassette's own services failed, or ran again after failing."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["service"] = "service"
    ts: float
    service: str
    """The service's class name, as ``GET /api/health`` lists it."""
    from_status: OpenResourceStatus | None = None
    to_status: OpenResourceStatus
    exception_type: str | None = None
    error: str | None = None
    """The failure's message, on a failed or crashed service."""


class TimelineSessionStart(BaseModel):
    """A Hassette process started, which is a restart when an earlier one is on record."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["session_start"] = "session_start"
    ts: float
    session_id: int
    previous_stopped_at: float | None = None
    """When the previous process stopped; for an unclean end, its last heartbeat. ``None`` when no previous
    process is on record."""
    previous_end: OpenSessionEndKind | None = None
    """How the previous process ended."""
    down_seconds: float | None = None
    """From ``previous_stopped_at`` to this start. After an unclean end it overstates the gap by up to one
    heartbeat interval."""


class TimelineSessionEnd(BaseModel):
    """A Hassette process ended."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    type: Literal["session_end"] = "session_end"
    ts: float
    """When the process stopped. For an ``unclean`` end it is the last heartbeat: the crash itself came up to one
    heartbeat interval later (``TimelineResponse.heartbeat_interval_seconds``)."""
    session_id: int
    end: OpenSessionEndKind
    error_message: str | None = None
    """The fatal error, for a ``fatal`` end."""


TimelineEntry = Annotated[
    TimelineRun
    | TimelineNearMiss
    | TimelineWrite
    | TimelineAppStatus
    | TimelineConnection
    | TimelineBlock
    | TimelineService
    | TimelineSessionStart
    | TimelineSessionEnd,
    Field(discriminator="type"),
]
"""One timeline row, told apart by ``type``."""


class TimelineLoss(BaseModel):
    """Records of one sort that Hassette lost, so the timeline may be missing them."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    name: str
    """What was lost, as shown to users, such as ``Runs not saved``."""
    count: int


class TimelineResponse(BaseModel):
    """One page of the framework timeline."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    entries: list[TimelineEntry]
    """Newest first. A lenient parse leaves out rows of a ``type`` this version doesn't know."""
    next_cursor: str | None = None
    """Pass as ``cursor``, with the same filters, for the next older page. ``None`` on the last page."""
    losses: list[TimelineLoss] | None
    """Records Hassette lost in the requested range that the timeline would have listed. Losses aren't counted per
    app, so with an ``app_key`` they may be another app's. ``None`` when they couldn't be read."""
    removed_before: float | None = None
    """Hassette removed app runs and their calls up to this time, for every app, to stay under
    ``database.max_size_mb``. It removes near misses and its own runs too, which this doesn't say. ``None`` when no app
    runs or calls were removed from the requested range. Not known when ``losses`` is ``None``."""
    heartbeat_interval_seconds: float
    """The configured ``database.heartbeat_interval_seconds``. An earlier process may have run with another."""

    @field_validator("entries", mode="before")
    @classmethod
    def skip_unknown_types(cls, entries: Any, info: ValidationInfo) -> Any:
        """Under lenient parsing, leave out a newer server's entry types, as a WebSocket client does messages."""
        if not is_lenient(info.context) or not isinstance(entries, list):
            return entries
        known = get_args(TimelineEntryType)
        kept = [entry for entry in entries if not (isinstance(entry, dict) and entry.get("type") not in known)]
        if len(kept) < len(entries):
            LOGGER.debug("Left out %d timeline entries of unrecognized types", len(entries) - len(kept))
        return kept


class FailureRepeatResponse(BaseModel):
    """One of the identical failures a run belongs to.

    Served by ``GET /api/executions/{execution_id}/repeats``. Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    entry: TimelineRun
    nth: int
    """Its place among them, counted from the oldest, which is 1, so it keeps its number as new ones arrive."""
    count: int


class TimelineHandlerCounts(BaseModel):
    """What one handler or job method has on the timeline in the requested range, by result."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    app_key: str
    handler_method: str
    kind: OpenExecutionKind
    runs: int
    """Every run, routine ones included."""
    routine: int
    """Runs of an interval job that succeeded with no call refused."""
    failed: int
    timed_out: int
    refused: int
    called: int
    no_calls: int
    """Successful runs that made no call."""
    cancelled: int
    """Cancelled and skipped runs."""
    near_misses: int
    """Events recorded as near misses, for any reason: the sum of their rows' ``count``."""


class TimelineCountsResponse(BaseModel):
    """Per-handler totals for the timeline's filters, served by ``GET /api/timeline/counts``.

    Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    handlers: list[TimelineHandlerCounts]
    restarts: int
    """``session_start`` rows with an earlier process on record."""
