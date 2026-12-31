"""One process-wide registry of telemetry pipeline counters (D24.1).

Each counter names a place where the telemetry pipeline drops, samples, or fails to handle a record.
``PipelineCounter`` is a closed enum, so a new counter is a new member here rather than a new private
field plus accessors on the component that owns the site. ``Hassette.pipeline_counters`` holds the
one ``PipelineCounters`` instance for the process.

Besides a total per counter, the registry holds what hasn't been saved yet as one ``UnsavedSlice`` per counter
and ``SLICE_SECONDS`` of wall time. ``SessionManager`` writes those to ``counter_slices`` and calls
``mark_saved`` once the write commits, so a failed save is retried rather than lost.

A ``loss`` or ``failure`` counter is shown to users, so it carries a ``CounterDescription``.
"""

import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum, StrEnum, auto

from hassette_wire import HassettePart, TimelineEntryType

SLICE_SECONDS = 300
"""Width of one saved time slice."""

TOO_MANY_WAITING = "Too many records were waiting to be saved"
DROPPED_BEFORE_SAVE = "The record was dropped before it was saved"


class CounterKind(StrEnum):
    """What a counted event means for the record involved."""

    LOSS = auto()
    """The record was dropped and never reaches its destination."""

    SAMPLED = auto()
    """The record was skipped on purpose by a sampling or filtering rule."""

    FAILURE = auto()
    """A component failed while handling the record."""

    REPAIRED = auto()
    """Something was dropped, and its reader makes up for it without help."""


@dataclass(frozen=True)
class CounterSubject:
    """What a counter loses, in plain words. Counters that lose the same thing for different reasons share one."""

    part: HassettePart
    name: str
    meaning: str
    """What the loss means for the reader."""


@dataclass(frozen=True)
class CounterDescription:
    """A ``loss`` or ``failure`` counter in plain words: what it loses and why."""

    subject: CounterSubject
    why: str
    """Why this counter goes up, as shown to users. ``PipelineCounter.reason`` is the machine-readable tag."""


@dataclass(frozen=True)
class UnsavedSlice:
    """What one counter went up by within one ``SLICE_SECONDS`` window and hasn't been saved."""

    counter: "PipelineCounter"
    slice_start: float
    count: int
    first_ts: float
    last_ts: float


UNRECORDED_ANSWERS = CounterSubject(
    HassettePart.HOME_ASSISTANT,
    "Calls with an unknown result",
    "The call was sent, but the run can't show whether it worked.",
)
FAILED_ERROR_HANDLERS = CounterSubject(
    HassettePart.EVENTS,
    "Error handlers that failed",
    "An app's own error handler raised an error or ran out of time.",
)
UNSAVED_RUNS = CounterSubject(
    HassettePart.HISTORY, "Runs not saved", "A handler or job ran, but Apps and the app's page don't show that run."
)
UNSAVED_CALLS = CounterSubject(
    HassettePart.HISTORY,
    "Calls to Home Assistant not saved",
    "The call was sent, but the run that made it doesn't list it.",
)
UNSAVED_CHANGES = CounterSubject(
    HassettePart.HISTORY,
    "Restarts and status changes not saved",
    "Activity may be missing a restart or a lost connection.",
)
UNSAVED_MISSES = CounterSubject(
    HassettePart.HISTORY,
    "Filtered-out events not saved",
    "An app's Activity may be missing a \u201cdid not pass filter\u201d row.",
)
UNSAVED_FREEZES = CounterSubject(HassettePart.HISTORY, "Freezes not saved", "The number of freezes may be too low.")
UNSAVED_LOG_LINES = CounterSubject(HassettePart.LOGS, "Log lines not saved", "Some lines are missing from Logs.")
TIMELINE_SUBJECTS: dict[CounterSubject, frozenset[TimelineEntryType]] = {
    UNSAVED_RUNS: frozenset({"run"}),
    # A run lists the calls it made, so losing one can hide that the run had a refused call.
    UNSAVED_CALLS: frozenset({"run", "write"}),
    # The call is listed as still waiting for an answer, so a refused one doesn't show as refused.
    UNRECORDED_ANSWERS: frozenset({"run", "write"}),
    UNSAVED_CHANGES: frozenset({"app", "connection", "block", "service", "session_start", "session_end"}),
    UNSAVED_MISSES: frozenset({"near_miss"}),
}
"""The losses that can leave something out of the timeline or hide how it ended, and the entry types each affects."""
FREEZES = CounterSubject(
    HassettePart.EVENTS,
    "Freezes",
    "One slow piece of code held everything else up, events and jobs included.",
)
"""The words for the Diagnostics page's Freezes row, which sits among the counters. No counter has them, because
freezes are saved one by one and the page counts those."""


class PipelineCounter(Enum):
    """A counted pipeline site, identified by its stage and the reason it counts."""

    EXECUTION_WRITE_QUEUE_OVERFLOW = (
        "execution_write_queue",
        "overflow",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, TOO_MANY_WAITING),
    )
    EXECUTION_WRITE_RETRIES_EXHAUSTED = (
        "execution_write",
        "retries_exhausted",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "Saving kept failing"),
    )
    EXECUTION_WRITE_SHUTDOWN = (
        "execution_write",
        "shutdown",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "Hassette was stopping"),
    )
    EXECUTION_WRITE_NON_RETRYABLE_ERROR = (
        "execution_write",
        "non_retryable_error",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "The database rejected the record"),
    )
    EXECUTION_WRITE_NO_SESSION = (
        "execution_write",
        "no_session",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "Hassette hadn't finished starting"),
    )
    EXECUTION_WRITE_DRAIN_FAILED = (
        "execution_write",
        "drain_failed",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "Saving stopped with an error"),
    )
    EXECUTION_WRITE_MISSING_REGISTRATION = (
        "execution_write",
        "missing_registration",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_RUNS, "The handler or job was never recorded"),
    )
    EXECUTION_FILTER_FRAMEWORK_SAMPLED = ("execution_filter", "framework_sampled", CounterKind.SAMPLED)
    ERROR_HANDLER_HANDLER_RAISED = (
        "error_handler",
        "handler_raised",
        CounterKind.FAILURE,
        CounterDescription(FAILED_ERROR_HANDLERS, "The error handler raised an error or timed out"),
    )
    LOG_QUEUE_OVERFLOW = (
        "log_queue",
        "overflow",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_LOG_LINES, "Too many lines were waiting in memory"),
    )
    LOG_DB_WRITE_QUEUE_OVERFLOW = (
        "log_db_write_queue",
        "overflow",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_LOG_LINES, TOO_MANY_WAITING),
    )
    LOG_DB_WRITE_FAILED = (
        "log_db_write",
        "failed",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_LOG_LINES, "Saving failed"),
    )
    WS_CLIENT_CLOSED_TOO_SLOW = ("ws_broadcast", "client_closed_too_slow", CounterKind.REPAIRED)
    BLOCKING_EVENT_WRITE_DROPPED = (
        "blocking_event_write",
        "dropped",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_FREEZES, DROPPED_BEFORE_SAVE),
    )
    API_WRITE_RECORD_DROPPED = (
        "api_write_record",
        "dropped",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_CALLS, DROPPED_BEFORE_SAVE),
    )
    API_WRITE_ANSWER_DROPPED = (
        "api_write_answer",
        "dropped",
        CounterKind.LOSS,
        CounterDescription(UNRECORDED_ANSWERS, "The answer was dropped before it was saved"),
    )
    API_WRITE_TRACKING_EVICTED = (
        "api_write_tracking",
        "evicted",
        CounterKind.LOSS,
        CounterDescription(UNRECORDED_ANSWERS, "Too many calls were waiting for an answer"),
    )
    LIFECYCLE_ROWS_DROPPED = (
        "lifecycle_row",
        "dropped",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_CHANGES, DROPPED_BEFORE_SAVE),
    )
    LISTENER_MISS_FLUSH_FAILED = (
        "listener_miss_flush",
        "failed",
        CounterKind.LOSS,
        CounterDescription(UNSAVED_MISSES, "Saving failed"),
    )

    def __init__(
        self, stage: str, reason: str, kind: CounterKind, description: CounterDescription | None = None
    ) -> None:
        self.stage = stage
        self.reason = reason
        self.kind = kind
        self.description = description

    @property
    def id(self) -> str:
        """The stored and wire id. Changing a member's name orphans its saved rows."""
        return self.name.lower()


class PipelineCounters:
    """Thread-safe counts for every ``PipelineCounter``, all starting at zero.

    Log handlers increment from non-loop threads, so every read and write takes the lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[PipelineCounter, int] = dict.fromkeys(PipelineCounter, 0)
        self._unsaved: dict[tuple[PipelineCounter, float], UnsavedSlice] = {}

    def increment(self, counter: PipelineCounter, n: int = 1) -> None:
        """Add ``n`` to ``counter``, and to its unsaved slice for the current time."""
        if n <= 0:
            return
        with self._lock:
            self._counts[counter] += n
            now = time.time()
            slice_start = now - now % SLICE_SECONDS
            current = self._unsaved.get((counter, slice_start))
            self._unsaved[counter, slice_start] = (
                UnsavedSlice(counter, slice_start, n, now, now)
                if current is None
                else replace(current, count=current.count + n, last_ts=now)
            )

    def unsaved(self) -> list[UnsavedSlice]:
        """Return what has been counted and not yet marked saved."""
        with self._lock:
            return list(self._unsaved.values())

    def mark_saved(self, saved: Iterable[UnsavedSlice]) -> None:
        """Forget the counts in ``saved``, keeping anything counted since ``unsaved()`` returned them."""
        with self._lock:
            for item in saved:
                key = (item.counter, item.slice_start)
                current = self._unsaved[key]
                if current.count == item.count:
                    del self._unsaved[key]
                else:
                    self._unsaved[key] = replace(current, count=current.count - item.count)

    def get(self, counter: PipelineCounter) -> int:
        """Return the current count for ``counter``."""
        with self._lock:
            return self._counts[counter]

    def snapshot(self) -> dict[PipelineCounter, int]:
        """Return a copy of every counter's current count, taken under one lock acquisition."""
        with self._lock:
            return dict(self._counts)


@dataclass(frozen=True)
class ExecutionDropTotals:
    """Lost execution records in the three totals a session row and ``/telemetry/status`` carry."""

    overflow: int
    exhausted: int
    """Every loss to a write that failed, whether or not it was retried first."""

    shutdown: int


EXECUTION_WRITE_FAILURES = (
    PipelineCounter.EXECUTION_WRITE_RETRIES_EXHAUSTED,
    PipelineCounter.EXECUTION_WRITE_NON_RETRYABLE_ERROR,
    PipelineCounter.EXECUTION_WRITE_MISSING_REGISTRATION,
    PipelineCounter.EXECUTION_WRITE_NO_SESSION,
    PipelineCounter.EXECUTION_WRITE_DRAIN_FAILED,
)
"""Counters summed into ``ExecutionDropTotals.exhausted``."""


def execution_drop_totals(counters: PipelineCounters) -> ExecutionDropTotals:
    """Return the execution-record losses since process start, grouped into the three wire totals."""
    counts = counters.snapshot()
    return ExecutionDropTotals(
        overflow=counts[PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW],
        exhausted=sum(counts[counter] for counter in EXECUTION_WRITE_FAILURES),
        shutdown=counts[PipelineCounter.EXECUTION_WRITE_SHUTDOWN],
    )
