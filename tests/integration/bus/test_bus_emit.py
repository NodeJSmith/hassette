"""Integration tests for Bus.emit and D.EventData[T]."""

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hassette import D
from hassette.app.app import App, AppSync
from hassette.events.base import AnyEvent, HassettePayload
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from hassette.testing import HassetteHarness

HANDLER_TIMEOUT = HANG_GUARD_TIMEOUT_SECONDS


@dataclass(frozen=True)
class BroadcastPayload:
    value: str
    count: int = 0


async def test_bus_emit_delivers_to_subscriber(running_harness: "HassetteHarness") -> None:
    """bus.emit delivers the event to a handler subscribed to the same topic."""
    bus = running_harness.bus
    received: list[AnyEvent] = []
    done = asyncio.Event()

    async def handler(event: AnyEvent) -> None:
        received.append(event)
        running_harness.task_bucket.post_to_loop(done.set)

    bus.on(topic="test.emit_topic", handler=handler, name="test_emit_subscriber")

    await bus.emit("test.emit_topic", BroadcastPayload(value="hello", count=42))

    await asyncio.wait_for(done.wait(), timeout=HANDLER_TIMEOUT)

    assert len(received) == 1
    event = received[0]
    assert event.topic == "test.emit_topic"
    assert isinstance(event.payload, HassettePayload)
    assert event.payload.data == BroadcastPayload(value="hello", count=42)


async def test_bus_emit_event_data_di_accessor(running_harness: "HassetteHarness") -> None:
    """A handler annotated with D.EventData[T] receives the pre-extracted typed data."""
    bus = running_harness.bus
    received_data: list[BroadcastPayload] = []
    done = asyncio.Event()

    async def handler(data: D.EventData[BroadcastPayload]) -> None:
        received_data.append(data)
        running_harness.task_bucket.post_to_loop(done.set)

    bus.on(topic="test.di_topic", handler=handler, name="test_di_subscriber")

    await bus.emit("test.di_topic", BroadcastPayload(value="typed", count=7))

    await asyncio.wait_for(done.wait(), timeout=HANDLER_TIMEOUT)

    assert len(received_data) == 1
    assert received_data[0] == BroadcastPayload(value="typed", count=7)


async def test_bus_emit_self_delivery(running_harness: "HassetteHarness") -> None:
    """An app that emits and subscribes to the same topic receives its own event."""
    bus = running_harness.bus
    received: list[BroadcastPayload] = []
    done = asyncio.Event()

    async def handler(data: D.EventData[BroadcastPayload]) -> None:
        received.append(data)
        running_harness.task_bucket.post_to_loop(done.set)

    bus.on(topic="test.self_delivery", handler=handler, name="test_self_delivery_sub")

    await bus.emit("test.self_delivery", BroadcastPayload(value="self", count=1))

    await asyncio.wait_for(done.wait(), timeout=HANDLER_TIMEOUT)

    assert len(received) == 1
    assert received[0] == BroadcastPayload(value="self", count=1)


async def test_bus_sync_emit_delivers_event(running_harness: "HassetteHarness") -> None:
    """bus.sync.emit delivers the event from a synchronous context."""
    bus = running_harness.bus
    received: list[BroadcastPayload] = []
    done = asyncio.Event()

    async def handler(data: D.EventData[BroadcastPayload]) -> None:
        received.append(data)
        running_harness.task_bucket.post_to_loop(done.set)

    bus.on(topic="test.sync_emit_topic", handler=handler, name="test_sync_emit_sub")

    loop = asyncio.get_running_loop()
    await loop.run_in_executor(
        None,
        lambda: bus.sync.emit("test.sync_emit_topic", BroadcastPayload(value="sync", count=99)),
    )

    await asyncio.wait_for(done.wait(), timeout=HANDLER_TIMEOUT)

    assert len(received) == 1
    assert received[0] == BroadcastPayload(value="sync", count=99)


async def test_bus_emit_no_subscribers(running_harness: "HassetteHarness") -> None:
    """Emit with no subscribers completes without error."""
    bus = running_harness.bus
    await bus.emit("test.no_subscribers", BroadcastPayload(value="dropped", count=0))


def test_app_has_no_send_event() -> None:
    """App.send_event and AppSync.send_event_sync were removed — use bus.emit instead."""
    assert not hasattr(App, "send_event"), "App.send_event was removed — use bus.emit"
    assert not hasattr(AppSync, "send_event_sync"), "AppSync.send_event_sync was removed — use bus.emit"
