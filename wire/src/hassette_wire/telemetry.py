from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from hassette_wire.apps import AppSummary
from hassette_wire.blocking import HandlerRef
from hassette_wire.cli_format import CliFormat
from hassette_wire.enums import (
    BackpressurePolicy,
    ExecutionMode,
    OpenBackpressurePolicy,
    OpenExecutionMode,
    OpenExecutionStatus,
    OpenScheduleStatus,
    OpenScheduleStatusReason,
)
from hassette_wire.literals import (
    OpenAcceptedStatus,
    OpenApiWriteKind,
    OpenApiWriteOutcome,
    OpenCallTargetKind,
    OpenErrorRateClass,
    OpenExecutionKind,
    OpenHealthStatus,
    OpenListenerKind,
    OpenListenerMissReason,
    SourceTier,
)

WINDOWED_ACTIVITY_PARTS: frozenset[str] = frozenset({"activity_buckets", "last_error"})
"""``AppActivity`` parts the server computes only for a request with a ``since``; ``None`` in every row
otherwise. Mirrored in ``frontend/src/utils/app-data.ts``; ``tests/unit/test_frontend_windowed_parts_parity.py``
fails when the two drift."""


def requested_activity_parts(*, windowed: bool) -> list[str]:
    """``AppActivity`` parts the server computes: every part when ``windowed``, else the unwindowed ones."""
    return [name for name in AppActivity.model_fields if windowed or name not in WINDOWED_ACTIVITY_PARTS]


class CausingWrite(BaseModel):
    """The recorded API write whose Home Assistant context fired a handler execution.

    Matched on Home Assistant's context id, best-effort: only a write that got a context id back from Home
    Assistant matches, and the match disappears once the write's record ages out of retention.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    app_key: str
    """The app that made the write."""
    instance_name: str
    """The app instance that made the write."""
    execution_id: str | None = None
    """The execution that made the write. None for a write made outside a handler or job (e.g. in ``on_initialize``)."""
    kind: OpenApiWriteKind
    """Which ``Api`` write it was."""
    operation: str | None = None
    """``domain.service`` for a service call, the event type, or the helper domain. None for ``set_state`` and
    ``delete_entity``."""


class ApiWrite(BaseModel):
    """One write an app's ``Api`` sent to Home Assistant, and how it ended."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    write_id: str
    """Unique id of the write, assigned when it was sent."""
    app_key: str
    instance_name: str
    execution_id: str | None = None
    """The handler or job execution that made the write. None for a write made outside one."""
    kind: OpenApiWriteKind
    """Which ``Api`` write it was. ``turn_on``/``turn_off``/``toggle``, ``notify`` and the counter helpers record
    as ``call_service``."""
    operation: str | None = None
    """``domain.service`` for a service call, the event type, or the helper domain. None for ``set_state`` and
    ``delete_entity``."""
    target: dict[str, list[str]] | None = None
    """What the write acted on, as lists of ids: Home Assistant's target keys for a service call (wherever the
    caller passed them), ``entity_id`` for ``set_state``/``delete_entity``, ``helper_id`` for a helper update or
    delete. None otherwise."""
    data: str | None = None
    """Everything else the caller passed, as a display string (a string as-is, anything else as compact JSON),
    cut to 2,048 characters with a trailing ``…``. Stored unredacted, except values wrapped in ``SecretStr``."""
    outcome: OpenApiWriteOutcome
    """How the write ended; see ``ApiWriteOutcome``."""
    error_code: str | None = None
    """Home Assistant's error code for a rejected WebSocket write, or the HTTP status for a rejected REST write."""
    error_message: str | None = None
    """Home Assistant's error message for a rejected write."""
    context_id: str | None = None
    """The Home Assistant context id the write ran under, when Home Assistant returned one."""
    sent_ts: float
    """When the write was sent (or attempted, for ``not_sent``)."""
    resolved_ts: float | None = None
    """When the outcome was observed. None while ``pending``, and for ``unresolved``."""


class ExecutionTrigger(BaseModel):
    """The event that fired a handler execution: which event, entity and value change.

    Old and new values are display strings, not typed values: a string as Home Assistant reports
    it, anything else as compact JSON, cut to 255 characters with a trailing ``…``. Duration and
    debounced runs describe the event that started the hold or debounce, not the state when the
    handler ran.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    topic: str | None = None
    """The event's own topic (e.g. ``hass.event.state_changed``), not the route the listener matched.
    None on rows recorded before this field existed."""
    entity_id: str | None = None
    """The entity the event is about. None for events without one (e.g. ``call_service``)."""
    old_value: str | None = None
    """The tracked value before the change: the state, or the attribute an ``on_attribute_change``
    listener tracks. None when there was no old state (an immediate fire, or a new entity) or the
    tracked attribute was absent; an explicit JSON null is the string ``"null"``."""
    new_value: str | None = None
    """The tracked value after the change. None when the entity was removed or the tracked attribute is absent."""
    context_id: str | None = None
    """The Home Assistant context id of the event, or a Hassette event's own id. An immediate-fire
    run carries the context of the change that set the state it fired on."""
    parent_id: str | None = None
    """The Home Assistant context's ``parent_id``. None for Hassette events and most HA events."""
    origin: str | None = None
    """Origin of the event (e.g., 'LOCAL', 'REMOTE', 'HASSETTE'; 'HASSETTE_SYNTHETIC' for an
    immediate-fire run, whose event hassette built from the cached state)."""
    caused_by: CausingWrite | None = None
    """The recorded API write whose context this run's event carries, when ``context_id`` matches one.

    For an immediate-fire run that's the write that set the state the run fired on, not what fired it. Only a direct
    match counts: a write that sets off a Home Assistant automation is not reported on the automation's downstream
    runs."""


class Execution(BaseModel):
    """One run of a handler or scheduled job.

    ``kind`` says which. ``trigger`` is ``None`` for job executions and set on every handler row.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: OpenExecutionKind
    """Discriminator: 'handler' for bus invocations, 'job' for scheduled-job executions."""

    listener_id: int | None = None
    """The owning listener row id. Set when kind='handler', None for job executions."""
    job_id: int | None = None
    """The owning scheduled-job row id. Set when kind='job', None for handler invocations."""

    execution_start_ts: float
    duration_ms: float
    status: OpenExecutionStatus
    source_tier: SourceTier = "app"
    error_type: str | None
    error_message: str | None
    error_traceback: str | None = None
    execution_id: str | None = None
    """UUID string identifying the specific execution instance. None when not populated.

    UUIDv7 for new executions (embeds timestamp); UUIDv4 for historical executions.
    """
    trigger: ExecutionTrigger | None = None
    """The event that fired a handler execution. None for job executions. Fields the row has no value
    for are None, so a handler row recorded before a field existed still carries the rest."""
    trigger_mode: str | None = None
    """How this execution was triggered (e.g., "manual" for a run-now request). None when not set."""
    retry_count: int = 0
    """Reserved for future retry tracking; currently always 0."""
    attempt_number: int = 1
    """Reserved for future retry tracking; currently always 1."""
    args_json: str = "[]"
    """Reserved; not currently populated, so always '[]'. A job's registered positional arguments are
    on ``JobSummary.args_json``."""
    kwargs_json: str = "{}"
    """Reserved; not currently populated, so always '{}'. A job's registered keyword arguments are
    on ``JobSummary.kwargs_json``."""
    thread_leaked: bool = False
    """True when the execution timed out and the sync worker thread was still alive after the timeout.

    Subject to a small race window: if the worker finishes between the timeout cancellation and the
    liveness check, this field reads False even though the thread outlived the asyncio deadline.
    This is a false-negative (undercounting), not a false-positive. Treat as a lower bound.
    """
    call_count: int = 0
    """How many writes are recorded for the run (see ``ApiWrite``). 0 when the run made none, when their records
    were deleted or never stored, and when an older server didn't send it."""
    refused_call_count: int = 0
    """How many of those were refused: ``rejected``, ``connection_lost``, ``unresolved`` or ``not_sent``. A run can
    succeed and still have refused calls. 0 when an older server didn't send it."""


class ListenerMiss(BaseModel):
    """One hour of one reason an app listener dropped events that reached it, with the last such event.

    Recorded only for app listeners, and only for events in the listener's scope: an event for another entity, or
    the default ``changed`` filter rejecting an unchanged state, records nothing. ``count`` adds up across restarts
    within the hour.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    hour_ts: float
    """Start of the hour (Unix seconds, UTC) the drops fell in."""
    reason: OpenListenerMissReason
    """Why the events didn't run the handler."""
    filter: str | None = None
    """Summary of the filter that rejected the events, for ``reason='filter'``. None for every other reason. It is
    one of the listener's ``ListenerSummary.filters``, unless the listener's filters have changed since."""
    count: int
    """How many events were dropped for this reason (and filter) in the hour."""
    first_ts: float
    """When the first of them was dropped."""
    last_ts: float
    """When the last of them was dropped."""
    trigger: ExecutionTrigger
    """The last dropped event. For ``hold_cancelled`` it's the event that ended the hold; for
    ``hold_recheck_failed`` it's the state at the end of the hold, built from the cache; for
    ``hold_entity_missing`` it's the event that started the hold."""


class ActivityFeedEntry(BaseModel):
    """A single activity entry for the cross-app recent activity feed."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    row_id: str
    """Stable unique identifier for this entry.

    Carries the ``execution_id`` UUID when present. Rows that predate the
    ``execution_id`` column fall back to ``'h-'`` (handler) or ``'j-'`` (job)
    prefixing the SQLite rowid. The type is always ``str``.
    """

    status: OpenExecutionStatus
    """Handler or job execution status."""

    timestamp: float
    """Unix epoch float for when the invocation/execution started."""

    app_key: str
    handler_id: int
    """Listener or scheduled-job registration ID, interpreted according to ``kind``."""

    handler_name: str
    duration_ms: float | None = None
    error_type: str | None = None
    kind: OpenExecutionKind
    """Whether this is a handler invocation or a job execution."""


class JobSummary(BaseModel):
    """One scheduled job's registration and its execution totals.

    ``failed`` counts only ``'error'`` status; ``timed_out``, ``cancelled``, and ``skipped``
    are tracked separately.
    Invariant: ``successful + failed + cancelled + timed_out + skipped == total_executions``.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    job_id: int
    app_key: str
    instance_name: str
    """The instance that registered this job; framework rows hold ``__hassette__``."""
    job_name: str
    handler_method: str
    trigger_type: str | None
    trigger_label: str = ""
    trigger_detail: str | None = None
    args_json: str
    kwargs_json: str
    source_location: str
    registration_source: str | None
    source_tier: SourceTier = "app"
    predicate_description: str | None = None
    """Structural description of the job's scheduler predicate — ``repr()`` for composed
    predicate objects, the qualified name for a bare callable. ``None`` when unset."""
    human_description: str | None = None
    """Human-readable summary of the job's scheduler predicate, or ``None`` when unset."""
    total_executions: int
    successful: int
    failed: int
    cancelled: int = 0
    timed_out: int = 0
    skipped: int = 0
    """Number of executions where the scheduler predicate returned ``False`` and the handler
    did not run. Counted toward ``total_executions`` per the class invariant."""
    refused_call_count: int = 0
    """Refused calls (see ``Execution.refused_call_count``) made by the executions counted here."""
    thread_leaked: int = 0
    """Number of executions whose sync worker thread outlived its timeout (see ``Execution.thread_leaked``).
    A non-zero value flags a job leaking worker threads.
    Mirrors the ``timed_out`` aggregate naming — the bare participle, not a ``_count`` suffix."""
    last_executed_at: float | None
    total_duration_ms: float
    avg_duration_ms: float
    group: str | None = None
    """Scheduler group name, persisted at registration."""
    schedule_status: OpenScheduleStatus
    """Whether the job will run again on its own: its live status while it is registered with the running
    scheduler, otherwise the last status the server recorded for it."""
    schedule_status_reason: OpenScheduleStatusReason | None = None
    """Qualifies ``schedule_status`` when the status alone does not explain the job's state.
    ``None`` for a clean status with no override."""
    next_run: Annotated[float | None, CliFormat("relative_time")] = None
    """Unix epoch seconds of the next scheduled fire time (unjittered). ``None`` when:

    - the job is not registered with the running scheduler,
    - the server could not read live scheduler state, or
    - ``schedule_status`` is anything other than ``scheduled``.

    ``None`` does not mean the job is done; ``schedule_status`` and ``schedule_status_reason`` say why."""
    fire_at: float | None = None
    """Unix epoch seconds of the live job's dispatch time; live-only. Equals
    ``next_run`` when no jitter is configured."""
    jitter: float | None = None
    """Configured maximum jitter in seconds, not the offset sampled for this occurrence;
    live-only. The applied offset is ``fire_at - next_run``."""
    last_error_message: str | None = None
    """Message of the most recent error or timeout within the query window, or None."""
    last_error_type: str | None = None
    """Exception type of the most recent error or timeout within the query window, or None."""
    last_error_ts: float | None = None
    """Unix epoch of the most recent error or timeout within the query window, or None."""
    last_error_traceback: str | None = None
    """Traceback from the most recent error or timeout within the query window. None when there is none,
    or when that row recorded no traceback (timeouts never do)."""
    last_error_execution_id: str | None = None
    """``execution_id`` of the most recent error or timeout within the query window, or None."""
    min_duration_ms: float | None = None
    """Minimum duration in milliseconds across non-skipped executions. None means no non-skipped executions."""
    max_duration_ms: float | None = None
    """Maximum duration in milliseconds across non-skipped executions. None means no non-skipped executions."""
    mode: OpenExecutionMode = ExecutionMode.SINGLE
    """Resolved overlap mode for this job. Persisted at registration."""
    suppressed_count: int = 0
    """Live count of re-fires suppressed by the guard (``single`` mode). Not persisted by design — read
    live from the in-process guard and reset to 0 on restart. Reads 0 when the job has no live match or the
    live registry is unavailable, so 0 does not prove none occurred."""
    dropped_count: int = 0
    """Live count of re-fires dropped due to queue cap (``queued`` mode). Not persisted by design — read
    live from the in-process guard and reset to 0 on restart. Reads 0 when the job has no live match or the
    live registry is unavailable, so 0 does not prove none occurred."""


class AppHealth(BaseModel):
    """Health of an app over a time window: one app instance, or all instances of an app.

    Computed over every execution in the window, including those of handlers and jobs removed since.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    error_rate: float
    """Failed (error or timed out) handler and job executions as a percentage of all of them."""
    error_rate_class: OpenErrorRateClass
    health_status: OpenHealthStatus
    last_activity_ts: Annotated[float | None, CliFormat("relative_time")]
    """Start of the latest handler or job execution, or null when nothing ran."""
    handler_avg_duration_ms: Annotated[float | None, CliFormat("duration_ms")]
    """Mean handler execution duration, or null when no handler ran."""
    job_avg_duration_ms: Annotated[float | None, CliFormat("duration_ms")]
    """Mean job execution duration excluding skipped runs; null when no job ran or every job run was skipped."""


class ListenerSummary(BaseModel):
    """One bus listener's registration and its invocation totals."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    listener_id: int
    app_key: str
    instance_name: str
    """The instance that registered this listener; framework rows hold ``__hassette__``."""
    topic: str
    listener_kind: OpenListenerKind = "event"
    handler_method: str
    total_invocations: int
    successful: int
    failed: int
    di_failures: int
    cancelled: int
    avg_duration_ms: float = 0.0
    min_duration_ms: float | None = None
    max_duration_ms: float | None = None
    total_duration_ms: float = 0.0
    predicate_description: str | None = None
    human_description: str | None = None
    filters: list[str] = Field(default_factory=list)
    """The caller's own filters (``where=``, ``changed_from=``, ``changed_to=``, a passed ``changed=``), one
    summary each; all must pass. Leaves out what selects the events: the entity or service and the default change
    filter. ``ListenerMiss.filter`` names the one that rejected an event. Empty when there are none, and when an
    older server didn't send it."""
    debounce: float | None = None
    throttle: float | None = None
    once: int = 0
    last_invoked_at: float | None = None
    last_error_message: str | None = None
    last_error_type: str | None = None
    last_error_ts: float | None = None
    """Unix epoch of the most recent error or timeout within the query window, or None."""
    last_error_traceback: str | None = None
    last_error_execution_id: str | None = None
    """``execution_id`` of the most recent error or timeout within the query window, or None."""
    timed_out: int = 0
    refused_call_count: int = 0
    """Refused calls (see ``Execution.refused_call_count``) made by the invocations counted here."""
    thread_leaked: int = 0
    source_location: str = ""
    registration_source: str | None = None
    handler_summary: str = ""
    source_tier: SourceTier = "app"
    immediate: int = 0
    duration: float | None = None
    target: str | None = None
    """What the listener is watching: an HA entity ID, or the topic's last segment for event listeners."""
    mode: OpenExecutionMode = ExecutionMode.SINGLE
    suppressed_count: int = 0
    dropped_count: int = 0
    backpressure_dropped_count: int = 0
    backpressure: OpenBackpressurePolicy = BackpressurePolicy.BLOCK


class ActivityBucket(BaseModel):
    """A single time-window bucket for the sparkline chart."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    ok: int
    """Number of successful invocations/executions in this bucket."""

    err: int
    """Number of error/timed-out invocations/executions in this bucket."""


class AppActivityStats(BaseModel):
    """An app's listener and job counts, run totals and health over the grid's window."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    handler_count: int
    job_count: int
    total_invocations: int
    total_errors: int
    total_timed_out: int
    total_executions: int
    total_job_errors: int
    total_job_timed_out: int
    health: AppHealth


class LastError(BaseModel):
    """The most recent handler or job error for an app in the grid's window."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    error_message: str
    error_type: str | None = None
    ts: float
    """When the failing execution started (Unix seconds)."""
    handler: HandlerRef | None = None
    """The handler or job that failed, as recorded with the run: it may since have been removed or renamed.
    ``None`` only when an older server didn't send it."""
    failure_count: int | None = None
    """How many of the instance's runs failed in the window. ``None`` only when an older server didn't send it."""


class LastErrorResult(BaseModel):
    """The outcome of the last-error lookup for one app."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    error: LastError | None
    """The most recent error in the window. ``None`` means the lookup ran and found no error."""
    failed_instances: list[str] | None = None
    """Names of the instances with any failure in the window, sorted; empty when there were none. A name is the one
    recorded with the run, so that instance may since have been removed or renamed. ``None`` only when an older
    server didn't send it."""
    other_instances: list[LastError] = []
    """The most recent error of each other instance that had one, newest first."""


class AppRun(BaseModel):
    """One run of an app's handler or job, with the handler's name and the calls the run made."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    execution: Execution
    handler: HandlerRef
    """The handler or job that ran, as recorded with the run: it may since have been removed or renamed."""
    trigger_type: str | None = None
    """What kind of schedule started a job (``JobSummary.trigger_type``). ``None`` for a handler, whose event is on
    ``execution.trigger``."""
    trigger_label: str | None = None
    """The job's schedule in words (``JobSummary.trigger_label``). ``None`` for a handler."""
    trigger_detail: str | None = None
    """What the job's schedule was set to (``JobSummary.trigger_detail``), such as ``"300s"`` or ``"07:00"``.
    ``None`` for a handler, and when an older server didn't send it."""
    calls: list[ApiWrite]
    """The calls the run made, oldest first. The server caps the list, so compare its length with ``call_count``; a
    capped list keeps the refused calls.
    Empty when the run made none, and when their records were deleted or never stored. Includes calls made through
    another app's ``Api``, which don't count toward making it a ``last_action``."""
    call_count: int
    """How many calls are recorded for the run, including any the cap left out of ``calls``."""


class AppRunResult(BaseModel):
    """The outcome of looking up one of an app's runs."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    run: AppRun | None
    """The run. ``None`` means the lookup ran and the app has no such run on record."""
    other_instances: list[AppRun] = []
    """The same lookup's run for each other instance that has one, newest first."""


class RefusedCall(BaseModel):
    """A call that Home Assistant rejected, or that got no answer or was never sent."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    call: ApiWrite
    handler: HandlerRef | None
    """The handler or job that made the call, as recorded with the run: it may since have been removed or renamed.
    ``None`` when none of this app's runs is on record for the call. Then ``call.execution_id`` is ``None`` for a
    call made outside any run (e.g. in ``on_initialize``), and set when the run is still going, its record was
    lost, or it's another app's run that called through this app's ``Api``."""
    count: int | None = None
    """How many refused calls the instance made in the window. ``None`` only when an older server didn't send it."""


class RefusedCalls(BaseModel):
    """An app's refused calls over the grid's window, or over all kept history without one.

    A call is refused when its outcome is ``rejected``, ``connection_lost``, ``unresolved`` or ``not_sent``.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    count: int
    latest: RefusedCall | None
    """The one sent last. ``None`` when ``count`` is 0."""
    instances: list[str]
    """Names of the instances that made the refused calls, sorted. A name is the one recorded with the call, so that
    instance may since have been removed or renamed."""
    other_instances: list[RefusedCall] = []
    """The latest refused call of each other instance that made one, newest first."""


class AppActivity(BaseModel):
    """What an app did: its activity over the grid's time window (``AppGridResponse.since``), and two of its runs.

    ``newest_run`` and ``last_action`` ignore the window. Every other part covers it.

    Each part comes from its own all-apps enrichment lookup and is ``None`` when that lookup
    failed or did not run: ``activity_buckets`` and ``last_error`` only run for a window, so they are
    ``None`` when ``since`` is ``None``. A computed part is never ``None``. The parts are read
    separately, so they need not agree with each other (e.g. error totals against ``last_error``).

    A part with a default is also ``None`` when an older server didn't send it; ``model_fields_set`` tells
    that apart from a failed query.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    stats: AppActivityStats | None
    """Counts, run totals and health. ``None`` when the summary query failed."""
    activity_buckets: list[ActivityBucket] | None
    """Per-app sparkline: equal-width ok/err buckets from ``since`` to now, oldest first; empty when the app
    had no executions in the window. ``None`` when the bucket query failed or the request had no ``since``."""
    last_error: LastErrorResult | None
    """The last-error lookup. ``None`` when it failed or the request had no ``since``."""
    blocking_event_count: int | None
    """Attributed blocking events for this app in the requested window. ``None`` when the count query
    failed."""
    newest_run: AppRunResult | None = None
    """The app's run that started last, whatever caused it and however it ended. Skipped runs don't count, since they
    never ran. Neither does Hassette's own listener behind a ``bus.wait_for``, unless the wait's ``where=`` raised.
    Ignores the grid's window, and leaves out a run that's still
    going, because a run is recorded when it ends. A ``once=True`` handler's runs are deleted when Hassette next
    starts, so this can go back to an older run. ``None`` when the query failed or an older server didn't send
    it."""
    last_action: AppRunResult | None = None
    """The app's run that started last among those that made a call or failed. Includes a failed run that made no call,
    and a run whose calls were refused, never sent, or only fetched data. A call made through the ``Api`` of another
    app or instance doesn't count. Ignores the grid's window, and leaves out a run that's still going, because a run is
    recorded when it ends. A ``once=True`` handler's runs are deleted when Hassette next starts, so this can go back to
    an older run. A run whose call records were deleted or never stored counts as one that made no call. ``None`` when
    the query failed or an older server didn't send it."""
    refused_calls: RefusedCalls | None = None
    """Refused calls in the window, or in all kept history when the request had no ``since``. ``None`` when the
    query failed or an older server didn't send it."""


class AppGridEntry(BaseModel):
    """One Apps grid row: an app joined with its activity, all in one response."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    app: AppSummary
    """What the app is: identity, lifecycle status and instances."""

    activity: AppActivity
    """What the app did over the grid's window, plus its newest run and last action whatever the window. Each part is
    ``None`` when it wasn't computed."""


class AppGridResponse(BaseModel):
    """The Apps grid: every app with its activity."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    apps: list[AppGridEntry]
    since: float | None = None
    """The window start the activity covers, echoed from the request; ``newest_run`` and ``last_action`` ignore it.
    ``None`` means all-time totals, with ``activity_buckets`` and ``last_error`` not computed (``None`` in every
    row)."""


class TelemetryStatusResponse(BaseModel):
    """Health check response for the telemetry database."""

    degraded: bool
    dropped_overflow: int = 0
    dropped_exhausted: int = 0
    dropped_shutdown: int = 0
    dropped_filtered: int = 0
    error_handler_failures: int = 0


class JobTriggerResponse(BaseModel):
    """Response for POST /api/scheduler/jobs/{job_id}/trigger — manual job submission.

    Separate from ``ActionResponse`` (which has ``app_key``/``action`` but no ``job_id``) —
    the trigger response identifies the job, not an app action. ``status`` is always
    ``"accepted"`` for a live registration (the endpoint returns 409 instead of this model
    when the job has no live registration) — overlap-policy suppression or dropping happens
    asynchronously and is not previewed in this response.
    """

    status: OpenAcceptedStatus = "accepted"
    job_id: int
    job_name: str


class CalledDevice(BaseModel):
    """Something apps' writes named as their target, and how many named it.

    "Device" here and in ``DeviceCall`` means any such target: an entity, an area, a floor, a label or a Home
    Assistant device. A call is any recorded write that has one: a service call, ``set_state`` or ``delete_entity``.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    kind: OpenCallTargetKind
    """What ``id`` identifies. A call that targets an area, device, floor or label is listed under that id, not under
    the entities it reached, which aren't recorded. Likewise a call to ``"all"`` is listed as an entity ``"all"``."""
    id: str
    name: str | None = None
    """The entity's friendly name in Home Assistant's current states. None when it has none, the entity is gone,
    ``kind`` isn't ``"entity"``, or Hassette hasn't read Home Assistant's states yet."""
    call_count: int
    """How many calls in the time range named it."""
    last_called_ts: float
    """When the latest of those calls was sent."""


class DeviceCall(BaseModel):
    """One recorded write that named a device, with the run that made it."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    call: ApiWrite
    execution: Execution | None
    """The run that made the call. What started it: ``trigger`` for a handler, ``trigger_label`` below for a job,
    and ``trigger_mode`` when someone started it by hand.

    None for a call made outside any run, when the run's record isn't saved yet or was lost, and when the run is
    another app's, calling through this app's ``Api``."""
    handler: HandlerRef | None
    """The handler or job that ran, as recorded with the run: it may since have been removed or renamed. None exactly
    when ``execution`` is."""
    trigger_type: str | None = None
    """What kind of schedule started a job (``JobSummary.trigger_type``). None for a handler."""
    trigger_label: str | None = None
    """The job's schedule in words (``JobSummary.trigger_label``). None for a handler."""
    trigger_detail: str | None = None
    """What the job's schedule was set to (``JobSummary.trigger_detail``). None for a handler."""


class DeviceCallsResponse(BaseModel):
    """Recorded calls to the devices that match a request."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    devices: list[CalledDevice]
    """Every matching device with a call in the time range, most recently called first."""
    calls: list[DeviceCall]
    """The matching calls, newest first, up to the request's ``limit``."""
    total: int
    """How many calls match, counting a call that named several of the devices once."""
