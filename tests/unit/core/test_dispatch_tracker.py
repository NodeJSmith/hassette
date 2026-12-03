"""Unit tests for DispatchTracker: the bus is idle only when no event is in transit and no handler task is pending."""

import asyncio
from unittest.mock import MagicMock

import pytest

from hassette.core.dispatch_tracker import DispatchTracker


@pytest.fixture
def tracker() -> DispatchTracker:
    return DispatchTracker(MagicMock())


def test_fresh_tracker_is_idle(tracker: DispatchTracker) -> None:
    assert tracker.is_idle
    assert tracker.pending_tasks == 0
    assert tracker.inbound_events == 0


@pytest.mark.parametrize(
    ("started", "finished", "expected_pending", "expected_idle"),
    [
        pytest.param(3, 1, 2, False, id="still_pending"),
        pytest.param(1, 1, 0, True, id="idle_at_zero"),
        pytest.param(0, 1, 0, True, id="underflow_clamps_to_zero"),
    ],
)
def test_task_counting(
    tracker: DispatchTracker, started: int, finished: int, expected_pending: int, expected_idle: bool
) -> None:
    """Handler tasks count until finished; finishing more than started clamps at zero."""
    for _ in range(started):
        tracker.task_started()
    for _ in range(finished):
        tracker.task_finished()
    assert tracker.pending_tasks == expected_pending
    assert tracker.is_idle is expected_idle


def test_underflow_is_logged() -> None:
    logger = MagicMock()
    DispatchTracker(logger).task_finished()
    logger.warning.assert_called_once()


def test_idle_needs_both_counts_at_zero(tracker: DispatchTracker) -> None:
    """An event in transit keeps the tracker busy after every handler task has finished, and vice versa."""
    assert tracker.inbound_started()
    tracker.task_started()

    tracker.task_finished()
    assert not tracker.is_idle  # the event is still in transit

    tracker.task_started()
    tracker.inbound_finished()
    assert not tracker.is_idle  # a handler task is still pending

    tracker.task_finished()
    assert tracker.is_idle


def test_sends_before_the_drain_loop_starts_are_counted(tracker: DispatchTracker) -> None:
    """The loop drains events sent before it starts, so those count too."""
    assert tracker.inbound_started()
    assert not tracker.is_idle


def test_drain_stop_forgets_inbound_events_and_counts_no_new_ones(tracker: DispatchTracker) -> None:
    tracker.inbound_started()
    tracker.drain_stopped()
    assert tracker.is_idle
    assert tracker.inbound_events == 0

    assert tracker.inbound_started() is False
    assert tracker.is_idle

    tracker.drain_started()
    assert tracker.inbound_started() is True


def test_late_inbound_finish_after_drain_stop_clamps_at_zero(tracker: DispatchTracker) -> None:
    """A send counted before the loop stopped can still fail afterwards; the count stays at zero."""
    tracker.inbound_started()
    tracker.drain_stopped()
    tracker.inbound_finished()
    assert tracker.inbound_events == 0
    assert tracker.is_idle


async def test_wait_idle_timeout_names_what_is_outstanding(tracker: DispatchTracker) -> None:
    tracker.inbound_started()
    tracker.task_started()
    with pytest.raises(TimeoutError, match="1 events in transit, 1 dispatch tasks still pending"):
        await tracker.wait_idle(timeout=0.01)


async def test_wait_idle_keeps_waiting_when_new_work_arrives_before_it_resumes(
    tracker: DispatchTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send that lands between the counts reaching zero and the waiter resuming keeps the waiter waiting."""
    parked = [asyncio.Event(), asyncio.Event()]  # set as the waiter enters its first and second idle wait
    real_wait = tracker.idle_event.wait

    async def signalling_wait() -> bool:
        next(entry for entry in parked if not entry.is_set()).set()
        return await real_wait()

    monkeypatch.setattr(tracker.idle_event, "wait", signalling_wait)

    tracker.inbound_started()
    waiter = asyncio.create_task(tracker.wait_idle(timeout=1))
    await asyncio.wait_for(parked[0].wait(), timeout=1)

    tracker.inbound_finished()  # idle: wakes the waiter
    tracker.inbound_started()  # busy again before the waiter runs
    await asyncio.wait_for(parked[1].wait(), timeout=1)  # the waiter woke, saw the bus busy and waits again
    assert not waiter.done()

    tracker.inbound_finished()
    await asyncio.wait_for(waiter, timeout=1)
