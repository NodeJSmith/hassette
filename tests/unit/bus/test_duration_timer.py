"""Unit tests for DurationTimer lifecycle and cancellation.

Tests cover:
- Timer fires after delay via start()
- cancel() prevents on_fire from running
- cancel() is idempotent (safe to call multiple times)
- start() cancels any previous pending task
- start() creates a fresh cancellation subscription for each hold
- is_active reflects pending state correctly
- cancel_if_left_state with matching predicates does NOT cancel the timer
- cancel_if_left_state with non-matching predicates cancels the timer
- cancel() removes the cancellation subscription synchronously (no task_bucket.spawn)

The waiting itself (delay, re-arming, counting a fired run) is ``BusTimer``'s: see ``test_bus_timer.py``.
"""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from hassette.bus.duration_timer import DurationTimer
from hassette.testing import ManualClock, wait_for
from tests.support.helpers import (
    HANG_GUARD_TIMEOUT_SECONDS,
    advance_clock,
    async_noop,
    create_listener,
    make_task_bucket,
    settle,
)

if TYPE_CHECKING:
    from hassette.events.base import AnyEvent
    from hassette.types import Predicate


def make_timer(
    duration: float = 0.05,
    predicates: "Predicate | None" = None,
    entity_id: str = "light.kitchen",
    normalize_cancel_event: "Callable[[AnyEvent], AnyEvent] | None" = None,
    create_cancel_sub: MagicMock | None = None,
) -> tuple[DurationTimer, MagicMock, MagicMock]:
    """Create a DurationTimer with a real task_bucket (using asyncio directly for spawning)
    and mock cancellation subscription.

    Pass `create_cancel_sub` to override the default single-value factory — e.g. a
    `side_effect` list, for tests that need a fresh cancel_sub on each `start()`.

    Returns:
        (timer, task_bucket_mock, cancel_sub_mock)
    """
    cancel_sub_mock = MagicMock(name="cancel_sub")

    # task_bucket.spawn: use asyncio.create_task so tasks actually run
    task_bucket_mock = MagicMock(name="task_bucket")

    def spawn_side_effect(coro: "Coroutine[Any, Any, Any]", *, name: str = "") -> asyncio.Task:  # noqa: ARG001
        return asyncio.create_task(coro)

    task_bucket_mock.spawn = MagicMock(side_effect=spawn_side_effect)

    if create_cancel_sub is None:
        create_cancel_sub = MagicMock(return_value=cancel_sub_mock)

    timer = DurationTimer(
        task_bucket=task_bucket_mock,
        clock=ManualClock(),
        duration=duration,
        predicates=predicates,
        entity_id=entity_id,
        create_cancel_sub=create_cancel_sub,
        normalize_cancel_event=normalize_cancel_event,
    )
    return timer, task_bucket_mock, cancel_sub_mock


def start_timer(
    duration: float = 0.5,
    predicates: "Predicate | None" = None,
    create_cancel_sub: MagicMock | None = None,
) -> tuple[DurationTimer, MagicMock, MagicMock]:
    """Create a DurationTimer via make_timer() and start it with a no-op on_fire callback.

    For tests that only care about lifecycle state (is_active, cancel, cancellation
    subscriptions) and don't need to observe on_fire actually running.

    Returns (timer, task_bucket_mock, cancel_sub_mock) — same shape as make_timer().
    """
    timer, task_bucket_mock, cancel_sub_mock = make_timer(
        duration=duration, predicates=predicates, create_cancel_sub=create_cancel_sub
    )
    timer.start(on_fire=async_noop)
    return timer, task_bucket_mock, cancel_sub_mock


def make_timer_with_fired_event(
    duration: float = 0.05,
) -> tuple[DurationTimer, asyncio.Event, Callable[[], Awaitable[None]]]:
    """Create a DurationTimer plus an unset `fired` Event and its on_fire callback.

    The timer is NOT started — some callers need to assert `is_active` state before
    calling `timer.start(on_fire=on_fire)` themselves.

    Returns (timer, fired, on_fire).
    """
    timer, _, _ = make_timer(duration=duration)
    fired = asyncio.Event()

    async def on_fire() -> None:
        fired.set()

    return timer, fired, on_fire


def clock_of(timer: DurationTimer) -> ManualClock:
    """The ``ManualClock`` that ``make_timer()`` gave ``timer``."""
    assert isinstance(timer.bus_timer.clock, ManualClock)
    return timer.bus_timer.clock


def make_event() -> MagicMock:  # factory-local: plain MagicMock, no spec=Event
    """Make a mock event."""
    return MagicMock(name="event")


async def test_start_spawns_task_and_fires_after_delay() -> None:
    """start() with a short delay fires the on_fire callback after the delay elapses."""
    timer, fired, on_fire = make_timer_with_fired_event(duration=0.05)

    timer.start(on_fire=on_fire)

    # Timer should be active immediately after start
    assert timer.is_active

    advance_clock(clock_of(timer), 0.05)
    await asyncio.wait_for(fired.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert fired.is_set()


async def test_cancel_prevents_fire() -> None:
    """cancel() called before the delay elapses prevents on_fire from running."""
    timer, fired, on_fire = make_timer_with_fired_event(duration=0.5)

    timer.start(on_fire=on_fire)
    assert timer.is_active

    timer.cancel()

    advance_clock(clock_of(timer), 0.5)
    await settle()
    assert not fired.is_set()


async def test_cancel_is_idempotent() -> None:
    """Calling cancel() twice does not raise an exception."""
    timer, _, _ = start_timer(duration=0.5)

    # Should not raise
    timer.cancel()
    timer.cancel()


async def test_start_cancels_previous_task() -> None:
    """Calling start() a second time cancels the first pending task."""
    timer, _, _ = make_timer(duration=0.5)
    fire_count = 0

    async def on_fire() -> None:
        nonlocal fire_count
        fire_count += 1

    timer.start(on_fire=on_fire)
    assert timer.bus_timer.armed is not None
    first_task = timer.bus_timer.armed.task

    # Start again — should cancel the first task
    timer.start(on_fire=on_fire)
    assert timer.bus_timer.armed is not None
    assert timer.bus_timer.armed.task is not first_task

    await wait_for(lambda: first_task.cancelled(), desc="first timer task cancelled")
    assert first_task.cancelled()

    # Cleanup: an armed timer would stay on the session loop
    timer.cancel()


async def test_start_recreates_cancel_subscription() -> None:
    """After cancel() clears the sub, start() creates a fresh cancellation subscription."""
    cancel_sub_1 = MagicMock(name="cancel_sub_1")
    cancel_sub_2 = MagicMock(name="cancel_sub_2")
    create_cancel_sub = MagicMock(side_effect=[cancel_sub_1, cancel_sub_2])

    # First start — should create cancel_sub_1
    timer, _, _ = start_timer(duration=0.5, create_cancel_sub=create_cancel_sub)
    assert timer._cancel_sub is cancel_sub_1

    # Cancel the timer — clears _cancel_sub
    timer.cancel()
    assert timer._cancel_sub is None

    # Second start — _cancel_sub is None so should create cancel_sub_2
    timer.start(on_fire=async_noop)
    assert timer._cancel_sub is cancel_sub_2

    assert create_cancel_sub.call_count == 2

    # Cleanup: an armed timer would stay on the session loop
    timer.cancel()


async def test_is_active_reflects_pending_task() -> None:
    """is_active returns True after start(), False after cancel() or after firing."""
    timer, fired, on_fire = make_timer_with_fired_event(duration=0.05)

    # Before start: not active
    assert not timer.is_active

    timer.start(on_fire=on_fire)
    # After start: active
    assert timer.is_active

    advance_clock(clock_of(timer), 0.05)
    await asyncio.wait_for(fired.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    # After fire: task is done, no longer active
    assert not timer.is_active


async def test_is_active_false_after_cancel() -> None:
    """is_active returns False after cancel()."""
    timer, _, _ = start_timer(duration=0.5)
    assert timer.is_active

    timer.cancel()
    assert not timer.is_active


async def test_cancel_if_left_state_matching_does_not_cancel() -> None:
    """Event that still matches predicates does not cancel the timer."""
    predicate = MagicMock(return_value=True)  # always matches
    timer, _, _ = start_timer(duration=0.5, predicates=predicate)
    assert timer.is_active

    # Trigger the cancellation handler with a matching event
    timer.cancel_if_left_state(make_event(), predicate)

    # Timer should still be active — predicate matched, no cancel
    assert timer.is_active

    # Cleanup
    timer.cancel()


async def test_cancel_if_left_state_non_matching_cancels() -> None:
    """Event that fails predicates cancels the timer."""
    predicate = MagicMock(return_value=False)  # never matches
    timer, _, _cancel_sub = start_timer(duration=0.5, predicates=predicate)
    assert timer.is_active

    # Trigger the cancellation handler with a non-matching event
    timer.cancel_if_left_state(make_event(), predicate)

    # Timer should be cancelled
    assert not timer.is_active


async def test_cancel_if_left_state_raising_predicate_cancels_without_near_miss() -> None:
    """``matches`` returning None (predicate raised, already recorded) cancels the timer but reports no near-miss."""
    timer, _, _ = start_timer(duration=0.5, predicates=MagicMock())

    assert timer.cancel_if_left_state(make_event(), MagicMock(return_value=None)) is False

    assert not timer.is_active


async def test_cancel_if_left_state_none_predicate_does_not_cancel() -> None:
    """When predicates is None, cancellation events are ignored (no predicate = always match)."""
    timer, _, _ = start_timer(duration=0.5, predicates=None)
    assert timer.is_active

    # cancel_if_left_state with None predicates should not cancel, nor evaluate anything
    matches = MagicMock(return_value=False)
    timer.cancel_if_left_state(make_event(), matches)

    matches.assert_not_called()
    assert timer.is_active

    # Cleanup
    timer.cancel()


async def test_cancel_removes_cancellation_listener_synchronously() -> None:
    """cancel() calls cancel_sub.cancel() directly, not via task_bucket.spawn()."""
    timer, task_bucket_mock, cancel_sub = start_timer(duration=0.5)

    # Reset spawn call count after start()
    task_bucket_mock.spawn.reset_mock()

    timer.cancel()

    # cancel_sub.cancel() should have been called directly
    cancel_sub.cancel.assert_called_once()

    # task_bucket.spawn should NOT have been called for sub removal
    task_bucket_mock.spawn.assert_not_called()


def test_listener_create_does_not_build_duration_timer() -> None:
    """Listener.create() does not construct DurationTimer — BusService.add_listener() does."""
    listener = create_listener(topic="test.topic", duration=5.0, entity_id="light.kitchen")

    assert listener.entity_watch is not None
    assert listener.entity_watch._timer is None
    assert listener.entity_watch.duration == 5.0
    assert listener.entity_watch.entity_id == "light.kitchen"


def test_listener_create_no_duration_timer_when_no_duration() -> None:
    """Listener.create(duration=None) leaves _duration_timer as None."""
    listener = create_listener(topic="test.topic")

    assert listener.entity_watch is None


def test_listener_cancel_cancels_duration_timer() -> None:
    """Listener.cancel() calls DurationTimer.cancel() when _duration_timer is set."""
    task_bucket = make_task_bucket()

    listener = create_listener(topic="test.topic", duration=5.0, entity_id="light.kitchen", task_bucket=task_bucket)

    # Simulate what BusService.add_listener() does
    assert listener.entity_watch is not None
    object.__setattr__(
        listener.entity_watch,
        "_timer",
        DurationTimer(
            task_bucket=task_bucket,
            clock=ManualClock(),
            duration=5.0,
            predicates=None,
            entity_id="light.kitchen",
            create_cancel_sub=MagicMock(return_value=MagicMock()),
        ),
    )

    duration_timer = listener.entity_watch._timer
    assert duration_timer is not None
    cancel_calls = []
    original_cancel = duration_timer.cancel

    def spy_cancel():
        cancel_calls.append(True)
        original_cancel()

    duration_timer.cancel = spy_cancel

    listener.cancel()

    assert len(cancel_calls) == 1
