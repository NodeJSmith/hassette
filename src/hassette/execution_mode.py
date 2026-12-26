"""The shared overlap state machine and dispatch-bridge helpers for the bus and scheduler.

``ExecutionModeGuard`` owns the four-mode overlap behavior — ``single``, ``restart``,
``queued``, ``parallel`` — for one listener or job. It is overlap-only: it does no I/O, holds no
telemetry beyond two live counters, and never spawns a detached task. The caller supplies a
"run-and-track" callable that spawns one invocation through the caller's own task
machinery; the guard decides whether and when to call it, retains the returned task as the
cancellable handle, and (for ``queued``) drains pending factories one at a time.

This module also provides the stateless dispatch-bridge helpers — ``run_with_stall_watch``,
``run_through_guard``, ``run_parallel``, ``drain_pending_done`` — that both the
bus (``HandlerInvoker``) and the scheduler (``SchedulerService``) call to wrap the guard with a
completion-future bridge, a stall watchdog, and the drain. The module also provides
``resolve_execution_mode()``, the tier-aware mode resolution shared by both subsystems'
registration paths. The module stays a dependency-free
leaf (stdlib + ``hassette_wire`` + ``hassette.types.enums`` + ``hassette.dispatch_slots``) so neither subsystem has to
import the other.
"""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from logging import getLogger
from typing import Final

from hassette_wire import ExecutionMode, SourceTier

from hassette.dispatch_slots import DispatchSlot
from hassette.types.enums import GuardOutcome

LOGGER = getLogger(__name__)

DEFAULT_QUEUE_DEPTH = 10
"""Maximum number of pending invocations held for a ``queued`` listener (matching Home Assistant).

Passed to the guard's constructor so a future ``max`` parameter overrides the value with no
change to the guard's shape.
"""

STALL_THRESHOLD_SECONDS: float = 60.0
"""The stall threshold's floor, and its value when an invocation has no timeout. ``stall_threshold``
reads it at call time, when an invocation starts. It is never a default argument: a default binds at
definition time and would defeat test patches."""

STALL_TIMEOUT_FRACTION: float = 0.8
"""Fraction of an invocation's effective timeout it may hold its guard before the stall WARNING."""

RunAndTrack = Callable[[], asyncio.Task[None]]
"""A caller-supplied callable that spawns one handler invocation and returns its task."""

CURRENT_INVOCATION: ContextVar[asyncio.Task[None] | None] = ContextVar("CURRENT_INVOCATION", default=None)
"""The invocation task whose callback is running in the current context.

Set by ``run_with_stall_watch`` inside the invocation task. Context propagates into a sync
callback's worker thread and from there into any coroutine it submits back to the loop (the sync
facades), so ``ExecutionModeGuard.release`` can recognize a release issued from the invocation's
own callback even when it runs in a different task.
"""


def resolve_execution_mode(mode: "ExecutionMode | str | None", source_tier: SourceTier) -> ExecutionMode:
    """Resolve a registration-time ``mode`` argument to a concrete ``ExecutionMode``.

    Shared by the bus and scheduler so both registration paths apply the same tier-aware
    default and string-coercion rule. An omitted mode (``None``) resolves to ``parallel`` for
    framework registrations and ``single`` for app registrations. An explicit mode always wins.
    A raw string is coerced here so an invalid value raises a clear ``ValueError`` at
    registration time rather than surfacing later as an attribute error.
    """
    if mode is None:
        return ExecutionMode.PARALLEL if source_tier == "framework" else ExecutionMode.SINGLE
    if isinstance(mode, ExecutionMode):
        return mode
    try:
        return ExecutionMode(mode)
    except ValueError as exc:
        valid = ", ".join(repr(m.value) for m in ExecutionMode)
        raise ValueError(f"Invalid execution mode {mode!r}; must be one of {valid}") from exc


def resolve_effective_timeout(
    timeout: float | None, timeout_disabled: bool, default_resolver: Callable[[], float | None]
) -> float | None:
    """Return the timeout enforced for one invocation, or ``None`` if it has none.

    ``timeout_disabled`` wins, then the per-registration ``timeout``, then the global default.
    ``default_resolver`` is only called when the default applies, and callers invoke this at fire
    time so a hot-reloaded config takes effect.
    """
    if timeout_disabled:
        return None
    return timeout if timeout is not None else default_resolver()


def stall_threshold(effective_timeout: float | None) -> float:
    """Return how long an invocation with this effective timeout may hold its guard before the stall WARNING.

    A declared timeout says how long is normal, so the threshold follows it. It never drops below
    ``STALL_THRESHOLD_SECONDS``, which also applies when there is no timeout.
    """
    if effective_timeout is None:
        return STALL_THRESHOLD_SECONDS
    return max(STALL_THRESHOLD_SECONDS, STALL_TIMEOUT_FRACTION * effective_timeout)


def describe_stall_threshold(threshold: float, effective_timeout: float | None) -> str:
    """Format a stall threshold and where it came from, for the stall WARNING text."""
    if effective_timeout is None or threshold <= STALL_THRESHOLD_SECONDS:
        return f"{threshold:.0f}s (the default stall threshold)"
    return f"{threshold:.0f}s ({STALL_TIMEOUT_FRACTION:.0%} of its {effective_timeout:.0f}s timeout)"


class InvocationSkipped(Exception):  # noqa: N818 - a control signal, not an error
    """Raised by a guard factory that declines to start its invocation because its owner has stopped.

    ``ExecutionModeGuard.drain_next`` drops the factory quietly and moves on to the next; ``run_through_guard``
    turns it into ``GuardOutcome.OWNER_STOPPED``. The factory resolves its own completion bridge before raising.
    """


class ExecutionModeGuard:
    """Per-listener (or per-job) overlap state machine for the four execution modes.

    One instance exists per listener or job. The guard tracks at most one running invocation for
    ``single``/``restart``/``queued`` and serializes its critical section with an internal lock
    so concurrently-spawned dispatch tasks cannot interleave a ``restart`` cancel-and-replace.

    A ``parallel`` listener still gets a guard, because ``release()`` and the counters are
    mode-agnostic, but its invocations go through ``run_parallel()`` and never reach ``run()``:
    ``HandlerInvoker`` and ``SchedulerService`` branch to it first. ``run()`` raises
    ``RuntimeError`` for a parallel guard.
    """

    __slots__ = ("_cap", "_lock", "_mode", "current_task", "dropped", "pending", "released", "suppressed", "unwinding")

    def __init__(self, mode: ExecutionMode, cap: int = DEFAULT_QUEUE_DEPTH) -> None:
        self._mode: Final[ExecutionMode] = mode
        self._cap = cap
        self._lock = asyncio.Lock()
        self.current_task: asyncio.Task[None] | None = None
        # Logically bounded to ``_cap`` via the explicit length check in ``run_queued``, NOT via
        # ``deque(maxlen=_cap)``: a maxlen deque evicts the OLDEST (leftmost) entry on overflow,
        # but the spec requires dropping the NEWEST trigger. Do not replace with ``maxlen``.
        self.pending: deque[RunAndTrack] = deque()
        self.suppressed = 0
        self.dropped = 0
        self.released = False
        """Set by ``release()`` / ``release_keeping_caller()``. A released guard starts no further run."""
        self.unwinding: asyncio.Task[None] | None = None
        """The run ``detach()`` took from ``current_task``. A repeated release waits on it, not on nothing."""

    async def run(self, run_and_track: RunAndTrack) -> GuardOutcome:
        """Apply the listener's mode to one trigger.

        ``run_and_track`` spawns a fresh handler-invocation task and returns it. For
        ``single``/``restart``/``queued`` the guard decides whether and when to call this
        callable and retains the returned task as its cancellable handle.

        Raises:
            RuntimeError: The guard is in ``parallel`` mode. Parallel invocations go through
                ``run_parallel()``, not this method.
            InvocationSkipped: The guard was released, before this trigger arrived or while a
                ``restart`` waited for the previous run to unwind.
        """
        if self._mode is ExecutionMode.PARALLEL:
            raise RuntimeError("parallel invocations go through run_parallel(), not ExecutionModeGuard.run()")

        async with self._lock:
            if self.released:
                raise InvocationSkipped
            if self._mode is ExecutionMode.SINGLE:
                return self.run_single(run_and_track)
            if self._mode is ExecutionMode.RESTART:
                return await self.run_restart(run_and_track)
            return self.run_queued(run_and_track)

    def run_single(self, run_and_track: RunAndTrack) -> GuardOutcome:
        """Start the handler unless the previous invocation is still running.

        Returns:
            ``GuardOutcome.RAN`` when started, ``GuardOutcome.SUPPRESSED`` when the listener is busy.
        """
        if self.is_running():
            self.suppressed += 1
            LOGGER.debug("single-mode listener busy; suppressing re-fire (suppressed=%d)", self.suppressed)
            return GuardOutcome.SUPPRESSED
        self.current_task = run_and_track()
        return GuardOutcome.RAN

    async def run_restart(self, run_and_track: RunAndTrack) -> GuardOutcome:
        """Cancel any running invocation, wait for it to settle, then start a fresh one.

        Returns:
            ``GuardOutcome.RAN``; restart mode always runs the newest trigger.
        """
        task = self.current_task
        if task is not None and not task.done():
            task.cancel()
            # gather(return_exceptions=True) captures the child's CancelledError as a result rather
            # than propagating it into this awaiting coroutine — the lock stays held throughout so no
            # third trigger interleaves the cancel-and-replace.
            await asyncio.gather(task, return_exceptions=True)
            # A release during that wait means the guard's owner is gone: start nothing.
            if self.released:
                raise InvocationSkipped
        self.current_task = run_and_track()
        return GuardOutcome.RAN

    def run_queued(self, run_and_track: RunAndTrack) -> GuardOutcome:
        """Start the handler if idle, otherwise queue it behind the running invocation up to the cap.

        Returns:
            ``GuardOutcome.RAN`` when started, ``GuardOutcome.QUEUED_ACCEPTED`` when queued, or
            ``GuardOutcome.DROPPED`` when the queue is full and the newest trigger is discarded.
        """
        if self.is_running():
            if len(self.pending) >= self._cap:
                self.dropped += 1
                LOGGER.debug("queued listener at cap=%d; dropping newest trigger (dropped=%d)", self._cap, self.dropped)
                return GuardOutcome.DROPPED
            self.pending.append(run_and_track)
            return GuardOutcome.QUEUED_ACCEPTED
        self.start_queued(run_and_track)
        return GuardOutcome.RAN

    def start_queued(self, run_and_track: RunAndTrack) -> None:
        """Spawn a queued invocation and arrange to drain the next factory when it completes."""
        task = run_and_track()
        self.current_task = task
        task.add_done_callback(self.drain_next)

    def drain_next(self, done_task: asyncio.Task[None]) -> None:
        """Done-callback: start the next queued factory, one at a time, in arrival order.

        Runs without the lock: asyncio invokes done-callbacks on the single event-loop thread, so
        ``current_task``/``pending`` access here cannot race the lock-held paths in ``run`` —
        adding a lock would deadlock (the callback fires synchronously from task completion).
        """
        # A release clears ``pending`` and detaches ``current_task``; if one ran, drain nothing.
        if self.released or self.current_task is not done_task:
            return
        self.current_task = None
        # Drain in arrival order. If a factory raises synchronously, drop it and try the next so a
        # single failed spawn cannot strand the rest of the queue with no live task to re-trigger it.
        # A dropped factory is responsible for resolving its own completion bridge on the way out
        # (see ``run_through_guard``), so dropping it here never parks its dispatch task.
        while self.pending:
            run_and_track = self.pending.popleft()
            try:
                task = run_and_track()
            except InvocationSkipped:
                LOGGER.debug("queued invocation declined to start; dropping it and draining the next")
                continue
            except Exception:
                LOGGER.exception("queued invocation failed to start; dropping it and draining the next")
                continue
            self.current_task = task
            task.add_done_callback(self.drain_next)
            return

    def is_running(self) -> bool:
        """Return True while the tracked invocation task exists and has not finished."""
        return self.current_task is not None and not self.current_task.done()

    def release(self, pending_done: set[asyncio.Future[None]]) -> None:
        """Cancel the tracked run and drop every pending trigger. The guard starts no further run.

        Called when a listener is cancelled or a job is removed. The tracked run is cancelled even
        when ``release`` is called from inside it, so a bus handler that cancels its own subscription
        is stopped, as ``Listener.cancel`` promises. Nothing waits for the cancelled run to unwind:
        it lives in its owner's ``TaskBucket``, whose task-cancel stage settles it at shutdown.

        ``pending_done`` holds the completion futures of dispatch tasks parked on this guard. They
        resolve once the cancelled run has finished unwinding, or at once when no run is live. A repeated
        release finds no tracked run, so it waits on the run the first release detached while that run is
        still unwinding (``unwinding``). A run that is already being cancelled, such as one a restart is
        waiting on, isn't cancelled again, so a second cancellation can't cut its cleanup short. A handler that
        swallows its cancellation therefore keeps running after release; its bucket's shutdown stage settles it.
        """
        task = self.detach()
        if task is not None and not task.cancelling():
            task.cancel()
        resolve_after(task or self.live_unwinding(), pending_done)

    def release_keeping_caller(self, pending_done: set[asyncio.Future[None]]) -> None:
        """Release like ``release()``, but leave the tracked run going when it is the caller.

        Used only by scheduler replace, so a job that replaces itself from its own callback keeps
        running (#2650). For an async callback the caller is the tracked task itself; for a sync
        callback it is a facade task, recognized through ``CURRENT_INVOCATION``. Any other tracked
        run is cancelled as in ``release()``, unless it is already being cancelled. As in ``release()``, a
        repeated call waits on the run an earlier release detached while it is still unwinding.
        """
        task = self.detach()
        if (
            task is not None
            and not task.cancelling()
            and task is not asyncio.current_task()
            and task is not CURRENT_INVOCATION.get()
        ):
            task.cancel()
        resolve_after(task or self.live_unwinding(), pending_done)

    def detach(self) -> asyncio.Task[None] | None:
        """Mark the guard released, drop pending triggers, and return the live tracked run, if any.

        Released is permanent: the guard starts no further run, and a later trigger is skipped. The
        returned run is also recorded in ``unwinding``, so a repeated release can still wait on it.
        """
        self.released = True
        self.pending.clear()
        task = self.current_task
        self.current_task = None
        if task is None or task.done():
            return None
        self.unwinding = task
        return task

    def live_unwinding(self) -> asyncio.Task[None] | None:
        """Return the run an earlier release detached while it hasn't finished, else None."""
        task = self.unwinding
        if task is None or task.done():
            self.unwinding = None
            return None
        return task


async def run_with_stall_watch(
    invoke: Callable[[], Awaitable[None]],
    warn: Callable[[float, float | None], None],
    resolve_timeout: Callable[[], float | None],
) -> None:
    """Run one invocation; call ``warn(threshold, effective_timeout)`` if it holds past its stall threshold.

    The timeout is resolved here, when the invocation starts, rather than when it was triggered: a
    ``queued`` invocation can wait through a config reload. ``invoke`` resolves the timeout it enforces
    before its first suspension, so both read the same config.

    ``warn`` receives the values the watchdog armed with, so a logged stall message can never disagree
    with when the watchdog fired.
    """
    effective_timeout = resolve_timeout()
    threshold = stall_threshold(effective_timeout)
    watchdog = asyncio.get_running_loop().call_later(threshold, warn, threshold, effective_timeout)
    token = CURRENT_INVOCATION.set(asyncio.current_task())
    try:
        await invoke()
    finally:
        CURRENT_INVOCATION.reset(token)
        watchdog.cancel()


async def run_through_guard(
    guard: ExecutionModeGuard,
    spawn: Callable[..., asyncio.Task[None]],
    pending_done: set[asyncio.Future[None]],
    invoke: Callable[[], Awaitable[None]],
    warn: Callable[[float, float | None], None],
    spawn_name: str,
    resolve_timeout: Callable[[], float | None],
    *,
    owner_running: Callable[[], bool],
    slot: DispatchSlot | None = None,
) -> GuardOutcome:
    """Route one non-parallel invocation through ``guard``, bridging completion via a future.

    Returns the guard's ``GuardOutcome``, once the invocation has ended or been dropped, so a caller can tell a
    ``SUPPRESSED`` or ``DROPPED`` trigger from one that ran.

    PRECONDITION: the caller must route ``parallel`` through ``run_parallel`` — this function is
    the single/restart/queued path only.

    The parameters fall into three groups: the overlap state (``guard``, ``pending_done``), the
    invocation (``invoke``, ``warn``, ``resolve_timeout``), and the task machinery (``spawn``,
    ``spawn_name``), plus ``owner_running``, a lifecycle predicate. ``spawn`` and ``owner_running`` are bare
    callables rather than a ``TaskBucket`` so this module stays a dependency-free leaf.

    ``owner_running`` is checked each time the guard is about to start the invocation, not only when the
    trigger arrives: a ``queued`` invocation can wait behind a running one past its owner's stop, and a
    ``restart`` waits for the previous invocation to unwind. Once it returns False the invocation doesn't
    start, its completion bridge resolves, and the call returns ``GuardOutcome.OWNER_STOPPED``; a queued invocation
    skipped this way is dropped from the queue as the guard drains it, and its original call (which
    first saw ``QUEUED_ACCEPTED``) returns ``OWNER_STOPPED`` once the skip happens. A queued invocation that
    runs keeps ``QUEUED_ACCEPTED``.

    ``slot`` is the bus dispatch slot this trigger holds, given up while it waits in a ``queued`` listener's line.

    Completion bridge: every call adds one future to ``pending_done``, and the outer task parks
    on that future until something resolves it. Three paths do:

    - The spawned task's done-callback, installed by ``run_and_track``. Fires when the task
      completes, which may be after this function returns.
    - ``run_and_track`` itself, when ``spawn`` raises (a cross-thread spawn timing out, say) and so no
      task exists to carry that callback. It resolves before re-raising because the error may
      never reach a caller: ``guard.drain_next`` drops such a factory and keeps draining.
      Resolving here rather than in ``drain_next`` is not a preference — ``drain_next`` holds
      only the opaque factory and never sees ``pending_done``.
    - ``guard.release()`` / ``guard.release_keeping_caller()``, which drain ``pending_done`` once the
      released run has ended, covering futures whose factory was dropped without ever running (the
      QUEUED_ACCEPTED-then-released case).

    A future missed by all three parks its outer task forever.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()
    pending_done.add(done)
    skipped = False
    in_line = False

    def resolve_done() -> None:
        pending_done.discard(done)
        if not done.done():
            done.set_result(None)

    def run_and_track() -> asyncio.Task[None]:
        nonlocal skipped, in_line
        if not owner_running():
            skipped = True
            resolve_done()
            raise InvocationSkipped
        if in_line and slot is not None:
            in_line = False
            slot.resume()
        try:
            task = spawn(run_with_stall_watch(invoke, warn, resolve_timeout), name=spawn_name)
        except BaseException:
            # No task, so nothing below will ever fire the done-callback — see the completion
            # bridge notes in the docstring for why this must resolve here. Same shape as the
            # by-hand unwind in ``BusService._spawn_dispatch_task``, which releases its
            # semaphore permit under the same circumstances.
            resolve_done()
            raise
        task.add_done_callback(lambda _t: resolve_done())
        return task

    try:
        outcome = await guard.run(run_and_track)
    except InvocationSkipped:
        # The guard itself raises this when it was released, and no factory ran to resolve ``done``.
        resolve_done()
        return GuardOutcome.OWNER_STOPPED
    if outcome in (GuardOutcome.SUPPRESSED, GuardOutcome.DROPPED):
        resolve_done()
        return outcome
    if outcome is GuardOutcome.QUEUED_ACCEPTED and slot is not None:
        in_line = True
        slot.pause()
    await done
    return GuardOutcome.OWNER_STOPPED if skipped else outcome


async def run_parallel(
    spawn: Callable[..., asyncio.Task[None]], invoke: Callable[[], Awaitable[None]], spawn_name: str
) -> None:
    """Run one ``parallel`` invocation as a task from ``spawn`` and wait for it to end.

    A parallel guard tracks nothing, so removing the listener or job can't cancel its invocation.
    ``spawn`` must therefore place the task in its owner's task bucket, where the owner's teardown
    cancels it or reports it pending. Cancelling this wait cancels the invocation too, without
    waiting for it to unwind (the owner's bucket still tracks it). The owner cancelling the
    invocation ends the wait without raising here. Any other exception from the invocation, or from
    ``spawn``, propagates.
    """
    task = spawn(invoke(), name=spawn_name)
    try:
        await asyncio.wait([task])
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not task.cancelled():
        task.result()


def resolve_after(task: asyncio.Task[None] | None, pending_done: set[asyncio.Future[None]]) -> None:
    """Drain ``pending_done`` once ``task`` has finished, or at once when there is no task.

    Resolving while a released run is still unwinding would unpark its dispatch task early, so the
    dispatch would report completion before the run ended.
    """
    if task is None:
        drain_pending_done(pending_done)
    else:
        task.add_done_callback(lambda _t: drain_pending_done(pending_done))


def drain_pending_done(pending_done: set[asyncio.Future[None]]) -> None:
    """Resolve every unresolved completion future. Call after ``guard.release()``."""
    # Copy first: resolving discards from the set via each future's resolve_done closure,
    # so iterating the live set would mutate it mid-iteration.
    for done in list(pending_done):
        pending_done.discard(done)
        if not done.done():
            done.set_result(None)
