from enum import StrEnum
from typing import Annotated

from hassette_wire.lenient import LenientValue, UnknownValue


class ExecutionMode(StrEnum):
    """Overlap behavior for a listener when a trigger fires while a prior invocation still runs."""

    SINGLE = "single"
    """Drop the re-fire while a prior invocation is still running."""

    RESTART = "restart"
    """Cancel the running invocation and start a new one."""

    QUEUED = "queued"
    """Serialize triggers, running them one at a time in arrival order."""

    PARALLEL = "parallel"
    """Run invocations concurrently with no overlap guard (today's behavior)."""


OpenExecutionMode = Annotated[ExecutionMode | UnknownValue, LenientValue("ExecutionMode")]


class BackpressurePolicy(StrEnum):
    """What a listener does when the bus is saturated: every dispatch slot is in use.

    The slots are shared by all listeners across all apps — saturation means
    the whole bus is at capacity, not that this listener alone is busy. This is
    distinct from per-listener rate controls (``debounce``, ``throttle``, ``mode``),
    which operate inside the handler invoker after a dispatch slot is acquired.
    """

    BLOCK = "block"
    """Wait for a dispatch slot — the default for all listeners.

    When the bus is saturated, the dispatch loop blocks until a slot
    opens, then runs the handler. No events are lost; the cost is added latency.
    Omitting ``backpressure=`` on a subscription is identical to passing ``BLOCK``.
    """

    DROP_NEWEST = "drop_newest"
    """Skip this event when the bus is saturated; never waits.

    The dispatch loop checks for a free slot without taking one. If there is none, no
    task is spawned, one drop is recorded on the listener, and the loop moves on.
    Under normal load (a slot is free), dispatches identically to ``BLOCK``.

    A ``DROP_NEWEST`` listener may not run at all during a sustained saturation
    period — every event it receives while the bus is full is dropped. Use ``BLOCK``
    for handlers that must run at least once, even under load.
    """


OpenBackpressurePolicy = Annotated[BackpressurePolicy | UnknownValue, LenientValue("BackpressurePolicy")]


class HassettePart(StrEnum):
    """One of Hassette's parts, by the name the web UI shows. Its services and its settings are grouped by them.

    No service belongs to ``CLI`` or ``HASSETTE``, which only group settings.
    """

    HOME_ASSISTANT = "Home Assistant"
    EVENTS = "Events and handlers"
    SCHEDULER = "Scheduler"
    APPS = "App loading"
    HISTORY = "History"
    LOGS = "Logs"
    INTEGRATION = "Integration"
    WEB = "Web UI and API"
    CLI = "Command line"
    HASSETTE = "Hassette itself"


OpenHassettePart = Annotated[HassettePart | UnknownValue, LenientValue("HassettePart")]


class ResourceStatus(StrEnum):
    """Enumeration for resource status."""

    NOT_STARTED = "not_started"
    """The resource has not been started yet."""

    STARTING = "starting"
    """The resource is in the process of starting."""

    RUNNING = "running"
    """The resource is currently running."""

    STOPPING = "stopping"
    """The resource is in the process of stopping."""

    STOPPED = "stopped"
    """The resource has been stopped without errors."""

    FAILED = "failed"
    """The resource has failed. Nothing restarts it in-process."""

    CRASHED = "crashed"
    """The resource has failed with a fatal error. Nothing restarts it in-process."""


OpenResourceStatus = Annotated[ResourceStatus | UnknownValue, LenientValue("ResourceStatus")]


class AppStatus(StrEnum):
    """An app's overall lifecycle status across its instances (distinct from the per-instance ``ResourceStatus``).

    Members are listed in rollup order: the first that applies is the app's status. Only tracked instances count;
    a configured instance that isn't tracked (shown as ``stopped``) never does.
    """

    DISABLED = "disabled"
    """The app is disabled in configuration and will not start."""

    BLOCKED = "blocked"
    """The app was intentionally prevented from starting (see ``BlockReason``)."""

    DEGRADED = "degraded"
    """At least one instance has failed and at least one is live (not started, starting, running or stopping)."""

    FAILED = "failed"
    """At least one instance has failed and none is live."""

    STARTING = "starting"
    """At least one instance is starting or registered but not yet started."""

    STOPPING = "stopping"
    """At least one instance is stopping."""

    RUNNING = "running"
    """Every tracked instance is running."""

    STOPPED = "stopped"
    """The app has no tracked instances (not started, or intentionally stopped)."""


OpenAppStatus = Annotated[AppStatus | UnknownValue, LenientValue("AppStatus")]


class ExecutionStatus(StrEnum):
    """How a handler invocation or job execution ended."""

    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    SKIPPED = "skipped"


OpenExecutionStatus = Annotated[ExecutionStatus | UnknownValue, LenientValue("ExecutionStatus")]


# Values must equal the server's scheduled_jobs.schedule_status CHECK constraint (parity-tested).
class ScheduleStatus(StrEnum):
    """Whether a scheduled job will run again on its own."""

    SCHEDULED = "scheduled"
    """The job has a concrete next automatic run."""

    WAITING = "waiting"
    """The job's next run time comes from an entity that currently reports no usable time. The job
    stays registered and resumes once the entity reports one."""

    COMPLETED = "completed"
    """The job will not run again automatically: every occurrence has run, or computing the next one
    failed (see ``ScheduleStatusReason.TRIGGER_ERROR``). It can still be run on demand."""

    MANUAL = "manual"
    """The job has no automatic schedule and only runs on demand."""


OpenScheduleStatus = Annotated[ScheduleStatus | UnknownValue, LenientValue("ScheduleStatus")]


# Values must equal the server's scheduled_jobs.schedule_status_reason CHECK constraint (parity-tested).
class ScheduleStatusReason(StrEnum):
    """Qualifies a ``ScheduleStatus`` when the status alone does not explain the job's state.

    Absent when the status needs no qualification.
    """

    LEGACY_UNKNOWN = "legacy_unknown"
    """The status was carried over from data recorded before schedule status existed and has not
    been confirmed since. It is replaced once the job's app registers the job again."""

    TRIGGER_ERROR = "trigger_error"
    """The job is ``completed`` because computing its next run raised an error, not because its
    schedule ran out."""


OpenScheduleStatusReason = Annotated[ScheduleStatusReason | UnknownValue, LenientValue("ScheduleStatusReason")]
