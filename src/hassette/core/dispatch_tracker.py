"""DispatchTracker — counts the bus's outstanding work so callers can wait until it goes idle."""

import asyncio
import logging

DISPATCH_IDLE_DEFAULT_TIMEOUT = 2.0


class DispatchTracker:
    """Counts a bus's outstanding work: events in transit to its drain loop, and the handler tasks it spawned.

    The bus is idle when both counts are zero. Events count from ``Hassette.send_event`` because an event
    spends several loop turns in the channel before any handler task exists. Duration-timer callbacks are
    not counted.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.pending_tasks = 0
        self.inbound_events = 0
        # False once the drain loop has stopped: nothing would ever finish counting a later send.
        # Starts True so events sent before the loop starts are counted, since the loop drains them.
        self.counting_inbound = True
        self.idle_event = asyncio.Event()
        self.idle_event.set()

    @property
    def is_idle(self) -> bool:
        """Whether no event is in transit and no handler task is pending."""
        return self.idle_event.is_set()

    def task_started(self) -> None:
        """Count one spawned handler task (or immediate fire) until ``task_finished``."""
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

    def inbound_started(self) -> bool:
        """Count an event being sent into the channel, until the drain loop has dispatched it.

        Returns whether it counted: nothing counts once the drain loop has stopped, and the sender finishes
        the count only for a send this call counted.
        """
        if not self.counting_inbound:
            return False
        self.inbound_events += 1
        self.idle_event.clear()
        return True

    def inbound_finished(self) -> None:
        """Stop counting one inbound event: the drain loop dispatched it, or the send dropped it."""
        # Clamped: a send counted while the drain loop ran can fail after the loop stopped and zeroed the count.
        self.inbound_events = max(0, self.inbound_events - 1)
        self.set_idle_if_nothing_outstanding()

    def drain_started(self) -> None:
        """Count sends again: the drain loop will dispatch them."""
        self.counting_inbound = True

    def drain_stopped(self) -> None:
        """Forget events left in the channel and count no new sends: nothing will dispatch them."""
        self.counting_inbound = False
        self.inbound_events = 0
        self.set_idle_if_nothing_outstanding()

    def set_idle_if_nothing_outstanding(self) -> None:
        """Set the idle event once both counts are zero."""
        if self.inbound_events == 0 and self.pending_tasks == 0:
            self.idle_event.set()

    async def wait_idle(self, *, timeout: float = DISPATCH_IDLE_DEFAULT_TIMEOUT) -> None:
        """Wait until every counted event is dispatched and every counted handler task has finished.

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
