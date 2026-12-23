"""Rate limiting for event handler calls."""

import typing
from logging import getLogger

from whenever import TimeDelta

from hassette.bus.bus_timer import BusTimer

if typing.TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hassette import TaskBucket
    from hassette.bus.delivery import Delivery
    from hassette.clock import Clock

LOGGER = getLogger(__name__)


class RateLimiter:
    """Handles rate limiting for handler calls using debounce or throttle strategies.

    Debounce: Delays execution until after a period of inactivity. When a new call
    arrives during the debounce window, the previous timer is cancelled and restarted.

    Throttle: At most one execution per window. Calls arriving within the window are
    silently dropped (not queued). The handler executes outside any lock — no lock is
    needed because the check-and-set is atomic within asyncio's single-threaded event loop.

    Both measure elapsed time on the instance clock, so a system clock change doesn't affect them.

    Attributes:
        debounce: Debounce delay in seconds, or None.
        throttle: Throttle interval in seconds, or None.
        bus_timer: The debounce timer; never armed for a throttle.

    Example:
        ```python
        limiter = RateLimiter(task_bucket=bucket, clock=clock, debounce=1.0, handler_name="my_handler")
        await limiter.call(delivery, run)  # run(delivery) is awaited with the delivery that actually runs
        ```
    """

    def __init__(
        self,
        task_bucket: "TaskBucket",
        clock: "Clock",
        debounce: float | None = None,
        throttle: float | None = None,
        handler_name: str = "unknown",
    ) -> None:
        """Initialize the rate limiter.

        Args:
            task_bucket: TaskBucket for spawning background tasks.
            clock: The instance clock both strategies measure elapsed time on.
            debounce: Debounce delay in seconds.
            throttle: Throttle interval in seconds.
            handler_name: Name of the owning handler, used in log messages for diagnostics.
        """
        self.clock = clock
        self.debounce = debounce
        self.throttle = throttle
        self.handler_name = handler_name
        self.bus_timer = BusTimer(task_bucket, clock, "debounce")

        self._debounce_pending: Delivery | None = None
        """The delivery the waiting debounce would run, reported as superseded if a later one replaces it. None
        when nothing is pending."""
        self._throttle_last_time: TimeDelta | None = None
        self._cancelled = False

    def cancel(self) -> None:
        """Cancel any pending debounce.

        Called when a listener is removed to prevent dangling tasks from holding
        references to handler objects after the listener's lifecycle has ended.

        This is a terminal operation -- the RateLimiter should not be reused after cancel().
        """
        self._cancelled = True
        self.bus_timer.cancel()
        self._debounce_pending = None

    async def call(self, delivery: "Delivery", run: "Callable[[Delivery], Awaitable[None]]") -> None:
        """Run ``delivery`` through ``run`` with rate limiting applied.

        Args:
            delivery: The delivery to run. One this limiter drops is reported through it: ``throttled`` inside the
                throttle window, ``debounce_superseded`` when a later delivery replaces a pending one.
            run: Async callable the limiter awaits with the delivery that actually runs (the pending one, for a
                debounce), so the run and the drop report can't name different deliveries.
        """
        if self._cancelled:
            return
        if self.debounce is not None:
            self.debounced_call(delivery, run, self.debounce)
        elif self.throttle is not None:
            await self.throttled_call(delivery, run, self.throttle)
        else:
            await run(delivery)

    def debounced_call(
        self, delivery: "Delivery", run: "Callable[[Delivery], Awaitable[None]]", debounce: float
    ) -> None:
        """Debounced version of the handler call.

        Each call replaces the pending delivery, so the debounced run always fires with the latest event data.
        """
        if self.bus_timer.armed is not None and self._debounce_pending is not None:
            LOGGER.debug("Debounce reset for handler=%s (window=%.1fs)", self.handler_name, debounce)
            self._debounce_pending.drop("debounce_superseded")

        async def run_delivery() -> None:
            self._debounce_pending = None
            await run(delivery)

        self._debounce_pending = delivery
        self.bus_timer.arm(debounce, run_delivery)

    async def throttled_call(
        self, delivery: "Delivery", run: "Callable[[Delivery], Awaitable[None]]", throttle: float
    ) -> None:
        """Throttled version of the handler call.

        At most one attempt per window. No lock needed — the check-and-set between
        ``self.clock.monotonic()`` and ``self._throttle_last_time = now`` is atomic in asyncio's
        single-threaded event loop (no await point between them).
        """
        now = self.clock.monotonic()
        if self._throttle_last_time is not None and now - self._throttle_last_time < TimeDelta(seconds=throttle):
            LOGGER.debug("Throttle drop for handler=%s (window=%.1fs)", self.handler_name, throttle)
            delivery.drop("throttled")
            return
        self._throttle_last_time = now
        await run(delivery)
