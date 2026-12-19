"""The correlation fields of one handler or job execution, and the marker that publishes it to off-loop readers."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, kw_only=True)
class ExecutionContext:
    """Correlation fields identifying one handler or job execution.

    Built at the call site (``execute_handler``/``execute_job``) and passed whole to
    ``CommandExecutor.bind_execution_context``, which binds every field as a structlog
    contextvar. A new correlation field is added here and bound there; callers that don't
    set it are unaffected. ``unbind_execution_context`` unbinds every field by name.

    An empty ``app_key`` is normalized to ``None`` on construction, so every consumer sees
    the same value.
    """

    app_key: str | None
    instance_name: str | None
    execution_kind: Literal["handler", "job"] | None = None
    listener_id: int | None = None
    job_id: int | None = None

    def __post_init__(self) -> None:
        if not self.app_key:
            object.__setattr__(self, "app_key", None)


@dataclass(frozen=True)
class ExecutionMarker:
    """Immutable snapshot of the execution currently holding the loop thread.

    Published to ``CommandExecutor.current_execution`` via a single atomic attribute
    assignment so an off-loop watchdog thread can read it without a lock. A separate OS
    thread cannot read another thread's ``ContextVar``, so the blocking-IO watchdog reads
    this plain attribute instead of ``CURRENT_EXECUTION_ID``. Frozen (immutable) so a reader
    can never observe a half-mutated marker — replacement is always a whole-object rebind.

    Single-slot semantics: the marker reflects the most recent ``bind_execution_context``
    that has not yet been unbound. While the loop thread is *frozen* by a blocking call no
    interleaving occurs, so the marker usually names the execution that froze it. But a handler
    that yields (``await``) and is then displaced by another execution leaves a stale marker:
    the loop is responsive across the ``await``, yet a later synchronous block by the *displacing*
    execution (or by framework code) makes the single slot name the wrong owner. ``task_id`` guards
    against this — a reader compares it against the task actually running on the loop during the
    freeze and refuses to attribute when they differ (see ``LoopWatchdog`` and the Tier 2 guard).

    ``started_at`` is ``time.monotonic()`` (process-wide, readable across threads) for measuring
    how long the execution has held the loop. ``task_id`` is ``id(asyncio.current_task())`` captured
    at bind — the identity of the asyncio Task that owns this execution.
    """

    app_key: str | None
    instance_name: str | None
    execution_id: str
    started_at: float
    task_id: int | None = None
    """``id()`` of the owning ``asyncio.Task``, or ``None`` if bound outside a task."""
    listener_id: int | None = None
    """Listener row id when the execution is a bus handler, else ``None``."""
    job_id: int | None = None
    """Scheduled-job row id when the execution is a job, else ``None``."""
