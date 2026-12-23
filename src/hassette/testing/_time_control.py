"""Virtual time for test harnesses: ``ManualClock`` and ``AppTestHarness``'s ``TimeControlMixin``.

Harnesses run their ``Hassette`` instance on a ``ManualClock`` frozen at construction by default
(``HassetteHarness(clock=...)`` can pass a system ``Clock`` instead). Time moves only when a test calls
``advance_time`` or ``set_time``, which move the clock, let the jobs, debounces and holds that came due fire, and
wait until they have finished.
"""

import asyncio
import math
from logging import getLogger
from typing import TYPE_CHECKING

from whenever import Instant, TimeDelta, ZonedDateTime

from hassette.clock import Clock

if TYPE_CHECKING:
    from hassette.testing._harness import HassetteHarness

LOGGER = getLogger(__name__)


class ManualClock(Clock):
    """A clock whose time moves only when ``set()`` is called.

    Every move counts as elapsed time too, so ``monotonic()`` moves with ``now()``.
    Sleepers registered through ``sleep_until`` or ``sleep_until_monotonic`` wake when ``set()`` moves the time to
    or past their deadline.
    Time never moves backwards. Pass one to ``HassetteHarness(clock=...)`` to choose its start time.

    Args:
        start: The initial time. ``None`` uses the current wall time, truncated to the whole second: fire times
            are rounded to the second, so a fractional start would make ``run_in(job, 1)`` fire 1 or 2 seconds
            later depending on when the test ran. A ``ZonedDateTime`` is converted to the clock's timezone; it
            keeps naming the same instant.
        tz: IANA timezone name. ``None`` uses the system process timezone.
    """

    def __init__(self, start: Instant | ZonedDateTime | None = None, *, tz: str | None = None) -> None:
        super().__init__(tz)
        self._now = self.to_clock_tz(Instant.now().round("second", mode="floor") if start is None else start)
        self._start = self._now  # monotonic() reads elapsed time from here
        # A sleeper is live until its future is done. set() drops the sleepers it wakes; a cancelled sleeper's
        # task removes its own entry when it resumes, so until then next_deadline() skips done futures.
        self._sleepers: list[tuple[ZonedDateTime | None, asyncio.Future[None]]] = []

    def to_clock_tz(self, instant: Instant | ZonedDateTime) -> ZonedDateTime:
        """Return ``instant`` as a ``ZonedDateTime`` in the clock's timezone."""
        return instant.to_tz(self.tz)

    def now(self) -> ZonedDateTime:
        """Return the clock's current time."""
        return self._now

    def monotonic(self) -> TimeDelta:
        """Return how far the clock has moved since it was created."""
        return self._now - self._start

    def set(self, instant: Instant | ZonedDateTime) -> None:
        """Move the clock to ``instant`` and wake every sleeper whose deadline is at or before it.

        Raises:
            ValueError: If ``instant`` is before the clock's current time.
        """
        target = self.to_clock_tz(instant)
        if target < self._now:
            raise ValueError(
                f"ManualClock cannot move backwards: {target.format_iso()} is before {self._now.format_iso()}."
            )
        LOGGER.debug("ManualClock moving from %s to %s", self._now, target)
        self._now = target
        remaining: list[tuple[ZonedDateTime | None, asyncio.Future[None]]] = []
        for deadline, waiter in self._sleepers:
            if deadline is not None and deadline <= target:
                if not waiter.done():
                    waiter.set_result(None)
            else:
                remaining.append((deadline, waiter))
        self._sleepers = remaining

    def next_deadline(self) -> ZonedDateTime | None:
        """Return the earliest deadline among sleepers still waiting, or ``None`` when none has one."""
        deadlines = [deadline for deadline, waiter in self._sleepers if deadline is not None and not waiter.done()]
        return min(deadlines, default=None)

    async def sleep_until(self, deadline: ZonedDateTime | None) -> None:
        """Wait until ``set()`` moves the clock to or past ``deadline``, or until cancelled when it is ``None``.

        Returns at once when ``deadline`` is already due. A cancelled sleeper is dropped.
        """
        if deadline is not None and deadline <= self._now:
            return
        entry = (deadline, asyncio.get_running_loop().create_future())
        self._sleepers.append(entry)
        try:
            await entry[1]
        finally:
            if entry in self._sleepers:
                self._sleepers.remove(entry)

    async def sleep_until_monotonic(self, deadline: TimeDelta) -> None:
        """Wait until ``set()`` has moved the clock ``deadline`` past its start, as ``sleep_until`` does."""
        await self.sleep_until(self._start.add(deadline))


def advance_seconds(seconds: float, minutes: float, hours: float) -> float:
    """Return the total of an ``advance_time`` delta in seconds.

    Raises:
        ValueError: If any part or the total is non-finite, or the total is negative.
    """
    for field, value in (("seconds", seconds), ("minutes", minutes), ("hours", hours)):
        if not math.isfinite(value):
            raise ValueError(f"advance_time() {field} must be finite, got {value!r}.")
    total = seconds + minutes * 60 + hours * 3600
    if not math.isfinite(total):
        raise ValueError(f"advance_time() total duration must be finite, got {total!r} seconds.")
    if total < 0:
        raise ValueError(f"advance_time() total duration must be non-negative, got {total} seconds.")
    return total


class TimeControlMixin:
    """Mixin providing time control for ``AppTestHarness``; it forwards to the ``HassetteHarness``.

    Depends on the host providing ``require_harness`` (from ``SimulationMixin``).
    """

    if TYPE_CHECKING:

        def require_harness(self) -> "HassetteHarness": ...

    async def advance_time(self, *, seconds: float = 0, minutes: float = 0, hours: float = 0) -> int:
        """Advance the harness clock, firing each job, debounce and hold at its own due time on the way.

        Steps the clock to each due time in turn and waits for what fires there to finish before taking the
        next step, so a job every 60 s advanced one hour fires 60 times. ``throttle=`` windows reopen as the clock
        passes them. ``await harness.advance_time()`` with no arguments fires whatever is already due.

        Each step waits for scheduled jobs, for bus handlers (those of a debounce or hold that fired, and of events
        a job or handler sent), and for running error handlers. Tasks those leave running are not waited for; call
        ``drain_task_bucket`` before asserting on them; its Note says which it can't see.
        A job or handler that waits on real time (``asyncio.sleep``, ``bus.wait_for(timeout=...)``) holds the advance
        open that long. One that waits on something the test supplies after the advance, or that a later step of the
        same advance would produce, holds it open until its own ``timeout=`` cancels it (10 real minutes by default).

        Works before ``start_app()`` too, where the app has no jobs to fire: seed a state, then advance, and
        the state is already that old when the app starts.

        Args:
            seconds: Seconds to advance.
            minutes: Minutes to advance.
            hours: Hours to advance.

        Returns:
            The number of jobs fired.

        Raises:
            RuntimeError: Outside the ``async with`` block, or when ``start_app()`` failed or hasn't finished.
            ValueError: If any delta is non-finite or the combined delta is negative.
        """
        return await self.require_harness().advance_time(seconds=seconds, minutes=minutes, hours=hours)

    async def set_time(self, instant: Instant | ZonedDateTime) -> int:
        """Jump the harness clock to ``instant`` and fire each job, debounce and hold that is due there once.

        Waits for what fires as ``advance_time`` does. Unlike ``advance_time``, a repeating job fires once however
        many periods the jump crosses, as it would after a real stall or clock jump. For debounces, holds and
        throttle windows the jump counts as elapsed time. A ``ZonedDateTime`` is converted to the clock's timezone,
        which comes from the harness config's ``timezone``. To start the app at a chosen time, pass
        ``AppTestHarness(start_time=...)`` instead. Works before ``start_app()`` too, as ``advance_time`` does.

        Args:
            instant: The time to jump to.

        Returns:
            The number of jobs fired.

        Raises:
            RuntimeError: Outside the ``async with`` block, or when ``start_app()`` failed or hasn't finished.
            ValueError: If ``instant`` is before the current harness time.
        """
        return await self.require_harness().set_time(instant)
