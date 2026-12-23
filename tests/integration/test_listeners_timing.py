"""Debounce, throttle, and rate-limiter cancellation behavior."""

import asyncio
from collections.abc import Awaitable, Callable

from hassette.bus.delivery import Delivery
from hassette.bus.rate_limiter import RateLimiter
from hassette.task_bucket import TaskBucket
from hassette.testing import ManualClock, wait_for
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, advance_clock, settle

from .listener_helpers import TEST_DELIVERY


def make_recording_handler_factory() -> tuple[list[str], Callable[[str], Callable[[Delivery], Awaitable[None]]]]:
    """Build a call recorder and a factory for labeled async run callables taking the delivery.

    Returns the shared ``calls`` accumulator plus a factory that builds an async
    run callable appending its own label to that list, so a test can assert on execution order.
    """
    calls: list[str] = []

    def make_handler(label: str) -> Callable[[Delivery], Awaitable[None]]:
        async def handler(_delivery: Delivery) -> None:
            calls.append(label)

        return handler

    return calls, make_handler


class TestDebounceLogic:
    """Test debounce functionality via RateLimiter directly."""

    async def test_debounce_delays_execution(self, bucket: TaskBucket):
        """Test that debounce delays execution until quiet period."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.1)

        await limiter.call(TEST_DELIVERY, make_handler("first"))
        await limiter.call(TEST_DELIVERY, make_handler("second"))
        await limiter.call(TEST_DELIVERY, make_handler("third"))

        await asyncio.sleep(0)
        assert calls == [], "No calls should be made immediately due to debounce"
        advance_clock(clock, 0.1)

        await wait_for(lambda: calls == ["third"], desc="debounce fired")

    async def test_debounce_with_no_args(self, bucket: TaskBucket):
        """Test debounce with a no-arg handler."""
        calls: list[str] = []

        async def handler(_delivery: Delivery) -> None:
            calls.append("called")

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.1)

        await limiter.call(TEST_DELIVERY, handler)
        await limiter.call(TEST_DELIVERY, handler)
        await limiter.call(TEST_DELIVERY, handler)

        advance_clock(clock, 0.1)
        await wait_for(lambda: calls == ["called"], desc="debounce fired")

    async def test_debounce_cancels_previous_calls(self, bucket: TaskBucket):
        """Test that new debounce calls cancel previous pending calls."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.2)

        await limiter.call(TEST_DELIVERY, make_handler("first"))
        advance_clock(clock, 0.1)
        assert limiter.bus_timer.armed is not None, "Debounce should still be pending"

        await limiter.call(TEST_DELIVERY, make_handler("second"))
        advance_clock(clock, 0.1)
        await settle()
        assert calls == [], "The second call should have restarted the window"

        await limiter.call(TEST_DELIVERY, make_handler("third"))

        advance_clock(clock, 0.2)
        await wait_for(lambda: calls == ["third"], desc="debounce fired")
        assert limiter.bus_timer.armed is None

    async def test_debounce_handler_cancelled_error_propagates(self, bucket: TaskBucket):
        """CancelledError during handler execution must propagate (not be suppressed).

        Debounce reset (cancel during sleep) should be silent, but handler cancellation
        (e.g., shutdown) should propagate so telemetry can record it as 'cancelled'.
        """

        async def handler_that_gets_cancelled(_delivery: Delivery) -> None:
            raise asyncio.CancelledError()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.01)
        await limiter.call(TEST_DELIVERY, handler_that_gets_cancelled)

        assert limiter.bus_timer.armed is not None
        task = limiter.bus_timer.armed.task
        advance_clock(clock, 0.01)

        await wait_for(lambda: task.done(), desc="debounce task completed")

        # The task should show as cancelled (CancelledError propagated out of the timer task)
        assert task.done()
        assert task.cancelled(), "Handler CancelledError should propagate, not be suppressed"

    async def test_debounce_reset_cancellation_is_silent(self, bucket: TaskBucket):
        """CancelledError from debounce reset (new event superseding old) should be silent."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.1)

        # First call starts debounce
        await limiter.call(TEST_DELIVERY, make_handler("first"))
        assert limiter.bus_timer.armed is not None
        first_task = limiter.bus_timer.armed.task

        # Second call cancels first (debounce reset)
        await limiter.call(TEST_DELIVERY, make_handler("second"))
        await asyncio.sleep(0)  # Let cancellation propagate

        # First task should be cancelled silently (no crash)
        assert first_task.cancelled() or first_task.done()

        advance_clock(clock, 0.1)
        await wait_for(lambda: calls == ["second"], desc="debounce fired")

    async def test_debounce_does_not_cancel_running_handler(self, bucket: TaskBucket):
        """A new event after the quiet period must not cancel the handler already running.

        Debounce only resets a pending timer; once the handler has started, the next call
        schedules a fresh debounce instead of cancelling the in-flight invocation.
        """
        events: list[str] = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        def make_handler(label: str, hold: asyncio.Event | None = None) -> Callable[[Delivery], Awaitable[None]]:
            async def handler(_delivery: Delivery) -> None:
                events.append(f"start-{label}")
                first_started.set()
                try:
                    if hold is not None:
                        await hold.wait()
                except asyncio.CancelledError:
                    events.append(f"cancelled-{label}")
                    raise
                events.append(f"end-{label}")

            return handler

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.05)

        # Hold "a" mid-run until "b" has been submitted and has started, so "b"'s debounce
        # reset is guaranteed to happen while "a" is still in flight.
        await limiter.call(TEST_DELIVERY, make_handler("a", hold=release_first))
        advance_clock(clock, 0.05)
        await asyncio.wait_for(first_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await limiter.call(TEST_DELIVERY, make_handler("b"))
        advance_clock(clock, 0.05)
        await wait_for(lambda: "end-b" in events, desc="second handler finished")
        release_first.set()

        await wait_for(lambda: "end-a" in events or "cancelled-a" in events, desc="first handler settled")
        assert "cancelled-a" not in events, f"running handler was cancelled: {events}"
        assert sorted(events) == ["end-a", "end-b", "start-a", "start-b"]


class TestRateLimiterCancel:
    """Test RateLimiter.cancel() for cleanup on listener removal."""

    async def test_cancel_pending_debounce(self, bucket: TaskBucket):
        """Cancelling a pending debounce prevents the handler from firing."""
        calls: list[str] = []

        async def handler(_delivery: Delivery) -> None:
            calls.append("fired")

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.5)
        await limiter.call(TEST_DELIVERY, handler)
        assert limiter.bus_timer.armed is not None

        limiter.cancel()
        assert limiter.bus_timer.armed is None

        advance_clock(clock, 0.5)
        await settle()
        assert calls == [], "Handler should not fire after cancel"

    async def test_cancel_when_no_task(self, bucket: TaskBucket):
        """Cancelling with no pending task should not raise."""
        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.1)
        limiter.cancel()  # Should not raise

    async def test_cancel_after_task_completed(self, bucket: TaskBucket):
        """Cancelling after the task has already completed should not raise."""
        calls: list[str] = []

        async def handler(_delivery: Delivery) -> None:
            calls.append("fired")

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, debounce=0.01)
        await limiter.call(TEST_DELIVERY, handler)
        advance_clock(clock, 0.01)
        await wait_for(lambda: calls == ["fired"], desc="debounce fired")

        limiter.cancel()  # Should not raise; task already done


class TestThrottleLogic:
    """Test throttle functionality via RateLimiter directly."""

    async def test_throttle_limits_execution_frequency(self, bucket: TaskBucket):
        """Test that throttle limits how often handler is called."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, throttle=0.1)

        await limiter.call(TEST_DELIVERY, make_handler("first"))
        assert calls == ["first"], "First call should be executed immediately"

        await limiter.call(TEST_DELIVERY, make_handler("second"))
        await limiter.call(TEST_DELIVERY, make_handler("third"))
        assert calls == ["first"], "Subsequent calls should be ignored"

        advance_clock(clock, 0.1)

        await limiter.call(TEST_DELIVERY, make_handler("fourth"))
        assert calls == ["first", "fourth"], "Fourth call should execute after throttle period"

    async def test_throttle_allows_first_call_when_the_clock_reads_zero(self, bucket: TaskBucket):
        """The first call runs on a clock whose elapsed time is still zero, as a new ``ManualClock``'s is."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, throttle=0.1)

        await limiter.call(TEST_DELIVERY, make_handler("first"))
        assert calls == ["first"], "First call must execute even when the clock reads zero"

    async def test_throttle_with_no_args(self, bucket: TaskBucket):
        """Test throttle with a no-arg handler."""
        calls: list[str] = []
        label = "called"

        async def handler(_delivery: Delivery) -> None:
            calls.append(label)

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, throttle=0.1)

        await limiter.call(TEST_DELIVERY, handler)
        assert calls == ["called"]

        label = "called while throttled"
        await limiter.call(TEST_DELIVERY, handler)
        await limiter.call(TEST_DELIVERY, handler)
        assert calls == ["called"]

        label = "called after throttle"
        advance_clock(clock, 0.1)
        await limiter.call(TEST_DELIVERY, handler)
        assert calls == ["called", "called after throttle"]

    async def test_throttle_tracks_time_correctly(self, bucket: TaskBucket):
        """Test that throttle timing works correctly using an injected clock."""
        calls, make_handler = make_recording_handler_factory()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, throttle=0.05)

        await limiter.call(TEST_DELIVERY, make_handler("1"))
        assert calls == ["1"]

        advance_clock(clock, 0.03)
        await limiter.call(TEST_DELIVERY, make_handler("2"))
        assert calls == ["1"]

        advance_clock(clock, 0.03)
        await limiter.call(TEST_DELIVERY, make_handler("3"))
        assert calls == ["1", "3"]

    async def test_throttle_does_not_block_during_handler(self, bucket: TaskBucket):
        """A second throttled call within the window must not block on the first handler."""
        handler_started = asyncio.Event()
        handler_release = asyncio.Event()

        async def slow_handler(_delivery: Delivery) -> None:
            handler_started.set()
            await handler_release.wait()

        clock = ManualClock()
        limiter = RateLimiter(bucket, clock, throttle=5.0)

        task1 = asyncio.create_task(limiter.call(TEST_DELIVERY, slow_handler))
        await handler_started.wait()

        task2 = asyncio.create_task(limiter.call(TEST_DELIVERY, slow_handler))
        done, _ = await asyncio.wait({task2}, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert task2 in done, "Throttled call within window must return immediately, not block"

        handler_release.set()
        await task1
