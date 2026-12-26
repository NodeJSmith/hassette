"""A manual clock whose wall time can be stepped, as NTP steps a system clock."""

from whenever import TimeDelta

from hassette.testing import ManualClock


class SteppingClock(ManualClock):
    """A ``ManualClock`` that can also change the time of day without any time passing.

    ``set()`` and the harness's ``advance_time`` move both readings, like ordinary time passing.
    """

    def step_wall(self, by: TimeDelta) -> None:
        """Move ``now()`` by ``by``, in either direction, and leave ``monotonic()`` where it is.

        Ends every ``sleep_until`` in progress, so the scheduler re-reads the clock now, not up to 30 s later.
        Not for use with a pending ``sleep_until_monotonic``, which shares the sleeper list and would end early too.
        """
        self._now = self._now.add(by)
        self._start = self._start.add(by)
        sleepers, self._sleepers = self._sleepers, []
        for _, waiter in sleepers:
            if not waiter.done():
                waiter.set_result(None)
