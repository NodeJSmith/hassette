"""The one timer behind ``debounce=`` and ``duration=``: waits on the instance clock, then runs a callback.

``RateLimiter`` and ``DurationTimer`` each hold a ``BusTimer`` and add only what differs between them. A listener
has at most one, so what a bus is waiting on can be read from its listeners (``BusService.waiting_timers``).
"""

import typing
from dataclasses import dataclass

from whenever import TimeDelta, ZonedDateTime

if typing.TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable

    from hassette import TaskBucket
    from hassette.bus.listeners import Listener
    from hassette.clock import Clock
    from hassette.core.dispatch_tracker import DispatchTracker

BusTimerKind = typing.Literal["debounce", "hold"]
"""The listener option a timer implements: ``debounce=``, or ``duration=`` for a hold."""


@dataclass(frozen=True, slots=True)
class ArmedTimer:
    """One wait in progress."""

    due: ZonedDateTime
    """When the wait ends, worked out as it was armed. An estimate if the system clock steps meanwhile, since the
    wait itself follows elapsed time."""

    task: "asyncio.Task[None]"


@dataclass(frozen=True, slots=True)
class WaitingTimer:
    """A listener's debounce or hold that hasn't fired yet."""

    listener: "Listener"
    kind: BusTimerKind
    due: ZonedDateTime
    """See ``ArmedTimer.due``."""
    task: "asyncio.Task[None]"


class BusTimer:
    """Runs a callback after a delay, unless cancelled or re-armed first.

    A waiting timer is idle work and isn't counted anywhere. Once it fires, the run counts in ``tracker`` until it
    ends, and can no longer be cancelled through the timer: it belongs to the task bucket and the listener's
    execution mode from then on.
    """

    def __init__(self, task_bucket: "TaskBucket", clock: "Clock", kind: BusTimerKind) -> None:
        """Create an unarmed timer.

        Args:
            task_bucket: Bucket the timer's task runs in (the owning ``Bus``'s).
            clock: The instance clock the wait sleeps on.
            kind: Which listener option this timer implements.
        """
        self.task_bucket = task_bucket
        self.clock = clock
        self.kind: BusTimerKind = kind
        self.tracker: DispatchTracker | None = None
        """Counts fired runs. Set by ``BusService`` at registration, and kept when the listener is cancelled, so a
        run still in progress stays counted. ``None`` for a timer never registered there: its runs aren't counted."""
        self._armed: ArmedTimer | None = None

    @property
    def armed(self) -> ArmedTimer | None:
        """The wait in progress, or ``None`` when the timer isn't armed or has fired."""
        # The bucket can cancel the task without going through cancel().
        if self._armed is None or self._armed.task.done():
            return None
        return self._armed

    def arm(self, seconds: float, on_fire: "Callable[[], Awaitable[None]]") -> None:
        """Start waiting ``seconds`` from now, replacing any wait in progress; then await ``on_fire()``."""
        self.cancel()
        delay = TimeDelta(seconds=seconds)
        # Read here rather than in the task, which starts later: the clock can move in between.
        deadline = self.clock.monotonic() + delay
        due = self.clock.now().add(delay)
        self._armed = ArmedTimer(
            due, self.task_bucket.spawn(self.wait_and_fire(deadline, on_fire), name=f"bus:{self.kind}_timer")
        )

    def cancel(self) -> None:
        """Stop waiting. A run that already fired is left alone. Idempotent."""
        if self._armed is not None:
            self._armed.task.cancel()
            self._armed = None

    async def wait_and_fire(self, deadline: TimeDelta, on_fire: "Callable[[], Awaitable[None]]") -> None:
        """Body of the task ``arm()`` spawns; not for calling directly, since it forgets whatever wait is armed."""
        # cancel() needs no flag to check here: asyncio delivers a cancellation at the task's next step, even when
        # the sleep has already ended.
        await self.clock.sleep_until_monotonic(deadline)
        # Forgotten before the run starts, so a later arm() or cancel() can't cancel the handler midway.
        self._armed = None
        tracker = self.tracker
        if tracker is None:
            await on_fire()
            return
        tracker.task_started()
        try:
            await on_fire()
        finally:
            tracker.task_finished()
