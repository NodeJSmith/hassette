"""Duration timer for state-change listeners.

Manages a delayed fire with cancellation support.  The timer fires after the
entity has remained in a matching state for the configured duration.  A separate
cancellation subscription monitors the entity and cancels the timer if the state
leaves the matching condition.
"""

import typing
from logging import getLogger

from hassette.bus.bus_timer import BusTimer

if typing.TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hassette import TaskBucket
    from hassette.bus.listeners import Subscription
    from hassette.clock import Clock
    from hassette.events.base import AnyEvent
    from hassette.types import Predicate

LOGGER = getLogger(__name__)


class DurationTimer:
    """A ``BusTimer`` for one listener's hold, with predicate-based cancellation.

    The cancellation subscription monitors the same entity and re-evaluates the
    main listener's predicates on each new event.  If the predicates no longer match
    (entity left the target state), the timer is cancelled.  If they still match,
    the timer continues — this prevents false cancellations from attribute-only
    refreshes.

    Created once per listener by ``BusService.add_listener()``.

    Attributes:
        bus_timer: The timer the hold waits on.
        duration: Hold duration in seconds.
        predicates: Main listener predicates used to decide whether to cancel on a
            new event.
        entity_id: The entity this timer is tracking.
    """

    def __init__(
        self,
        task_bucket: "TaskBucket",
        clock: "Clock",
        duration: float,
        predicates: "Predicate | None",
        entity_id: str,
        create_cancel_sub: "Callable[[], Subscription]",
        normalize_cancel_event: "Callable[[AnyEvent], AnyEvent] | None" = None,
    ) -> None:
        """Initialize the DurationTimer.

        Args:
            task_bucket: TaskBucket the hold waits and fires in.
            clock: The instance clock the hold waits on.
            duration: Hold duration in seconds.  Must be positive.
            predicates: Predicate from the main listener, used to decide whether to
                cancel when a new event arrives for the entity.
            entity_id: The entity ID being monitored.
            create_cancel_sub: Factory callback that creates (and registers) the
                cancellation subscription.  Called by ``start()`` for each new hold.
                In unit tests, pass a mock that returns a ``MagicMock()`` acting as
                a ``Subscription``.
            normalize_cancel_event: Strips HA-specific transition state (e.g. old_state)
                from an event before cancel predicate evaluation. When None, the event
                is passed through unchanged.
        """
        self.bus_timer = BusTimer(task_bucket, clock, "hold")
        self.duration = duration
        self.predicates = predicates
        self.entity_id = entity_id
        self._create_cancel_sub = create_cancel_sub
        self._normalize_cancel_event = normalize_cancel_event
        self._cancel_sub: Subscription | None = None

    @property
    def is_active(self) -> bool:
        """True while a hold is waiting (started but not yet fired or cancelled)."""
        return self.bus_timer.armed is not None

    def start(
        self,
        on_fire: "Callable[[], Awaitable[None]]",
        override_duration: float | None = None,
    ) -> None:
        """Start the hold, replacing one already waiting.

        The hold gets a fresh cancellation subscription, which lasts until it fires or is cancelled.

        Args:
            on_fire: Async zero-arg callable invoked when the hold elapses.
            override_duration: If provided, wait this many seconds instead of
                ``self.duration``.  Used by the immediate-fire elapsed-time path to
                start the timer for the remaining hold time rather than the full
                duration.
        """
        self.cancel()
        self._cancel_sub = self._create_cancel_sub()

        async def fire() -> None:
            # The hold is over, so nothing is left for the subscription to cancel.
            self.release_cancel_sub()
            await on_fire()

        self.bus_timer.arm(override_duration if override_duration is not None else self.duration, fire)

    def cancel(self) -> None:
        """Cancel a waiting hold and its cancellation subscription. A run that already fired is left alone.

        Idempotent. The subscription is removed synchronously (no ``task_bucket.spawn()``)
        to avoid shutdown-ordering dependencies.
        """
        self.bus_timer.cancel()
        self.release_cancel_sub()

    def release_cancel_sub(self) -> None:
        """Remove the cancellation subscription, if there is one."""
        if self._cancel_sub is not None:
            self._cancel_sub.cancel()
            self._cancel_sub = None

    def cancel_if_left_state(self, event: "AnyEvent", matches: "Callable[[AnyEvent], bool | None]") -> bool:
        """Cancel the hold if a state-change event shows the entity left the target state.

        Re-evaluates the main listener's hold predicates (state-value predicates
        only, excluding transition predicates like ``StateFrom``, ``StateDidChange``)
        against the new event.  If the predicates no longer match, the entity has
        left the target state and the hold is cancelled.

        When a ``normalize_cancel_event`` callable was injected at construction,
        it transforms the event before predicate evaluation — e.g. stripping
        ``old_state`` so that transition predicates do not falsely cancel.
        Without the callable the event is evaluated as-is.

        The semantics: "is the entity STILL in the target state?" — not "did it
        change TO the target state?".

        Args:
            event: The new state-change event for the monitored entity.
            matches: Evaluates ``predicates`` against the normalized event. Returns None when the predicate
                raised and the caller already recorded the failure; the hold is then cancelled without
                reporting a near-miss. Not called when no hold is waiting, or when ``predicates`` is None
                (nothing can end the hold).

        Returns:
            True when ``event`` ended a waiting hold (a ``hold_cancelled`` near-miss for the caller to report);
            False when the entity is still in the target state, no hold was waiting, or the predicate raised.
        """
        if not self.is_active or self.predicates is None:
            return False

        eval_event = self._normalize_cancel_event(event) if self._normalize_cancel_event is not None else event

        matched = matches(eval_event)
        if matched:
            # Entity is still in the target state: the hold continues.
            return False
        LOGGER.debug(
            "DurationTimer: predicates no longer match for entity=%s, cancelling timer",
            self.entity_id,
        )
        self.cancel()
        # None means the predicate raised: an error run already recorded, not a near-miss.
        return matched is False
