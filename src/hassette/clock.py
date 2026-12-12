"""The instance clock: what time it is, in which timezone, and how to sleep until a given time.

Each ``Hassette`` owns one ``Clock`` (``Hassette.clock``). Code without a ``Hassette`` reference reaches it
through ``hassette.utils.date_utils``, which resolves the instance from the ``HASSETTE_INSTANCE`` ContextVar.
Test harnesses pass a ``ManualClock`` (``hassette.testing``), whose time moves only when a test moves it.
"""

import asyncio
from logging import getLogger

from whenever import SYSTEM_TZ, ZonedDateTime

LOGGER = getLogger(__name__)

MAX_SLEEP_SECONDS = 30.0
"""Upper bound on one wall-clock sleep in ``Clock.sleep_until``.

Bounds how long a sleeper goes without re-reading the wall clock, so a system clock change or a suspend
delays a wake by at most this long."""


class Clock:
    """Wall-clock time in a fixed timezone.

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

    async def sleep_until(self, deadline: ZonedDateTime | None) -> None:
        """Sleep until ``deadline`` has passed, or until cancelled when it is ``None``.

        With a deadline, each loop sleep is capped at ``MAX_SLEEP_SECONDS`` and wall time is re-read after it, so a
        clock change or a suspend can't leave the sleeper waiting on a stale delay. Cancel the awaiting task to wake
        early.
        """
        if deadline is None:
            await asyncio.get_running_loop().create_future()
            return
        while True:
            until_due = (deadline - self.now()).total("seconds")
            if until_due <= 0:
                return
            delay = min(until_due, MAX_SLEEP_SECONDS)
            LOGGER.debug("Clock sleeping for %s seconds", delay)
            await asyncio.sleep(delay)
