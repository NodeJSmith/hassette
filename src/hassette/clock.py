"""The instance clock: what time it is, in which timezone, how much time has passed, and how to sleep on either.

Each ``Hassette`` owns one ``Clock`` (``Hassette.clock``). Code without a ``Hassette`` reference reaches it
through ``hassette.utils.date_utils``, which resolves the current root from ``hassette.context``.
Test harnesses pass a ``ManualClock`` (``hassette.testing``), whose time moves only when a test moves it.
"""

import asyncio
import time
from logging import getLogger

from whenever import SYSTEM_TZ, TimeDelta, ZonedDateTime

LOGGER = getLogger(__name__)

MAX_SLEEP_SECONDS = 30.0
"""Upper bound on one wall-clock sleep in ``Clock.sleep_until``.

Bounds how long a sleeper goes without re-reading the wall clock, so a system clock change or a suspend
delays a wake by at most this long."""

CLOCK_STEP_SECONDS = 1.0
"""How far the wall clock must move against elapsed time to count as a system clock change.

The scheduler works in whole seconds, and the two readings always differ slightly: they aren't taken at the same
instant, and NTP speeds the wall clock up or slows it down to correct small errors."""


class Clock:
    """Wall-clock time in a fixed timezone, and elapsed time.

    Times of day (``now``, ``sleep_until``) follow the wall clock. Durations (``monotonic``,
    ``sleep_until_monotonic``) follow elapsed time, which a system clock change doesn't affect.

    Args:
        tz: IANA timezone name. ``None`` uses the system process timezone.
    """

    def __init__(self, tz: str | None = None) -> None:
        self._tz = SYSTEM_TZ if tz is None else tz

    # whenever types its tz parameters as ``str | SYSTEM_TZ``; the sentinel is a value, so the annotation stays a
    # string and pyright, which doesn't model sentinel types yet, needs the ignore.
    @property
    def tz(self) -> "str | SYSTEM_TZ":  # pyright: ignore[reportInvalidTypeForm]
        """The clock's timezone: an IANA name, or ``SYSTEM_TZ`` for the system process timezone."""
        return self._tz

    def now(self) -> ZonedDateTime:
        """Return the current time in the clock's timezone."""
        return ZonedDateTime.now(self._tz)

    def monotonic(self) -> TimeDelta:
        """Return an elapsed-time reading. Only the difference between two readings means anything.

        Unaffected by system clock changes. Time the machine spends suspended may not count.
        """
        return TimeDelta(nanoseconds=time.monotonic_ns())

    async def sleep_until_monotonic(self, deadline: TimeDelta) -> None:
        """Sleep until ``monotonic()`` reaches ``deadline``. Returns at once when it already has."""
        # Re-read after each sleep: the loop can wake a sleeper a clock tick early.
        while (remaining := (deadline - self.monotonic()).total("seconds")) > 0:  # noqa: ASYNC110 — time, not an event
            await asyncio.sleep(remaining)

    async def sleep_until(self, deadline: ZonedDateTime | None) -> None:
        """Sleep until ``deadline`` has passed, the system clock changes, or, when it is ``None``, until cancelled.

        With a deadline, each loop sleep is capped at ``MAX_SLEEP_SECONDS`` and wall time is re-read after it, so a
        clock change or a suspend can't leave the sleeper waiting on a stale delay. Returns early when the wall clock
        has moved ``CLOCK_STEP_SECONDS`` or more against elapsed time, so the caller can work out its deadline again.
        Cancel the awaiting task to wake early.
        """
        if deadline is None:
            await asyncio.get_running_loop().create_future()
            return
        started_at, started_elapsed = self.now(), self.monotonic()
        while True:
            now = self.now()
            until_due = (deadline - now).total("seconds")
            step = (now - started_at) - (self.monotonic() - started_elapsed)
            if until_due <= 0 or abs(step.total("seconds")) >= CLOCK_STEP_SECONDS:
                return
            delay = min(until_due, MAX_SLEEP_SECONDS)
            LOGGER.debug("Clock sleeping for %s seconds", delay)
            await asyncio.sleep(delay)
