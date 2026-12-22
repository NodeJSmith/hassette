"""Integration tests for error handler combinations with duration and immediate features.

Covers gaps in the test matrix:
- duration + on_error (app-level and per-listener)
- immediate + on_error (app-level and per-listener)
- immediate + duration + on_error
- on_error passthrough on the 4 Shape B delegate chains (design 007)
"""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, cast

import pytest
from whenever import SYSTEM_TZ, ZonedDateTime

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.events import HassStateDict, RawStateChangeEvent
from hassette.events.hassette import HassetteAppStateEvent, HassetteServiceEvent, HassetteSimpleEvent
from hassette.testing import AppTestHarness, HassetteHarness, make_state_dict, wait_for
from tests.support.helpers import settle

from .conftest import (
    ASYNC_SAFETY_TIMEOUT,
    DURATION,
    ELAPSED_BOUNDARY_DURATION,
    ELAPSED_EXCEEDS_OFFSET_SECONDS,
    ELAPSED_REMAINING_OFFSET_SECONDS,
    REMAINING_FIRE_TIMEOUT,
    HoldClock,
)
from .helpers import ErrorCollector, send_live_event_and_wait_drain, send_state_change

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.bus import Bus


class ErrorPassthroughConfig(AppConfig):
    """Minimal AppConfig for the on_error passthrough delegate tests below."""


def make_error_collector_pair() -> tuple[ErrorCollector, ErrorCollector]:
    """Build the (app_level, per_listener) collector pair used by the three "per-listener wins"
    tests, which prove a per-listener on_error handler takes precedence over an app-level one.
    """
    return ErrorCollector(), ErrorCollector()


async def hold_on_and_wait_for_error(
    harness: HassetteHarness, hold_clock: HoldClock, collector: ErrorCollector
) -> None:
    """Turn light.kitchen on, let its duration hold elapse, and wait for ``collector`` to receive the error."""
    await send_state_change(harness, "light.kitchen", "off", "on")
    hold_clock.advance(DURATION)
    await collector.wait(timeout=ASYNC_SAFETY_TIMEOUT)
    await settle()


async def assert_on_error_passthrough(
    app_cls: type[App[ErrorPassthroughConfig]],
    instance_name: str,
    errors: ErrorCollector,
    *,
    match: str,
    simulate: Callable[[AppTestHarness], Awaitable[object]] | None = None,
) -> None:
    """Run ``app_cls``, trigger its handler with ``simulate``, and assert ``errors`` got its ``ValueError``.

    The harness re-raises the handler's exception on exit, so the run is expected to raise ``match``.
    """

    async def run() -> None:
        async with AppTestHarness(app_cls, config={"instance_name": instance_name}) as harness:
            if simulate is not None:
                await simulate(harness)
            await errors.wait()
            await settle()

    with pytest.raises(ValueError, match=match):
        await run()

    errors.single(ValueError)


async def test_duration_app_level_error_handler(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    hold_clock: HoldClock,
) -> None:
    """Duration timer fires, handler raises → app-level on_error receives the error context."""
    harness, hassette, bus = bus_harness

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise ValueError("duration handler failed")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=bad_handler,
        duration=DURATION,
        name="duration_app_level_error_handler",
    )

    await hold_on_and_wait_for_error(harness, hold_clock, errors)

    ctx = errors.single(ValueError)
    assert str(ctx.exception) == "duration handler failed"
    assert "bad_handler" in ctx.listener_name


async def test_duration_per_listener_error_handler_wins(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    hold_clock: HoldClock,
) -> None:
    """Duration fire + per-listener on_error takes precedence over app-level handler."""
    harness, hassette, bus = bus_harness

    app_level, per_listener = make_error_collector_pair()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise RuntimeError("per-listener duration failure")

    bus.on_error(app_level.bound(hassette))
    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=bad_handler,
        duration=DURATION,
        on_error=per_listener.bound(hassette),
        name="duration_per_listener_error_handler_wins",
    )

    await hold_on_and_wait_for_error(harness, hold_clock, per_listener)

    per_listener.single(RuntimeError)
    assert not app_level.contexts


async def test_duration_error_handler_receives_original_event(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    hold_clock: HoldClock,
) -> None:
    """Error context from a duration fire carries the original triggering event."""
    harness, hassette, bus = bus_harness

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise TypeError("check event in context")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=bad_handler,
        duration=DURATION,
        name="duration_error_handler_receives_original_event",
    )

    await hold_on_and_wait_for_error(harness, hold_clock, errors)

    ctx = errors.single(TypeError)
    assert isinstance(ctx.event, RawStateChangeEvent)
    assert ctx.event.payload.data.new_state is not None
    assert ctx.event.payload.data.new_state["state"] == "on"


async def test_duration_once_error_handler_and_removal(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
    hold_clock: HoldClock,
) -> None:
    """once=True + duration + on_error: handler raises, error handler fires, listener still removed."""
    harness, hassette, bus = bus_harness

    errors = ErrorCollector()
    call_count = 0

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        nonlocal call_count
        call_count += 1
        raise ValueError("once + duration + error")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "light.kitchen",
        changed_to="on",
        handler=bad_handler,
        duration=DURATION,
        once=True,
        name="duration_once_error_handler_and_removal",
    )

    await hold_on_and_wait_for_error(harness, hold_clock, errors)
    assert call_count == 1
    errors.single(ValueError)

    await wait_for(lambda: not bus.task_bucket.pending_tasks(), desc="tasks drain")

    # Second trigger — listener should be gone (once contract upheld despite exception)
    await send_state_change(harness, "light.kitchen", "on", "off")
    await send_state_change(harness, "light.kitchen", "off", "on")
    assert hold_clock.deadlines() == []  # the removed listener armed no new hold

    assert call_count == 1, f"once=True handler fired {call_count} times despite error"
    assert len(errors.contexts) == 1


async def test_immediate_app_level_error_handler(bus_harness: tuple[HassetteHarness, "Hassette", "Bus"]) -> None:
    """Immediate fire handler raises → app-level on_error receives the error context."""
    harness, hassette, bus = bus_harness

    await harness.seed_state("light.kitchen", cast("HassStateDict", make_state_dict("light.kitchen", "on")))

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise ValueError("immediate handler failed")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "light.kitchen", handler=bad_handler, changed=False, immediate=True, name="immediate_app_level_error_handler"
    )

    await errors.wait()
    await settle()

    ctx = errors.single(ValueError)
    assert str(ctx.exception) == "immediate handler failed"
    assert "bad_handler" in ctx.listener_name


async def test_immediate_per_listener_error_handler_wins(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Immediate fire + per-listener on_error takes precedence over app-level handler."""
    harness, hassette, bus = bus_harness

    await harness.seed_state("switch.outlet", cast("HassStateDict", make_state_dict("switch.outlet", "on")))

    app_level, per_listener = make_error_collector_pair()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise RuntimeError("per-listener immediate failure")

    bus.on_error(app_level.bound(hassette))
    bus.on_state_change(
        "switch.outlet",
        handler=bad_handler,
        changed=False,
        immediate=True,
        on_error=per_listener.bound(hassette),
        name="immediate_per_listener_error_handler_wins",
    )

    await per_listener.wait()
    await settle()

    per_listener.single(RuntimeError)
    assert not app_level.contexts


async def test_immediate_once_error_handler_and_removal(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Immediate + once=True + on_error: handler raises, error handler fires, listener consumed."""
    harness, hassette, bus = bus_harness

    await harness.seed_state("switch.outlet", cast("HassStateDict", make_state_dict("switch.outlet", "on")))

    errors = ErrorCollector()
    call_count = 0

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        nonlocal call_count
        call_count += 1
        raise ValueError("immediate + once + error")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "switch.outlet",
        handler=bad_handler,
        changed=False,
        immediate=True,
        once=True,
        name="immediate_once_error_handler_and_removal",
    )

    await errors.wait()
    await settle()
    assert call_count == 1
    errors.single(ValueError)

    # Live event — listener should be consumed
    await send_live_event_and_wait_drain(hassette, bus, "switch.outlet", "on", "off")

    assert call_count == 1, f"once=True handler fired {call_count} times despite error"


async def test_immediate_error_handler_receives_synthetic_event(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Error context from an immediate fire carries the synthetic event (old_state=None)."""
    harness, hassette, bus = bus_harness

    await harness.seed_state("sensor.temp", cast("HassStateDict", make_state_dict("sensor.temp", "25.5")))

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise TypeError("check synthetic event in error context")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "sensor.temp",
        handler=bad_handler,
        changed=False,
        immediate=True,
        name="immediate_error_handler_receives_synthetic_event",
    )

    await errors.wait()
    await settle()

    ctx = errors.single(TypeError)
    assert isinstance(ctx.event, RawStateChangeEvent)
    assert ctx.event.payload.data.old_state is None
    assert ctx.event.payload.data.new_state is not None
    assert ctx.event.payload.data.new_state["state"] == "25.5"


async def test_immediate_duration_elapsed_exceeds_error_handler(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Immediate + duration (elapsed >= duration) + on_error: fires immediately, error handler called."""
    harness, hassette, bus = bus_harness

    past = ZonedDateTime.now(SYSTEM_TZ).subtract(seconds=ELAPSED_EXCEEDS_OFFSET_SECONDS)
    await harness.seed_state(
        "switch.boiler",
        cast("HassStateDict", make_state_dict("switch.boiler", "on", last_changed=past.format_iso())),
    )

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise ValueError("immediate + duration + error (elapsed exceeds)")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "switch.boiler",
        handler=bad_handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        name="immediate_duration_elapsed_exceeds_error_handler",
    )

    await errors.wait()
    await settle()

    ctx = errors.single(ValueError)
    assert "bad_handler" in ctx.listener_name


async def test_immediate_duration_remaining_timer_error_handler(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Immediate + duration (elapsed < duration) + on_error: timer fires after remaining, error handler called."""
    harness, hassette, bus = bus_harness

    past = ZonedDateTime.now(SYSTEM_TZ).subtract(seconds=ELAPSED_REMAINING_OFFSET_SECONDS)
    await harness.seed_state(
        "switch.fan",
        cast("HassStateDict", make_state_dict("switch.fan", "on", last_changed=past.format_iso())),
    )

    errors = ErrorCollector()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise RuntimeError("timer fire after remaining")

    bus.on_error(errors.bound(hassette))
    bus.on_state_change(
        "switch.fan",
        handler=bad_handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        name="immediate_duration_remaining_timer_error_handler",
    )

    await settle()
    assert not errors.contexts

    # Should fire after remaining ~2s
    await errors.wait(timeout=REMAINING_FIRE_TIMEOUT)
    await settle()

    errors.single(RuntimeError)


async def test_immediate_duration_per_listener_error_handler(
    bus_harness: tuple[HassetteHarness, "Hassette", "Bus"],
) -> None:
    """Three-way combo with per-listener on_error: per-listener wins over app-level."""
    harness, hassette, bus = bus_harness

    past = ZonedDateTime.now(SYSTEM_TZ).subtract(seconds=ELAPSED_EXCEEDS_OFFSET_SECONDS)
    await harness.seed_state(
        "switch.heater",
        cast("HassStateDict", make_state_dict("switch.heater", "on", last_changed=past.format_iso())),
    )

    app_level, per_listener = make_error_collector_pair()

    async def bad_handler(_event: RawStateChangeEvent) -> None:
        raise TypeError("three-way combo per-listener")

    bus.on_error(app_level.bound(hassette))
    bus.on_state_change(
        "switch.heater",
        handler=bad_handler,
        changed=False,
        immediate=True,
        duration=ELAPSED_BOUNDARY_DURATION,
        on_error=per_listener.bound(hassette),
        name="immediate_duration_per_listener_error_handler",
    )

    await per_listener.wait()
    await settle()

    per_listener.single(TypeError)
    assert not app_level.contexts


# on_error passthrough on Shape B delegates (design 007) — each delegate forwards its on_error
# param to the true primary; these tests prove the forwarding actually reaches the error handler,
# not just that the parameter exists on the delegate's signature.


async def test_on_homeassistant_start_on_error_passthrough() -> None:
    """on_error passed to on_homeassistant_start fires via the on_call_service primary."""
    errors = ErrorCollector()

    class HaStartErrorApp(App[ErrorPassthroughConfig]):
        async def on_initialize(self) -> None:
            self.bus.on_homeassistant_start(handler=self.on_start, name="ha_start_error", on_error=self.on_err)

        async def on_start(self) -> None:
            raise ValueError("ha start handler failed")

        async def on_err(self, ctx: BusErrorContext) -> None:
            await errors.record(self.hassette, ctx)

    await assert_on_error_passthrough(
        HaStartErrorApp,
        "ha_start_error_app",
        errors,
        match="ha start handler failed",
        simulate=lambda harness: harness.simulate_homeassistant_start(),
    )


async def test_on_hassette_service_failed_on_error_passthrough() -> None:
    """on_error passed to on_hassette_service_failed fires via the on_hassette_service_status primary."""
    errors = ErrorCollector()

    class ServiceFailedErrorApp(App[ErrorPassthroughConfig]):
        async def on_initialize(self) -> None:
            self.bus.on_hassette_service_failed(
                handler=self.on_failed, name="service_failed_error", on_error=self.on_err
            )

        async def on_failed(self, event: HassetteServiceEvent) -> None:
            raise ValueError("service failed handler failed")

        async def on_err(self, ctx: BusErrorContext) -> None:
            await errors.record(self.hassette, ctx)

    await assert_on_error_passthrough(
        ServiceFailedErrorApp,
        "service_failed_error_app",
        errors,
        match="service failed handler failed",
        simulate=lambda harness: harness.simulate_hassette_service_failed("SyntheticErrorPassthroughService"),
    )


async def test_on_websocket_connected_on_error_passthrough() -> None:
    """on_error passed to on_websocket_connected fires via the on() primary."""
    errors = ErrorCollector()

    class WebsocketConnectedErrorApp(App[ErrorPassthroughConfig]):
        async def on_initialize(self) -> None:
            self.bus.on_websocket_connected(handler=self.on_connected, name="ws_connected_error", on_error=self.on_err)

        async def on_connected(self, event: HassetteSimpleEvent) -> None:
            raise ValueError("websocket connected handler failed")

        async def on_err(self, ctx: BusErrorContext) -> None:
            await errors.record(self.hassette, ctx)

    await assert_on_error_passthrough(
        WebsocketConnectedErrorApp,
        "websocket_connected_error_app",
        errors,
        match="websocket connected handler failed",
        simulate=lambda harness: harness.simulate_websocket_connected(),
    )


async def test_on_app_running_on_error_passthrough() -> None:
    """on_error passed to on_app_running fires via the on_app_state_changed primary."""
    errors = ErrorCollector()

    class AppRunningErrorApp(App[ErrorPassthroughConfig]):
        async def on_initialize(self) -> None:
            self.bus.on_app_running(handler=self.on_running, name="app_running_error", on_error=self.on_err)

        async def on_running(self, event: HassetteAppStateEvent) -> None:
            raise ValueError("app running handler failed")

        async def on_err(self, ctx: BusErrorContext) -> None:
            await errors.record(self.hassette, ctx)

    # Startup sends the app's own RUNNING event, so the test simulates none.
    await assert_on_error_passthrough(
        AppRunningErrorApp, "app_running_error_app", errors, match="app running handler failed"
    )
