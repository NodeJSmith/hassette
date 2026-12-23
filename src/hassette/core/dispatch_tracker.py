"""DispatchTracker — counts the bus's outstanding work so callers can wait until it goes idle."""

import asyncio
import logging
from collections import Counter

DISPATCH_IDLE_DEFAULT_TIMEOUT = 2.0


class DispatchTracker:
    """Counts a bus's outstanding work: events in transit to its drain loop, and the handler runs it started.

    The bus is idle when both counts are zero. Events count from ``Hassette.send_event`` because an event
    spends several loop turns in the channel before any handler task exists. Each counted send is finished
    by exactly one owner, whichever claims it first with ``claim_inbound``: the drain loop as it takes the
    event, or the sender when its send raised. When the drain loop stops, ``drain_stopped`` zeroes what is
    left instead. A debounce or hold isn't counted while it waits, only once it has fired and until its run ends.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.pending_tasks = 0
        self.inbound_events = 0
        # Counted sends nobody has claimed yet, by event identity. anyio can raise CancelledError in a sender
        # whose event it already queued, so the sender alone can't tell whether the loop will finish the count.
        self.inbound_unclaimed: Counter[int] = Counter()
        # False once the drain loop has stopped: nothing would ever finish counting a later send.
        # Starts True so events sent before the loop starts are counted, since the loop drains them.
        self.counting_inbound = True
        self.idle_event = asyncio.Event()
        self.idle_event.set()

    @property
    def is_idle(self) -> bool:
        """Whether no event is in transit and nothing counted by ``task_started`` is pending."""
        return self.idle_event.is_set()

    def task_started(self) -> None:
        """Count one spawned handler task, immediate fire, or fired debounce or hold until ``task_finished``."""
        self.pending_tasks += 1
        self.idle_event.clear()

    def task_finished(self) -> None:
        """Stop counting one handler task."""
        if self.pending_tasks <= 0:
            self.logger.warning("Dispatch pending-task count underflow (was %d); resetting to 0", self.pending_tasks)
            self.pending_tasks = 0
        else:
            self.pending_tasks -= 1
        self.set_idle_if_nothing_outstanding()

    def on_task_done(self, _task: asyncio.Task[object]) -> None:
        """Done-callback form of ``task_finished``."""
        self.task_finished()

    def inbound_started(self, event: object) -> bool:
        """Count ``event`` being sent into the channel, until the drain loop has dispatched it.

        Returns whether it counted: nothing counts once the drain loop has stopped.
        """
        if not self.counting_inbound:
            return False
        self.inbound_events += 1
        self.inbound_unclaimed[id(event)] += 1
        self.idle_event.clear()
        return True

    def claim_inbound(self, event: object) -> bool:
        """Claim one counted send of ``event``; the claimer finishes its count with ``inbound_finished``.

        Returns False when there's nothing to claim: the send wasn't counted, or the other owner claimed it.
        A sender that claims an event anyio had already queued leaves it uncounted until the loop takes it.
        """
        key = id(event)
        if key not in self.inbound_unclaimed:
            return False
        if self.inbound_unclaimed[key] == 1:
            del self.inbound_unclaimed[key]
        else:
            self.inbound_unclaimed[key] -= 1
        return True

    def inbound_finished(self) -> None:
        """Stop counting one inbound event whose send this caller claimed."""
        if self.inbound_events <= 0:
            self.logger.warning("Dispatch inbound-event count underflow (was %d); resetting to 0", self.inbound_events)
            self.inbound_events = 0
        else:
            self.inbound_events -= 1
        self.set_idle_if_nothing_outstanding()

    def drain_started(self) -> None:
        """Count sends again: the drain loop will dispatch them."""
        self.counting_inbound = True

    def drain_stopped(self) -> None:
        """Forget events left in the channel and count no new sends: nothing will dispatch them."""
        self.counting_inbound = False
        self.inbound_events = 0
        self.inbound_unclaimed.clear()
        self.set_idle_if_nothing_outstanding()

    def set_idle_if_nothing_outstanding(self) -> None:
        """Set the idle event once both counts are zero."""
        if self.inbound_events == 0 and self.pending_tasks == 0:
            self.idle_event.set()

    async def wait_idle(self, *, timeout: float | None = DISPATCH_IDLE_DEFAULT_TIMEOUT) -> None:
        """Wait until every counted event is dispatched and every counted handler task has finished.

        ``timeout=None`` waits without a limit.

        Raises:
            TimeoutError: If events or handler tasks are still outstanding after ``timeout``.
        """
        try:
            async with asyncio.timeout(timeout):
                # Rechecked after each wake: new work can clear the event again before this waiter resumes.
                while not self.is_idle:
                    await self.idle_event.wait()
        except TimeoutError:
            raise TimeoutError(
                f"Bus dispatch did not go idle within {timeout}s "
                f"({self.inbound_events} events in transit, {self.pending_tasks} dispatch tasks still pending)"
            ) from None
