import asyncio
import time
import typing
from typing import Any, Protocol

from hassette_wire import ResourceStatus

from hassette.resources.shutdown_outcome import ShutdownOutcome
from hassette.types.types import CoroLikeT

if typing.TYPE_CHECKING:
    from hassette.types.enums import ResourceRole


class _TaskBucketP(Protocol):
    def spawn(self, coro: CoroLikeT, *, name: str | None = None) -> asyncio.Task: ...
    def cancel_all_sync(self) -> None: ...
    async def cancel_all(self, *, timeout: float | None = None) -> "tuple[str, ...]": ...
    def reset_for_restart(self) -> None: ...
    def tracks(self, task: asyncio.Task[Any]) -> bool: ...


class _LifecycleConfigP(Protocol):
    shutdown_timeout_seconds: float
    task_cancellation_timeout_seconds: float


class _HassetteConfigP(Protocol):
    lifecycle: _LifecycleConfigP


class _HassetteP(Protocol):
    config: _HassetteConfigP
    shutdown_event: asyncio.Event
    loop: asyncio.AbstractEventLoop
    loop_thread_id: int | None

    async def send_event(self, event: Any) -> None: ...
    def report_failure(self, owner: Any, exc: BaseException, *, note: str | None = None) -> None: ...
    def record_service_status(self, resource: Any) -> None: ...


# shim for typing only - LifecycleMixin needs these attributes to be present
# but we don't want to enforce inheritance from Resource or HassetteBase at runtime
if typing.TYPE_CHECKING:
    from logging import Logger

    class _LifecycleHostP(Protocol):
        lifecycle_logger: Logger
        hassette: _HassetteP
        role: ResourceRole
        class_name: str
        unique_name: str
        task_bucket: _TaskBucketP
        parent: Any
        children: "list[Any]"

        async def initialize(self, *args, **kwargs) -> None: ...
        async def _initialize_body(self) -> None: ...
        async def _shutdown_body(self) -> ShutdownOutcome: ...
        def _force_terminal(self) -> None: ...
else:

    class _LifecycleHostP:  # runtime stub (empty)
        pass


class LifecycleMixin(_LifecycleHostP):
    ready_event: asyncio.Event
    """Event to signal readiness of the instance."""

    shutdown_event: asyncio.Event
    """Event to signal shutdown of the instance."""

    _ready_reason: str | None
    """Optional reason for readiness or lack thereof."""

    _init_task: asyncio.Task | None = None
    """The one resource-owned initialization attempt, including direct ``initialize()`` calls.

    Authoritative: every initialization path (``start()`` and a direct ``initialize()``)
    is tracked by this single task. Concurrent initialization callers join this task rather than
    each starting their own attempt.
    """

    _pending_start_task: asyncio.Task | None = None
    """``start()``'s own joiner task. Stays set for the entire duration of the joiner's
    ``initialize()`` call -- including the full run of ``_init_task`` once ``coordinate_initialize()``
    creates it -- and is cleared only when the joiner itself finishes (via its own done-callback)
    or when a ``shutdown()`` cancels it. The two fields are therefore both non-``None`` for
    most of a normal initialization, not just briefly at the start.

    ``start()`` does not assign ``_init_task`` synchronously -- that only happens once the
    joiner actually runs ``coordinate_initialize()``, which can be several event-loop turns
    later. Without this field, a ``shutdown()`` called immediately after ``start()`` (before the
    joiner gets a turn) would see no active initializer and complete cleanly, only for the
    still-pending joiner to resume afterward and initialize the resource anyway -- leaving it
    running after an explicit shutdown. ``coordinate_shutdown()`` therefore cancels and clears
    this task on every call. A joiner found here while a shutdown attempt runs was queued after the
    latest ``shutdown()`` call, and waits for the attempt's outcome unless a later ``shutdown()`` cancels it.
    """

    _shutdown_task: asyncio.Task | None = None
    """The one resource-owned shutdown attempt. Concurrent shutdown callers join this task."""

    _shutdown_body_task: asyncio.Task | None = None
    """Non-admission diagnostic ownership of the class-specific shutdown body.

    Never decides whether a lifecycle operation may start; keeps a cancellation-resistant
    shutdown body reachable and observable until it actually completes, even after the
    shutdown coordinator itself has returned to its callers.
    """

    _shutdown_outcome: ShutdownOutcome | None = None
    """The outcome of the current shutdown attempt.

    ``None`` means no completed shutdown attempt exists (never shut down, or a shutdown attempt is still
    in progress). Cleared only when the first accepted new initialization consumes an outcome with
    ``is_restart_safe`` ``True``; an outcome with ``is_restart_safe`` ``False`` has no in-process reset path.
    """

    _shutdown_deadline: float | None = None
    """Absolute loop time by which the current shutdown attempt's operation must finish.

    Set by the operation's owner before it calls ``shutdown()`` (the root for each exit stage,
    ``AppLifecycleService`` for a runtime instance operation) and passed down to children; a caller
    joining an attempt in flight can only tighten it (``shutdown_deadline.tighten_shutdown_deadline()``).
    Leaves clamp their own bounds to it. ``None`` means no owner set one: leaves keep their own caps
    and interior nodes wait without a bound. Reset when an accepted initialization consumes the
    previous attempt.
    """

    _skip_own_shutdown_hooks: bool = False
    """Whether the current shutdown attempt skips this resource's own ``before_shutdown``/``on_shutdown``/
    ``after_shutdown``.

    Attempt state like ``_shutdown_deadline``: set by the operation's owner before it calls ``shutdown()``
    (``AppLifecycleService``, for an app instance whose initialization failed or never started) and reset
    with it. ``Resource._shutdown_body`` reads it; the framework stages after the hooks (task-bucket
    cancellation, ``cleanup()``, child shutdown) still run. Not propagated to children, so an app's
    ``Bus`` and ``Scheduler`` still remove its listeners and jobs. ``Service._shutdown_body`` ignores it.
    """

    shutdown_hook_timeout_applies: typing.ClassVar[bool] = True
    """Whether ``shutdown_timeout_seconds`` bounds this resource's shutdown hooks.

    ``False`` only for the foundation services the root stops in its foundation stage, whose
    framework steps carry fixed caps of their own; their hooks are bounded by the stage's deadline
    alone.
    """

    _previous_status: ResourceStatus = ResourceStatus.NOT_STARTED
    """Previous status of the instance."""

    _status: ResourceStatus = ResourceStatus.NOT_STARTED
    """Current status of the instance."""

    _status_changed_at: float | None = None
    """When ``status`` last changed (Unix epoch seconds); ``None`` before the first change."""

    _status_error: BaseException | None = None
    """The exception behind the current FAILED or CRASHED status; ``None`` in every other status."""

    def __init__(self) -> None:
        self.ready_event = asyncio.Event()
        self.shutdown_event = asyncio.Event()
        self._ready_reason = None
        self._previous_status = ResourceStatus.NOT_STARTED
        self._status = ResourceStatus.NOT_STARTED
        self._init_task = None
        self._pending_start_task = None
        self._shutdown_task = None
        self._shutdown_body_task = None
        self._shutdown_outcome = None
        self._shutdown_deadline = None
        self._skip_own_shutdown_hooks = False

    @property
    def shutting_down(self) -> bool:
        """Read-only diagnostic: whether the resource-owned shutdown task is active.

        Derived from ``_shutdown_task`` rather than a mutable flag — this no longer controls
        lifecycle admission (see ``hassette.resources.lifecycle`` coordinator functions).
        """
        return self._shutdown_task is not None and not self._shutdown_task.done()

    @property
    def shutdown_completed(self) -> bool:
        """Read-only diagnostic: whether a completed shutdown outcome exists.

        Derived from ``_shutdown_outcome`` rather than a mutable flag. Becomes ``True`` once a shutdown
        attempt has stored its outcome (regardless of ``is_restart_safe``), and is cleared only when the
        first accepted new initialization consumes a restart-safe outcome.
        """
        return self._shutdown_outcome is not None

    @property
    def shutdown_outcome(self) -> ShutdownOutcome | None:
        """Read-only: the current unconsumed shutdown outcome, or ``None``.

        ``None`` means no completed shutdown attempt exists yet, or a prior restart-safe outcome has already
        been consumed by a new initialization attempt. A caller that needs the exact outcome of a specific
        shutdown call should use the value ``await resource.shutdown()`` returns instead -- this property
        only reflects the current, possibly-since-superseded state.
        """
        return self._shutdown_outcome

    @property
    def is_restart_safe(self) -> bool | None:
        """Read-only: ``shutdown_outcome.is_restart_safe``, or ``None`` if no outcome exists yet."""
        outcome = self._shutdown_outcome
        return outcome.is_restart_safe if outcome is not None else None

    @property
    def status(self) -> ResourceStatus:
        """Current lifecycle status.

        Assigning a new value always applies it and logs the transition at DEBUG; assigning the
        current value is a no-op.
        """
        return self._status

    @status.setter
    def status(self, value: ResourceStatus) -> None:
        old = self._status
        if old == value:
            return

        self.lifecycle_logger.debug("%s: %s → %s", self.unique_name, old, value)

        self._previous_status = old
        self._status = value
        self._status_changed_at = time.time()
        # send_failure_status() sets it again right after moving to FAILED or CRASHED.
        self._status_error = None

    @property
    def status_changed_at(self) -> float | None:
        """When ``status`` last changed (Unix epoch seconds); ``None`` before the first change."""
        return self._status_changed_at

    @property
    def status_error(self) -> BaseException | None:
        """The exception behind the current FAILED or CRASHED status, or ``None``."""
        return self._status_error

    def is_ready(self) -> bool:
        """Check if the instance is ready.

        Returns:
            True if the instance is ready, False otherwise.
        """
        return self.ready_event.is_set()

    async def wait_ready(self, timeout: float | None = None) -> None:
        """Wait until the instance is marked as ready.

        Args:
            timeout: Optional timeout in seconds to wait for readiness. If None, wait indefinitely.

        Raises:
            TimeoutError: If the timeout is reached before the instance is ready.
        """
        if timeout is None:
            await self.ready_event.wait()
        else:
            async with asyncio.timeout(timeout):
                await self.ready_event.wait()
