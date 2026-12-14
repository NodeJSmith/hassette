"""Duration timer for state-change listeners.

Manages a delayed fire with cancellation support.  The timer fires after the
entity has remained in a matching state for the configured duration.  A separate
cancellation subscription monitors the entity and cancels the timer if the state
leaves the matching condition.
"""

import asyncio
import typing
from logging import getLogger

if typing.TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hassette import TaskBucket
    from hassette.bus.listeners import Subscription
    from hassette.events.base import AnyEvent
    from hassette.types import Predicate

LOGGER = getLogger(__name__)


async def sleep_for_hold(seconds: float) -> None:
    """Wait out a hold.

    Looked up at call time, so tests can replace it with a virtual clock.
    """
    await asyncio.sleep(seconds)


class DurationTimer:
    """Manages a single delayed-fire task with predicate-based cancellation.

    Follows the ``RateLimiter`` pattern: owns a single ``asyncio.Task``, provides
    ``start()`` / ``cancel()`` / ``is_active``, and is created once per listener
    by ``BusService.add_listener()``.

    The cancellation subscription monitors the same entity and re-evaluates the
    main listener's predicates on each new event.  If the predicates no longer match
    (entity left the target state), the timer is cancelled.  If they still match,
    the timer continues — this prevents false cancellations from attribute-only
    refreshes.

    Attributes:
        task_bucket: TaskBucket for spawning background tasks.
        duration: Timer duration in seconds.
        predicates: Main listener predicates used to decide whether to cancel on a
            new event.
        entity_id: The entity this timer is tracking.
        owner_id: Owner identifier (same as the main listener's owner_id).
        completed: Set when the current timer cycle finishes — either by firing,
            by cancellation, or by being replaced via ``start()``. Cleared at the
            start of each new cycle. Lets callers (notably tests) await "this
            timer's lifecycle has ended" instead of sleeping past the duration.
    """

    def __init__(
        self,
        task_bucket: "TaskBucket",
        duration: float,
        predicates: "Predicate | None",
        entity_id: str,
        owner_id: str,
        create_cancel_sub: "Callable[[], Subscription]",
        on_cancel: "Callable[[], None] | None" = None,
        normalize_cancel_event: "Callable[[AnyEvent], AnyEvent] | None" = None,
    ) -> None:
        """Initialize the DurationTimer.

        Args:
            task_bucket: TaskBucket for spawning background tasks.
            duration: Timer duration in seconds.  Must be positive.
            predicates: Predicate from the main listener, used to decide whether to
                cancel when a new event arrives for the entity.
            entity_id: The entity ID being monitored.
            owner_id: Owner identifier from the main listener.
            create_cancel_sub: Factory callback that creates (and registers) the
                cancellation subscription.  Called in ``start()`` whenever the
                existing sub has been consumed or is None.  In unit tests, pass a
                mock that returns a ``MagicMock()`` acting as a ``Subscription``.
            on_cancel: Optional callback invoked when an active timer is cancelled
                (not fired).  Used by BusService to decrement the active timer counter.
            normalize_cancel_event: Strips HA-specific transition state (e.g. old_state)
                from an event before cancel predicate evaluation. When None, the event
                is passed through unchanged.
        """
        self.task_bucket = task_bucket
        self.duration = duration
        self.predicates = predicates
        self.entity_id = entity_id
        self.owner_id = owner_id
        self._create_cancel_sub = create_cancel_sub
        self._on_cancel = on_cancel
        self._normalize_cancel_event = normalize_cancel_event

        self._task: asyncio.Task[None] | None = None
        self._cancel_sub: Subscription | None = None
        self._cancelled = False
        self.completed = asyncio.Event()

    @property
    def is_active(self) -> bool:
        """True when a timer task is pending (started but not yet fired or cancelled)."""
        return self._task is not None and not self._task.done()

    def start(
        self,
        on_fire: "Callable[[], Awaitable[None]]",
        override_duration: float | None = None,
    ) -> None:
        """Start (or restart) the duration timer.

        If a previous task is running it is cancelled first.  A fresh cancellation
        subscription is created if the current one has been consumed or is None,
        ensuring each timer cycle has an active cancellation path.

        Clears ``_cancelled`` so that a previously-cancelled timer can be restarted
        when the entity re-enters the target state.  The flag is only set transiently
        during a cancel cycle to guard an in-flight ``delayed_fire`` coroutine; once
        ``start()`` is called again, the new task replaces the old cycle entirely.

        Args:
            on_fire: Async zero-arg callable invoked when the timer elapses.
            override_duration: If provided, sleep for this many seconds instead of
                ``self.duration``.  Used by the immediate-fire elapsed-time path to
                start the timer for the remaining hold time rather than the full
                duration.
        """
        # Cancel any previous cycle via the normal cancellation path so the
        # on_cancel callback fires and bookkeeping stays consistent on restart.
        if self._task and not self._task.done():
            self.cancel()  # sets the OLD completed event

        # Clear the cancelled guard so this new cycle runs normally.
        self._cancelled = False

        # Fresh event for the NEW cycle — must be cleared after the cancel() call
        # above (which sets the old event), not before, or a caller awaiting the
        # old event across a restart would see it fire prematurely.
        self.completed = asyncio.Event()

        # Capture this cycle's Event by reference now, not via a live `self.completed`
        # lookup inside delayed_fire(). asyncio.Task.cancel() only requests
        # cancellation — CancelledError is delivered on a later loop iteration — so a
        # stale, just-cancelled delayed_fire() can still be running its exception
        # handler after a subsequent start() has already reassigned self.completed to
        # a new cycle's Event. Without this capture, the stale handler's
        # `self.completed.set()` would spuriously complete the NEW cycle instead of
        # the one it actually belongs to.
        cycle_completed = self.completed

        # Re-create the cancellation subscription if it has been consumed or is absent.
        if self._cancel_sub is None:
            self._cancel_sub = self._create_cancel_sub()

        sleep_duration = override_duration if override_duration is not None else self.duration

        async def delayed_fire() -> None:
            try:
                await sleep_for_hold(sleep_duration)
            except asyncio.CancelledError:  # noqa: ASYNC103 — expected: start() replaced us or cancel() ran
                cycle_completed.set()
                return  # noqa: ASYNC104
            # Guard: if the timer was cancelled while sleeping, do not fire.
            if self._cancelled:
                cycle_completed.set()
                return
            # Clear the task reference before firing — is_active returns False from here.
            self._task = None
            # Cancel the cancellation subscription — entity is now in confirmed state.
            if self._cancel_sub is not None:
                self._cancel_sub.cancel()
                self._cancel_sub = None
            # Guarantee cycle_completed.set() even if on_fire() raises — completed is
            # documented to mark every completed timer lifecycle, and callers waiting on
            # it must not hang just because the fire callback failed. The exception still
            # propagates so task_bucket error handling/telemetry sees it.
            try:
                await on_fire()
            finally:
                cycle_completed.set()

        self._task = self.task_bucket.spawn(delayed_fire(), name="bus:duration_timer")

    def cancel(self) -> None:
        """Cancel any pending timer task and the cancellation subscription.

        Idempotent — safe to call multiple times.  The ``_cancelled`` flag is set
        first (mirroring ``RateLimiter.cancel()``) so that any in-flight
        ``delayed_fire`` coroutine sees it and skips the ``on_fire`` callback.

        The cancellation subscription is removed synchronously (no
        ``task_bucket.spawn()``) to avoid shutdown-ordering dependencies.

        ``start()`` clears ``_cancelled`` to enable timer restart when the entity
        re-enters the target state.  After ``Listener.cancel()``, no further
        ``start()`` calls should occur — ``BusService._dispatch`` guards this with
        a ``listener.is_cancelled`` check.
        """
        self._cancelled = True  # idempotency guard — MUST be first

        task = self._task
        had_pending_task = task is not None and not task.done()

        if task is not None and not task.done():
            task.cancel()
        self._task = None

        if self._cancel_sub is not None:
            self._cancel_sub.cancel()
            self._cancel_sub = None

        if had_pending_task and self._on_cancel is not None:
            self._on_cancel()

        # Only mark this cycle complete here when we actually interrupted a
        # pending task. delayed_fire() clears self._task before awaiting
        # on_fire() (see start()), so a cancel() arriving while on_fire() is
        # still in flight has nothing left to cancel — had_pending_task is
        # False. In that case delayed_fire()'s own finally is what sets
        # completed, once the in-flight fire callback actually exits. Setting
        # it here too would let a waiter resume while the handler is still
        # running, contradicting the documented lifecycle-completion semantics.
        if had_pending_task:
            self.completed.set()

    def cancel_if_left_state(self, event: "AnyEvent", matches: "Callable[[AnyEvent], bool | None]") -> bool:
        """Cancel the timer if a state-change event shows the entity left the target state.

        Re-evaluates the main listener's hold predicates (state-value predicates
        only, excluding transition predicates like ``StateFrom``, ``StateDidChange``)
        against the new event.  If the predicates no longer match, the entity has
        left the target state and the timer is cancelled.

        When a ``normalize_cancel_event`` callable was injected at construction,
        it transforms the event before predicate evaluation — e.g. stripping
        ``old_state`` so that transition predicates do not falsely cancel.
        Without the callable the event is evaluated as-is.

        The semantics: "is the entity STILL in the target state?" — not "did it
        change TO the target state?".

        Args:
            event: The new state-change event for the monitored entity.
            matches: Evaluates ``predicates`` against the normalized event. Returns None when the predicate
                raised and the caller already recorded the failure; the timer is then cancelled without
                reporting a near-miss. Not called when ``predicates`` is None (nothing can end the hold).

        Returns:
            True when ``event`` ended an active hold (a ``hold_cancelled`` near-miss for the caller to report);
            False when the entity is still in the target state, no hold was active, or the predicate raised.
        """
        if self._cancelled or self.predicates is None:
            return False

        eval_event = self._normalize_cancel_event(event) if self._normalize_cancel_event is not None else event

        matched = matches(eval_event)
        if matched:
            # Entity is still in the target state: the timer continues.
            return False
        LOGGER.debug(
            "DurationTimer: predicates no longer match for entity=%s, cancelling timer",
            self.entity_id,
        )
        was_active = self.is_active
        self.cancel()
        # None means the predicate raised: an error run already recorded, not a near-miss.
        return was_active and matched is False
