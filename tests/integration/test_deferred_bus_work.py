"""An app's debounces, holds and background handler tasks: who lists them, who owns them, what waits for them.

Pins spec 185: listing (D1, D2), one elapsed-time clock for all three timing options (D3, D6), what the drain
waits for (D4), and what an advance waits for and where it steps (D5).
"""

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest
from whenever import Instant, ZonedDateTime

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness, DrainTimeout, _harness, wait_for

if TYPE_CHECKING:
    from hassette.core.bus_service import BusService

START = Instant.from_utc(2026, 4, 7, 6, 0)


class DeferredConfig(AppConfig):
    """No settings."""


class DeferredApp(App[DeferredConfig]):
    """One listener per timing option, each logging the clock time it ran at."""

    runs: list[tuple[str, ZonedDateTime]]
    gate: asyncio.Event
    child: asyncio.Task[None]

    async def on_initialize(self) -> None:
        self.runs = []
        self.gate = asyncio.Event()
        self.bus.on_state_change("sensor.debounce", handler=self.on_debounce, debounce=5, name="debounce")
        self.bus.on_state_change("sensor.hold", changed_to="on", handler=self.on_hold, duration=5, name="hold")
        self.bus.on_state_change("sensor.throttle", handler=self.on_throttle, throttle=60, name="throttle")
        self.bus.on_state_change("sensor.raw", handler=self.on_raw, name="raw")
        self.bus.on_state_change("sensor.held_run", handler=self.on_gated, debounce=5, name="held_run")
        self.bus.on(topic="test.from_job", handler=self.on_job_event, name="from_job")

    def log(self, label: str) -> None:
        self.runs.append((label, self.now()))

    async def on_debounce(self) -> None:
        self.log("debounce")

    async def on_hold(self) -> None:
        self.log("hold")
        self.scheduler.run_in(self.follow_up, 2, name="follow_up")

    async def follow_up(self) -> None:
        self.log("follow_up")

    async def on_throttle(self) -> None:
        self.log("throttle")

    async def on_raw(self) -> None:
        self.child = asyncio.create_task(self.background(), name="raw_child")

    async def background(self) -> None:
        await self.gate.wait()
        self.log("background")

    async def on_gated(self) -> None:
        await self.gate.wait()
        self.log("held_run")

    async def fail(self) -> None:
        raise ValueError("boom")

    async def on_fail(self, _ctx: BusErrorContext) -> None:
        await self.gate.wait()

    async def emit_from_job(self) -> None:
        await self.bus.emit("test.from_job", None)

    async def on_job_event(self) -> None:
        await asyncio.sleep(0)
        self.log("job_event")
        self.bus.on_state_change(
            "sensor.late", handler=self.on_debounce, debounce=1, immediate=True, changed=False, name="late"
        )


def deferred_harness() -> AppTestHarness[DeferredApp]:
    return AppTestHarness(DeferredApp, config={"instance_name": "deferred"}, start_time=START)


def bus_service_of(harness: AppTestHarness[DeferredApp]) -> "BusService":
    return harness.require_harness().bus_service


async def trigger(harness: AppTestHarness[DeferredApp], entity_id: str) -> RawStateChangeEvent:
    return await harness.simulate_state_change(entity_id, old_value="off", new_value="on")


def runs_after_start(app: DeferredApp) -> list[tuple[str, float]]:
    """``app.runs`` with each time as seconds since START."""
    return [(label, (at.to_instant() - START).total("seconds")) for label, at in app.runs]


async def test_waiting_timers_are_listed_with_their_kind_and_due_time():
    async with deferred_harness() as harness:
        bus_service = bus_service_of(harness)
        await trigger(harness, "sensor.debounce")
        await trigger(harness, "sensor.hold")

        waiting = bus_service.waiting_timers(harness.app.bus)

        due = harness.app.now().add(seconds=5)
        assert {(t.listener.identity.name, t.kind, t.due) for t in waiting} == {
            ("debounce", "debounce", due),
            ("hold", "hold", due),
        }
        assert waiting == bus_service.waiting_timers()  # no other bus has any
        assert bus_service.running_work(harness.app.bus) == []  # waiting isn't running
        assert bus_service.is_dispatch_idle


async def test_deferred_work_belongs_to_the_apps_bus():
    """A hold's timer runs in the app's own bucket, so stopping the app ends it."""
    async with deferred_harness() as harness:
        await trigger(harness, "sensor.hold")
        [timer] = bus_service_of(harness).waiting_timers()

        assert timer.task in harness.app.bus.task_bucket.pending_tasks()
        assert timer.task not in bus_service_of(harness).task_bucket.pending_tasks()

        await harness.app.bus.shutdown()
        assert timer.task.done()
        assert bus_service_of(harness).waiting_timers() == []


@pytest.mark.parametrize("immediate", [False, True], ids=["hold", "immediate_fire"])
async def test_a_failure_outside_the_handler_is_reported_against_the_app(monkeypatch, immediate: bool):
    error = RuntimeError("no event")

    def broken_event(*_args: object) -> None:
        raise error

    with pytest.raises(RuntimeError, match="no event"):  # noqa: PT012 — the failure is raised as the block exits
        async with deferred_harness() as harness:
            if immediate:
                await harness.set_state("sensor.now", "on")
            else:
                await trigger(harness, "sensor.hold")
            monkeypatch.setattr(bus_service_of(harness)._duration_hold, "make_synthetic_event", broken_event)

            if immediate:
                harness.app.bus.on_state_change(
                    "sensor.now", handler=harness.app.on_debounce, immediate=True, name="now"
                )
            await harness.advance_time(seconds=5)

    assert harness.app_failures() == [error]


async def test_running_work_lists_a_handlers_raw_task():
    async with deferred_harness() as harness:
        bus_service = bus_service_of(harness)
        app = harness.app
        with pytest.raises(DrainTimeout):  # the raw task waits on the gate
            await harness.simulate_state_change("sensor.raw", old_value="off", new_value="on", timeout=0.2)
        assert bus_service.running_work(app.bus) == [app.child]
        assert bus_service.is_dispatch_idle  # the handler itself has finished
        app.gate.set()
        await harness.drain_task_bucket()


async def test_running_work_lists_a_fired_debounce():
    async with deferred_harness() as harness:
        bus_service = bus_service_of(harness)
        app = harness.app
        await trigger(harness, "sensor.held_run")
        advance = asyncio.create_task(harness.advance_time(seconds=5))
        await wait_for(lambda: bool(bus_service.running_work(app.bus)), desc="debounced run started")
        assert bus_service.waiting_timers() == []
        assert not bus_service.is_dispatch_idle

        app.gate.set()
        await advance
        assert bus_service.running_work(app.bus) == []
        assert bus_service.is_dispatch_idle


async def test_removing_the_listener_of_a_fired_run_keeps_it_counted_until_it_ends():
    async with deferred_harness() as harness:
        bus_service = bus_service_of(harness)
        app = harness.app
        sub = app.bus.on_state_change(
            "sensor.par", handler=app.on_gated, debounce=5, mode="parallel", name="parallel_run"
        )
        await trigger(harness, "sensor.par")
        advance = asyncio.create_task(harness.advance_time(seconds=5))
        await wait_for(lambda: bus_service.dispatch_pending_count == 1, desc="debounced run started")

        sub.cancel()
        assert not bus_service.is_dispatch_idle

        app.gate.set()
        await advance
        assert bus_service.is_dispatch_idle
        assert [label for label, _ in app.runs] == ["held_run"]


async def test_the_drain_waits_for_a_handlers_raw_task_and_names_it_on_timeout():
    async with deferred_harness() as harness:
        with pytest.raises(DrainTimeout, match="raw_child"):
            await harness.simulate_state_change("sensor.raw", old_value="off", new_value="on", timeout=0.2)

        harness.app.gate.set()
        await harness.drain_task_bucket()

        assert [label for label, _ in harness.app.runs] == ["background"]


async def test_the_drain_does_not_wait_for_a_waiting_debounce_or_hold():
    async with deferred_harness() as harness:
        await trigger(harness, "sensor.debounce")
        await trigger(harness, "sensor.hold")
        await harness.drain_task_bucket()

        assert harness.app.runs == []


async def test_advance_fires_deferred_work_at_its_own_time():
    """Follow-up work a hold schedules counts from the step the hold fired at, not the end of the advance."""
    async with deferred_harness() as harness:
        await trigger(harness, "sensor.hold")

        await harness.advance_time(seconds=4)
        assert harness.app.runs == []

        await harness.advance_time(minutes=1)
        assert runs_after_start(harness.app) == [("hold", 5), ("follow_up", 7)]


async def test_advance_waits_for_handlers_of_a_jobs_event_and_steps_to_a_timer_they_arm():
    async with deferred_harness() as harness:
        await harness.set_state("sensor.late", "on")
        harness.app.scheduler.run_in(harness.app.emit_from_job, 10, name="emit")

        await harness.advance_time(minutes=1)

        assert runs_after_start(harness.app) == [("job_event", 10), ("debounce", 11)]


async def test_an_advance_stuck_on_a_handler_and_a_job_names_both_once_and_keeps_waiting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(_harness, "SETTLE_WARNING_SECONDS", 0.05)

    def warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == _harness.__name__ and r.levelno == logging.WARNING]

    async with deferred_harness() as harness:
        harness.app.scheduler.run_in(harness.app.on_gated, 5, name="stuck_job")
        await trigger(harness, "sensor.held_run")
        caplog.clear()

        advance = asyncio.create_task(harness.advance_time(seconds=5))
        await wait_for(lambda: bool(warnings()), desc="stuck advance logged")
        await asyncio.sleep(0.15)  # long enough for a repeat, if it logged more than once

        [message] = warnings()
        assert "scheduler:dispatch_scheduled_job:stuck_job" in message
        assert "bus:mode_invocation:on_gated" in message
        assert not advance.done()

        harness.app.gate.set()
        await advance


async def test_a_stuck_bus_error_handler_is_named_once_in_the_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(_harness, "SETTLE_WARNING_SECONDS", 0.05)
    with pytest.raises(ValueError, match="boom"):  # noqa: PT012 — the failure is raised as the block exits
        async with deferred_harness() as harness:
            app = harness.app
            app.bus.on_state_change("sensor.bad", handler=app.fail, on_error=app.on_fail, debounce=5, name="bad")
            await trigger(harness, "sensor.bad")
            advance = asyncio.create_task(harness.advance_time(seconds=5))
            await wait_for(lambda: "Still waiting" in caplog.text, desc="stuck advance logged")
            app.gate.set()
            await advance

    [message] = [r.getMessage() for r in caplog.records if "Still waiting" in r.getMessage()]
    assert message.count("executor:bus_error_handler:on_fail") == 1


async def test_set_time_fires_each_due_timer_once():
    async with deferred_harness() as harness:
        await trigger(harness, "sensor.debounce")
        await trigger(harness, "sensor.hold")

        await harness.set_time(START.add(hours=1))

        # The follow-up job is due two seconds after the jump, so it hasn't run.
        assert sorted(runs_after_start(harness.app)) == [("debounce", 3600), ("hold", 3600)]


async def test_real_time_does_not_fire_a_debounce_and_the_clock_does():
    async with deferred_harness() as harness:
        harness.app.bus.on_state_change(
            "sensor.short", handler=harness.app.on_debounce, debounce=0.01, name="short_debounce"
        )
        await trigger(harness, "sensor.short")
        await asyncio.sleep(0.05)
        assert harness.app.runs == []

        await harness.advance_time(seconds=0.01)
        assert len(harness.app.runs) == 1


async def test_advance_reopens_a_throttle_window():
    async with deferred_harness() as harness:
        await trigger(harness, "sensor.throttle")
        await harness.advance_time(seconds=59)
        await trigger(harness, "sensor.throttle")
        assert runs_after_start(harness.app) == [("throttle", 0)]

        await harness.advance_time(seconds=1)
        await trigger(harness, "sensor.throttle")
        assert runs_after_start(harness.app) == [("throttle", 0), ("throttle", 60)]
