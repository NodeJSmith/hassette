"""Integration tests for ``BusService.await_dispatch_idle`` counting events from ``Hassette.send_event``.

An event spends several event-loop turns in transit (channel -> ``serve`` -> ``dispatch`` -> handler
spawn) before any handler task exists. These tests stall the loop inside that window, as a loaded
CI runner does, and check the bus still reports busy until the event's handlers have run.
"""

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from anyio import ClosedResourceError, create_memory_object_stream

from hassette.testing import HassetteHarness, create_state_change_event, wait_for

from .helpers import get_duration_timer, make_collector

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus

ENTITY_ID = "light.kitchen"
LONG_HOLD_SECONDS = 30  # any positive value: hold_clock never advances, so the hold never elapses
LOOP_STALL_SECONDS = 0.02  # well past the 5 ms the idle wait used to sleep to cover an event in transit
TRANSIT_HOPS = [0, 1, 2, 3, 4]
"""Loop turns after a send at which to stall. An event spawns its handler task about five turns after the send."""


def stall_loop_after(hops: int) -> None:
    """Block the event loop for ``LOOP_STALL_SECONDS`` after ``hops`` more loop turns, like a descheduled process."""
    loop = asyncio.get_running_loop()

    def step(remaining: int) -> None:
        if remaining == 0:
            time.sleep(LOOP_STALL_SECONDS)
            return
        loop.call_soon(step, remaining - 1)

    loop.call_soon(step, hops)


@pytest.mark.parametrize("hops", TRANSIT_HOPS)
async def test_idle_waits_for_event_in_transit_through_a_loop_stall(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"], hops: int
) -> None:
    """A loop stall while the event is in transit doesn't let await_dispatch_idle return before the handler runs."""
    harness, hassette, bus = bus_harness
    handler, received, _fired = make_collector(hassette)
    await bus.on_state_change(ENTITY_ID, handler=handler, name="idle_transit_handler")

    await hassette.send_event(create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on"))
    stall_loop_after(hops)
    await harness.bus_service.await_dispatch_idle()

    assert len(received) == 1


@pytest.mark.usefixtures("hold_clock")  # never advanced, so the hold stays armed through any stall
@pytest.mark.parametrize("hops", TRANSIT_HOPS)
async def test_idle_waits_for_duration_timer_to_arm_through_a_loop_stall(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"], hops: int
) -> None:
    """A duration listener's timer is armed, with a fresh ``completed`` event, once await_dispatch_idle returns."""
    harness, hassette, bus = bus_harness
    handler, _received, _fired = make_collector(hassette)
    await bus.on_state_change(
        ENTITY_ID, changed_to="on", handler=handler, duration=LONG_HOLD_SECONDS, name="idle_transit_hold"
    )
    timer = get_duration_timer(harness, ENTITY_ID)
    assert timer is not None
    completed_before_send = timer.completed

    await hassette.send_event(create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on"))
    stall_loop_after(hops)
    await harness.bus_service.await_dispatch_idle()

    assert timer.is_active
    assert timer.completed is not completed_before_send


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (ClosedResourceError(), contextlib.nullcontext()),  # Hassette.send_event drops it and returns
        (asyncio.CancelledError(), pytest.raises(asyncio.CancelledError)),  # propagates to the sender
    ],
    ids=["closed", "cancelled"],
)
async def test_failed_send_does_not_leave_the_bus_busy(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    outcome: contextlib.AbstractContextManager[object],
) -> None:
    """A send that never reaches the channel stops counting, so the bus goes idle again."""
    harness, hassette, _bus = bus_harness

    async def failing_send(_event: object) -> None:
        raise error

    await harness.bus_service.await_dispatch_idle()  # startup's own events settle first
    monkeypatch.setattr(hassette.event_stream_service, "send_event", failing_send)

    event = create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on")
    with outcome:
        await hassette.send_event(event)

    assert harness.bus_service.is_dispatch_idle


async def test_stopped_drain_loop_leaves_nothing_counted(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Once the drain loop stops, nothing will dispatch: events it left behind and later sends don't keep the bus busy.

    The harness keeps its channel open after the loop stops, so a later send still succeeds without being drained.
    """
    harness, hassette, _bus = bus_harness
    bus_service = harness.bus_service
    await bus_service.await_dispatch_idle()  # startup's own events settle first

    bus_service.shutdown_event.set()
    # The loop takes this event, sees the shutdown and exits without dispatching it.
    await hassette.send_event(create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on"))
    await wait_for(lambda: not bus_service._draining, desc="bus drain loop stopped")  # coordinator-internal
    assert bus_service.is_dispatch_idle

    await hassette.send_event(create_state_change_event(entity_id=ENTITY_ID, old_value="on", new_value="off"))
    assert bus_service.is_dispatch_idle


@pytest.mark.parametrize("buffer_size", [0, 1], ids=["unbuffered", "buffered"])
async def test_send_cancelled_after_anyio_queued_its_event_is_finished_once(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    monkeypatch: pytest.MonkeyPatch,
    buffer_size: int,
) -> None:
    """A sender cancelled after anyio took its event off a full channel doesn't finish the count a second time.

    anyio raises ``CancelledError`` in that sender although its event was delivered: handed straight to the
    receiver when unbuffered, or moved into the buffer behind older events when buffered. The test plays the
    drain loop on its own channel, so the hand-off happens while the sender is blocked.
    """
    harness, hassette, _bus = bus_harness
    tracker = harness.bus_service.dispatch_tracker
    await harness.bus_service.await_dispatch_idle()  # startup's own events settle first
    tracker.logger = MagicMock()  # to see an underflow warning

    send_stream, receive_stream = create_memory_object_stream[object](buffer_size)
    monkeypatch.setattr(hassette.event_stream_service, "send_event", send_stream.send)
    sent = [
        create_state_change_event(entity_id=ENTITY_ID, old_value=str(i), new_value="on") for i in range(buffer_size)
    ]
    for event in sent:  # fill the channel
        await hassette.send_event(event)

    sent.append(create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on"))
    blocked = asyncio.create_task(hassette.send_event(sent[-1]))
    await wait_for(lambda: send_stream.statistics().tasks_waiting_send == 1, desc="sender blocked on a full channel")
    taken = [receive_stream.receive_nowait()]  # anyio delivers the blocked sender's event here
    blocked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await blocked
    while receive_stream.statistics().current_buffer_used:
        taken.append(receive_stream.receive_nowait())
    assert taken == sent  # only this test's events, oldest first

    for event in taken:  # what serve() does with each event it takes
        if tracker.claim_inbound(event):
            tracker.inbound_finished()

    assert tracker.inbound_events == 0
    assert tracker.is_idle
    tracker.logger.warning.assert_not_called()
    send_stream.close()
    receive_stream.close()


async def test_drain_loop_claims_every_event_it_takes(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """``serve()`` claims each counted event it takes, so no send is left for its sender to finish."""
    harness, hassette, _bus = bus_harness
    tracker = harness.bus_service.dispatch_tracker
    event = create_state_change_event(entity_id=ENTITY_ID, old_value="off", new_value="on")

    await hassette.send_event(event)
    await harness.bus_service.await_dispatch_idle()

    assert tracker.claim_inbound(event) is False
    assert not tracker.inbound_unclaimed
