"""A handler in ``wait_for`` must not hold up the events it is waiting for (#2304).

``test_config`` here allows only ``MAX_DISPATCHES`` handlers at once, so a few waiting ones would fill the bus.
"""

import asyncio
import typing

import pytest

from hassette.config import HassetteConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import create_state_change_event, wait_for
from hassette.types import Topic

from .helpers import ENTITY, fire, pump_event_loop

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus
    from hassette.testing import HassetteHarness

    BusHarness = tuple[HassetteHarness, Hassette, Bus]

MAX_DISPATCHES = 3
TARGET = "light.wait_target"
TARGET_TOPIC = f"{Topic.HASS_EVENT_STATE_CHANGED!s}.{TARGET}"
WAIT_TIMEOUT = 2
"""Real seconds: a wait that hits it means the target event was never dispatched."""


@pytest.fixture
def test_config(test_config: HassetteConfig) -> HassetteConfig:
    test_config.lifecycle.max_concurrent_dispatches = MAX_DISPATCHES
    return test_config


async def fire_target(harness: "HassetteHarness") -> None:
    """Send the event the handlers wait for, without waiting for dispatch to go idle."""
    await harness.send_event(create_state_change_event(entity_id=TARGET, old_value="off", new_value="on"))
    await pump_event_loop()


@pytest.mark.parametrize("shape", ["awaited", "task", "sync"])
async def test_waiting_handlers_do_not_block_the_event_they_wait_for(bus_harness: "BusHarness", shape: str) -> None:
    """As many handlers as the bus runs at once can all sit in wait_for, and the target event still arrives."""
    harness, _hassette, bus = bus_harness
    started: list[str] = []
    matched: list[str] = []

    async def awaited(event: RawStateChangeEvent) -> None:
        started.append(event.topic)
        await bus.wait_for(TARGET_TOPIC, timeout=WAIT_TIMEOUT)
        matched.append(event.topic)

    async def task(event: RawStateChangeEvent) -> None:
        # The documented arm-before-fire shape: the wait runs in a task the handler starts.
        waiting = asyncio.create_task(bus.wait_for(TARGET_TOPIC, timeout=WAIT_TIMEOUT))
        started.append(event.topic)
        await waiting
        matched.append(event.topic)

    def sync(event: RawStateChangeEvent) -> None:
        started.append(event.topic)
        bus.sync.wait_for(TARGET_TOPIC, timeout=WAIT_TIMEOUT)
        matched.append(event.topic)

    handler = {"awaited": awaited, "task": task, "sync": sync}[shape]
    for i in range(MAX_DISPATCHES):
        bus.on_state_change(ENTITY, handler=handler, name=f"waiter_{i}", mode="single")

    await fire(harness, "0", "1")
    await wait_for(
        lambda: harness.bus_service.pending_wait_for_count == MAX_DISPATCHES, desc="every handler is in wait_for"
    )
    await fire_target(harness)

    await harness.bus_service.await_dispatch_idle(timeout=WAIT_TIMEOUT * 2)
    assert len(matched) == MAX_DISPATCHES


async def test_queued_triggers_do_not_block_the_event_their_handler_waits_for(bus_harness: "BusHarness") -> None:
    """Triggers waiting in line behind a queued handler take no slot, and each queued run can wait in turn."""
    harness, _hassette, bus = bus_harness
    matched: list[str] = []

    async def handler(event: RawStateChangeEvent) -> None:
        await bus.wait_for(TARGET_TOPIC, timeout=WAIT_TIMEOUT)
        matched.append(event.topic)

    sub = bus.on_state_change(ENTITY, handler=handler, name="queued_waiter", mode="queued")
    runs = MAX_DISPATCHES * 2
    for i in range(runs):
        await fire(harness, str(i), str(i + 1))
    await wait_for(lambda: len(sub.listener.invoker.guard.pending) == runs - 1, desc="the other triggers are queued")

    for done in range(1, runs + 1):
        await wait_for(lambda: harness.bus_service.pending_wait_for_count == 1, desc="the current run is in wait_for")
        await fire_target(harness)
        await wait_for(lambda done=done: len(matched) == done, desc=f"run {done} got the target event")

    await harness.bus_service.await_dispatch_idle()
