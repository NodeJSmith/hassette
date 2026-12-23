"""Shared helpers for bus integration tests."""

import asyncio
import functools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import MagicMock

from hassette.bus.error_context import BusErrorContext
from hassette.commands import InvokeHandler
from hassette.events import HassStateDict, RawStateChangeEvent
from hassette.events.base import AnyEvent, Event, EventPayload
from hassette.testing import HassetteHarness, create_state_change_event, make_state_dict, wait_for
from hassette.testing._factories import clock_stamp
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS, entity_topic

from .conftest import ASYNC_SAFETY_TIMEOUT

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus
    from hassette.bus.duration_timer import DurationTimer
    from hassette.bus.listeners import Subscription
    from hassette.types.types import BusErrorHandlerType

ENTITY = "sensor.overlap"
"""Shared entity id for execution-mode overlap tests (test_execution_modes*.py)."""

# Yielding to the event loop this many times lets a chain of already-scheduled callbacks
# (stream → serve → dispatch → guard → child-task spawn) all run without waiting on wall-clock
# time. Used where there is no completion signal to await on.
EVENT_LOOP_YIELDS = 10

BURST_PAYLOADS = ("event-0", "event-1", "event-2")
"""Rapid-fire payloads ``send_through_mock_executor(burst=True)`` sends to prove debounce/throttle coalescing."""

ExecutorDrain = Literal["pending_tasks", "bucket_empty", "execute_called"]
"""Drain condition names accepted by ``send_through_mock_executor``."""


async def seed(
    harness: HassetteHarness,
    entity_id: str,
    state_value: str,
    *,
    attributes: dict[str, Any] | None = None,
    last_changed: str | None = None,
) -> None:
    """Seed state into the StateProxy, stamped with the harness clock's time.

    ``last_changed`` defaults to the same time as ``last_updated``.
    """
    stamp = clock_stamp(harness.clock)
    await harness.seed_state(
        entity_id,
        cast(
            "HassStateDict",
            make_state_dict(
                entity_id,
                state_value,
                attributes=attributes,
                last_changed=stamp if last_changed is None else last_changed,
                last_updated=stamp,
            ),
        ),
    )


def mock_bus_executor(harness: HassetteHarness) -> MagicMock:
    """The harness's mocked ``CommandExecutor`` behind ``harness.bus_service``."""
    return cast("MagicMock", harness.bus_service._executor)


def make_signaling_handler(harness: HassetteHarness) -> tuple[Callable[[AnyEvent], None], asyncio.Event]:
    """Build a sync ``bus.on`` handler that only signals that it ran.

    Returns ``(handler, handled)``; ``handled`` is set on the event loop each time the handler runs.
    """
    handled = asyncio.Event()

    def handler(_event: AnyEvent) -> None:
        harness.task_bucket.post_to_loop(handled.set)

    return handler, handled


def make_collector(
    hassette: "Hassette",
) -> tuple[Callable[[RawStateChangeEvent], Awaitable[None]], list[RawStateChangeEvent], asyncio.Event]:
    """Build a handler that appends received events and signals completion via task_bucket.

    Returns ``(handler, received, fired)``. The handler appends every event it receives to
    ``received`` and sets ``fired`` (via ``hassette.task_bucket.post_to_loop``) each time it runs.
    Callers that don't need completion signaling — negative-fire tests gated on another wait
    condition — can discard ``fired`` with ``_fired``.
    """
    received: list[RawStateChangeEvent] = []
    fired = asyncio.Event()

    async def handler(event: RawStateChangeEvent) -> None:
        received.append(event)
        hassette.task_bucket.post_to_loop(fired.set)

    return handler, received, fired


class ErrorCollector:
    """Records the `BusErrorContext` values an `on_error` handler receives.

    `record` takes `hassette` as a parameter rather than the collector holding it, because some
    tests construct their collector before the app exists and only reach a `Hassette` through
    `self.hassette` inside the handler.

    `wait()` returns once `expected` errors have been recorded, so tests that route several
    failures into one collector don't assert before the last one arrives.
    """

    def __init__(self, expected: int = 1) -> None:
        self.expected = expected
        self.contexts: list[BusErrorContext] = []
        self.ran: asyncio.Event = asyncio.Event()

    async def record(self, hassette: "Hassette | HassetteHarness", ctx: BusErrorContext) -> None:
        self.contexts.append(ctx)
        if len(self.contexts) >= self.expected:
            hassette.task_bucket.post_to_loop(self.ran.set)

    def bound(self, hassette: "Hassette | HassetteHarness") -> "BusErrorHandlerType":
        """Return an `on_error` handler that records into this collector."""
        return functools.partial(self.record, hassette)

    async def wait(self, timeout: float = ASYNC_SAFETY_TIMEOUT) -> None:
        """Block until `expected` errors have been recorded."""
        await asyncio.wait_for(self.ran.wait(), timeout=timeout)

    def single(self, exc_type: type[Exception]) -> BusErrorContext:
        """Assert exactly one error of `exc_type` was recorded, and return its context."""
        assert len(self.contexts) == 1
        assert isinstance(self.contexts[0].exception, exc_type)
        return self.contexts[0]


@dataclass
class GatedHandlerRecord:
    """Bookkeeping for a handler built by ``make_gated_handler()``.

    ``gate`` blocks the handler until the test calls ``gate.set()``. ``completed`` increments
    whenever the gate resolves without cancellation, regardless of mode. ``cancelled`` is only
    populated for handlers registered with ``mode="restart"``, which observe
    ``asyncio.CancelledError`` while waiting on the gate — simpler callers (single/debounce/
    duration-hold tests) only ever read ``started``.
    """

    gate: asyncio.Event = field(default_factory=asyncio.Event)
    started: int = 0
    cancelled: int = 0
    completed: int = 0


def make_gated_handler() -> tuple[Callable[[RawStateChangeEvent], Awaitable[None]], GatedHandlerRecord]:
    """Build a handler that counts starts and blocks on an internal gate until released.

    Returns ``(handler, record)``. Each invocation increments ``record.started`` and then awaits
    ``record.gate`` (call ``record.gate.set()`` to release it). If the invocation is cancelled
    while waiting — the ``mode="restart"`` case — ``record.cancelled`` is incremented and the
    exception re-raised; otherwise ``record.completed`` is incremented once the gate opens.

    Covers the ``single``/``debounce``/``counts_single``/``duration_single``/``restart`` gated
    started-counter shape. Does not fit the concurrency-peak shape (``parallel``/framework-tier
    concurrent dispatch), which tracks a live count with a ``finally``-block decrement instead —
    use ``make_gated_concurrency_handler()`` there.
    """
    record = GatedHandlerRecord()

    async def handler(_event: RawStateChangeEvent) -> None:
        record.started += 1
        try:
            await record.gate.wait()
            record.completed += 1
        except asyncio.CancelledError:
            record.cancelled += 1
            raise

    return handler, record


@dataclass
class GatedFirstRecord:
    """Bookkeeping for the listener built by ``start_blocked_queued_run()``.

    ``first_started`` is set when the first invocation begins, ``release_first`` lets that invocation
    finish, and ``completed`` lists the new-state value of each invocation that ran to the end.
    """

    first_started: asyncio.Event = field(default_factory=asyncio.Event)
    release_first: asyncio.Event = field(default_factory=asyncio.Event)
    completed: list[str] = field(default_factory=list)


@dataclass
class ConcurrencyRecord:
    """Bookkeeping for a handler built by ``make_gated_concurrency_handler()``.

    ``gate`` blocks every concurrent invocation until the test calls ``gate.set()``. ``concurrent``
    is the live in-flight count; ``peak`` is the highest value ``concurrent`` reached.
    """

    gate: asyncio.Event = field(default_factory=asyncio.Event)
    concurrent: int = 0
    peak: int = 0


def make_gated_concurrency_handler() -> tuple[Callable[[RawStateChangeEvent], Awaitable[None]], ConcurrencyRecord]:
    """Build a handler that tracks concurrent in-flight invocations against a shared gate.

    Returns ``(handler, record)``. Each invocation increments ``record.concurrent``, updates
    ``record.peak`` to the new high-water mark, then awaits ``record.gate`` and decrements
    ``record.concurrent`` in a ``finally`` block regardless of how the wait ends.

    Covers the ``parallel`` and framework-tier concurrent-dispatch shape. Does not fit the gated
    started-counter shape (single/debounce/duration/restart tests) — use ``make_gated_handler()``
    there.
    """
    record = ConcurrencyRecord()

    async def handler(_event: RawStateChangeEvent) -> None:
        record.concurrent += 1
        record.peak = max(record.peak, record.concurrent)
        try:
            await record.gate.wait()
        finally:
            record.concurrent -= 1

    return handler, record


async def send_state_change(
    harness: HassetteHarness,
    entity_id: str,
    old_value: str,
    new_value: str,
) -> None:
    """Send a state change event into the bus."""
    event = create_state_change_event(entity_id=entity_id, old_value=old_value, new_value=new_value)
    await harness.hassette.send_event(event)
    await harness.bus_service.await_dispatch_idle()


async def send_live_event_and_wait_drain(
    hassette: "Hassette",
    bus: "Bus",
    entity_id: str,
    old_value: str,
    new_value: str,
) -> None:
    """Send a state-change event and wait for ``bus.task_bucket`` to drain.

    Used by ``once=True`` tests that prove a second live event does not re-fire an
    already-consumed listener. Unlike ``send_state_change``, it waits on ``bus.task_bucket``
    draining rather than ``bus_service.await_dispatch_idle()``.
    """
    event = create_state_change_event(entity_id=entity_id, old_value=old_value, new_value=new_value)
    await hassette.send_event(event)
    await wait_for(lambda: len(bus.task_bucket) == 0, desc="tasks drain")


async def send_through_mock_executor(
    harness: HassetteHarness,
    topic: str,
    handled: asyncio.Event,
    *,
    burst: bool = False,
    drain: ExecutorDrain | None = None,
) -> MagicMock:
    """Reset the bus executor mock, send events on ``topic``, and wait for dispatch.

    Returns the executor's ``execute`` mock for the caller's assertions. The ``reset_mock()`` runs
    after the caller registers its listener and before any event is sent: ``running_harness`` is
    module-scoped, so without it ``execute`` would still carry calls from earlier tests in the file.

    Sends one event, or ``BURST_PAYLOADS`` back to back when ``burst`` is set (debounce/throttle
    tests). Waits for the handler to set ``handled`` (1s timeout), then for ``drain`` if given:
    ``"pending_tasks"`` waits until ``bus.task_bucket.pending_tasks()`` is empty, ``"bucket_empty"``
    until ``len(bus.task_bucket) == 0``, and ``"execute_called"`` until ``execute.called``. These
    are not interchangeable, so each call site names the condition it was written against.
    """
    execute = mock_bus_executor(harness).execute
    execute.reset_mock()

    for payload in BURST_PAYLOADS if burst else ("test-payload",):
        await harness.send_event(Event(topic=topic, payload=EventPayload(data=payload)))

    await asyncio.wait_for(handled.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    drain_conditions: dict[ExecutorDrain, Callable[[], bool]] = {
        "pending_tasks": lambda: not harness.bus.task_bucket.pending_tasks(),
        "bucket_empty": lambda: len(harness.bus.task_bucket) == 0,
        "execute_called": lambda: execute.called,
    }
    if drain is not None:
        await wait_for(drain_conditions[drain], desc=f"executor dispatch drained ({drain})")
    return execute


def last_invoke_handler(execute: MagicMock) -> InvokeHandler:
    """Assert ``execute`` was called and return its most recent command, checked to be an ``InvokeHandler``."""
    execute.assert_called()
    cmd = execute.call_args.args[0]
    assert isinstance(cmd, InvokeHandler), f"Expected InvokeHandler, got {type(cmd)}"
    return cmd


async def start_blocked_queued_run(
    harness: HassetteHarness,
    bus: "Bus",
    name: str,
    *,
    later_gate: asyncio.Event | None = None,
) -> tuple["Subscription", GatedFirstRecord]:
    """Register a ``mode="queued"`` listener on ENTITY and leave its first run blocked.

    Sends ``v0`` -> ``a`` and returns once that run has started, so later triggers queue behind it.
    It finishes when the test sets ``record.release_first``. Later runs go straight through, unless
    ``later_gate`` is given, in which case they await it.
    """
    record = GatedFirstRecord()

    async def handler(event: RawStateChangeEvent) -> None:
        value = event.payload.data.new_state_value
        assert isinstance(value, str)
        gate = later_gate
        if not record.first_started.is_set():
            record.first_started.set()
            gate = record.release_first
        if gate is not None:
            await gate.wait()
        record.completed.append(value)

    subscription = bus.on_state_change(ENTITY, handler=handler, name=name, mode="queued")
    await fire(harness, "v0", "a")
    await asyncio.wait_for(record.first_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    return subscription, record


async def pump_event_loop() -> None:
    """Yield control to the event loop enough times for scheduled callbacks to drain."""
    for _ in range(EVENT_LOOP_YIELDS):
        await asyncio.sleep(0)


async def fire(harness: HassetteHarness, old: str, new: str) -> None:
    """Send one state-change event on ENTITY without waiting for dispatch to drain.

    A blocking handler keeps dispatch non-idle, so ``await_dispatch_idle`` cannot be used here.
    The event travels the stream → serve → dispatch → guard → child-task path, so callers wait on
    an explicit started-signal (``wait_for``) rather than this function before asserting.
    """
    event = create_state_change_event(entity_id=ENTITY, old_value=old, new_value=new)
    await harness.send_event(event)
    await pump_event_loop()


def get_duration_timer(harness: HassetteHarness, entity_id: str) -> "DurationTimer | None":
    """Get the DurationTimer for the first duration-enabled listener on an entity."""
    topic = entity_topic(entity_id)
    for listener in harness.bus_service.router.get_topic_listeners(topic):
        if listener.entity_watch and listener.entity_watch.timer:
            return listener.entity_watch.timer
    return None


async def wait_for_timer_completed(timer: "DurationTimer | None", timeout: float = ASYNC_SAFETY_TIMEOUT) -> None:
    """Assert a timer was found and await its current cycle's completion event.

    Centralizes the "no-fire" wait idiom used by cancellation tests: a timer must
    exist (the caller looked it up via ``get_duration_timer()``), and its cycle
    must finish — by firing or by cancellation — within the safety-ceiling timeout.
    """
    assert timer is not None
    await asyncio.wait_for(timer.completed.wait(), timeout=timeout)
