"""Tests for the iterative AppTestHarness drain implementation.

Covers:
- Depth-1, depth-2, depth-3 task chains
- Perpetually-spawning handler timeout
- Spawned-task exceptions raised when the harness block exits (the drain only waits)
- Multiple spawned-task exceptions: the first raised, the rest as notes
- Timeout message includes pending task names
- Timeout message has debounce hint when applicable
- Public accessors only (no private attribute access in drain source)
"""

import asyncio
import inspect
import math
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness, DrainTimeout

FAILING_TASK_NAME = "fail_and_hang:fails"


class DrainTestConfig(AppConfig):
    """Minimal config for drain tests."""


class Depth1App(App[DrainTestConfig]):
    """Handler that calls api.turn_on directly."""

    turn_on_called: bool

    async def on_initialize(self) -> None:
        self.turn_on_called = False
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="depth1_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        await self.api.turn_on("light.kitchen")
        self.turn_on_called = True


async def test_drain_waits_for_depth_1_task_chain() -> None:
    """Depth-1: handler completes normally, drain returns cleanly."""
    async with AppTestHarness(Depth1App, config={"instance_name": "depth1_app"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        assert harness.app.turn_on_called is True
        harness.api_recorder.assert_called("turn_on", entity_id="light.kitchen")


class Depth2App(App[DrainTestConfig]):
    """Handler spawns a task via task_bucket.spawn; spawned task calls api.turn_on."""

    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="depth2_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self.secondary(), name="my_secondary_task")

    async def secondary(self) -> None:
        await self.api.turn_on("light.living_room")


async def test_drain_waits_for_depth_2_task_chain() -> None:
    """Depth-2: handler spawns a task; drain waits for the spawned task to complete."""
    async with AppTestHarness(Depth2App, config={"instance_name": "depth2_app"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        # Without iterative drain, this would fail because the spawned task
        # would not have run yet when the drain returned.
        harness.api_recorder.assert_called("turn_on", entity_id="light.living_room")


class Depth3App(App[DrainTestConfig]):
    """Handler spawns task A, which spawns task B, which calls api.turn_on.

    task_b_gate is an asyncio.Event that task_b awaits before calling api.turn_on.
    Tests can verify that the drain has NOT returned before releasing the gate,
    proving that the drain actually blocked on task_b rather than merely observing
    that task_b happened to complete before the assertion.
    """

    task_b_gate: asyncio.Event

    async def on_initialize(self) -> None:
        self.task_b_gate = asyncio.Event()
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="depth3_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self.task_a(), name="task_a")

    async def task_a(self) -> None:
        self.task_bucket.spawn(self.task_b(), name="task_b")

    async def task_b(self) -> None:
        # Gate: wait until the test releases us, proving the drain had to block here.
        await self.task_b_gate.wait()
        await self.api.turn_on("light.bedroom")


async def test_drain_waits_for_depth_3_task_chain() -> None:
    """Depth-3: handler → task A → task B; drain waits for the full chain.

    Uses an asyncio.Event gate on task_b to prove the drain actually blocked
    on task_b, rather than merely asserting that turn_on was eventually called.
    The gate prevents task_b from completing until we verify the drain is still
    in progress (following the regression test pattern from regression-test-patterns.md).
    """
    async with AppTestHarness(Depth3App, config={"instance_name": "depth3_app"}) as harness:
        # Start the drain in the background — it must block on task_b's gate
        drain_task = asyncio.create_task(
            harness.simulate_state_change("sensor.test", old_value="off", new_value="on"),
            name="drain_outer",
        )
        # Yield to let the drain run until it blocks on task_b_gate
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        # The drain should NOT be done yet because task_b is gated
        assert not drain_task.done(), (
            "Drain returned before task_b_gate was set — drain did not actually block on task_b"
        )
        # Release the gate; drain should now complete
        harness.app.task_b_gate.set()
        await drain_task
        harness.api_recorder.assert_called("turn_on", entity_id="light.bedroom")


class PerpetualSpawnApp(App[DrainTestConfig]):
    """Handler that perpetually spawns short-lived tasks, preventing drain from completing."""

    _keep_spawning: bool

    async def on_initialize(self) -> None:
        self._keep_spawning = True
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="perpetual_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self.spawner(), name="my_handler:perpetual")

    async def spawner(self) -> None:
        while self._keep_spawning:
            self.task_bucket.spawn(self.short_work(), name="my_handler:perpetual_child")
            await asyncio.sleep(0.01)

    async def short_work(self) -> None:
        await asyncio.sleep(0.005)


async def test_drain_times_out_on_perpetually_spawning_handler() -> None:
    """Perpetually-spawning handler causes drain to raise DrainTimeout."""
    async with AppTestHarness(PerpetualSpawnApp, config={"instance_name": "perpetual_spawn_app"}) as harness:
        with pytest.raises(DrainTimeout):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on", timeout=0.15)
        # Stop the spawner to allow clean teardown
        harness.app._keep_spawning = False


async def test_drain_timeout_message_includes_pending_task_names() -> None:
    """DrainTimeout message includes pending task names from task_bucket."""
    async with AppTestHarness(PerpetualSpawnApp, config={"instance_name": "perpetual_spawn_app"}) as harness:
        with pytest.raises(DrainTimeout) as exc_info:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on", timeout=0.15)
        harness.app._keep_spawning = False

        msg = str(exc_info.value)
        # The task names should appear in the diagnostic message
        assert "my_handler" in msg or "pending task names" in msg


# A secondary task's failure doesn't interrupt the drain: the harness collects it and raises it when the
# ``async with`` block exits (spec 170 D8, D12).


class SingleExceptionApp(App[DrainTestConfig]):
    """Handler spawns a task that yields once then raises ValueError.

    The yield ensures the task is still in-flight when the drain checks
    pending_tasks(), so asyncio.wait() can observe the exception.
    """

    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="single_exc_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self._crashing_work(), name="my_crashing_task")

    async def _crashing_work(self) -> None:
        # Sleep briefly so the task is still in-flight when the drain's Step 2 runs.
        await asyncio.sleep(0.02)
        raise ValueError("boom")


async def test_spawned_task_exception_is_raised_when_the_block_exits() -> None:
    """A task a handler spawned that raises doesn't fail the drain; the block's exit raises it as is."""
    reached: list[str] = []
    with pytest.raises(ValueError, match="boom"):
        await simulate_then_exit(SingleExceptionApp, "single_exception_app", reached)
    assert reached == ["simulated"], "simulate_state_change raised the failure instead of the block's exit"


class TwoSpawnedExceptionApp(App[DrainTestConfig]):
    """Handler spawns two tasks that each raise a different exception."""

    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="two_exc_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self._crash_value(), name="crash_value_task")
        self.task_bucket.spawn(self._crash_runtime(), name="crash_runtime_task")

    async def _crash_value(self) -> None:
        # Sleep briefly so the task is still in-flight when the drain's Step 2 runs.
        await asyncio.sleep(0.02)
        raise ValueError("error_one")

    async def _crash_runtime(self) -> None:
        # Sleep briefly so the task is still in-flight when the drain's Step 2 runs.
        await asyncio.sleep(0.02)
        raise RuntimeError("error_two")


async def test_multiple_spawned_task_exceptions_raise_the_first_with_the_rest_as_notes() -> None:
    """Every collected failure is visible: one is raised, the other is attached to it as a note."""
    reached: list[str] = []
    with pytest.raises((ValueError, RuntimeError)) as exc_info:
        await simulate_then_exit(TwoSpawnedExceptionApp, "two_spawned_exception_app", reached)
    assert reached == ["simulated"], "simulate_state_change raised the failure instead of the block's exit"

    raised = exc_info.value
    other = "RuntimeError: error_two" if isinstance(raised, ValueError) else "ValueError: error_one"
    assert any(other in note for note in getattr(raised, "__notes__", []))


# NOTE: Bus debounce tasks are tracked in App.bus.task_bucket (not App.task_bucket),
# because Bus.on_state_change passes bus.task_bucket to Listener.create → RateLimiter.
# The drain checks app.task_bucket.pending_tasks() — bus-owned debounce tasks are
# NOT visible there.
#
# This test exercises the debounce hint path by having the handler directly spawn a
# long-running task named "handler:debounce" into app.task_bucket (simulating what
# a debounce-spawning handler would put there if the task were in app.task_bucket).
# The hint fires because any("debounce" in n for n in task_names) is True.


class DebounceHintApp(App[DrainTestConfig]):
    """Handler spawns a 'handler:debounce'-named task that sleeps for 5s.

    Simulates the pattern that would trigger the debounce hint in the drain's
    _raise_drain_timeout diagnostic, exercising the hint logic.
    """

    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="debounce_hint_test")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        # Spawn a long-running task named like a debounce task to trigger the hint
        self.task_bucket.spawn(self._long_running(), name="handler:debounce")

    async def _long_running(self) -> None:
        await asyncio.sleep(5.0)


async def test_drain_timeout_message_has_debounce_hint_when_applicable() -> None:
    """When a 'handler:debounce'-named task is pending and drain times out, message includes debounce hint."""
    async with AppTestHarness(DebounceHintApp, config={"instance_name": "debounce_hint_app"}) as harness:
        with pytest.raises(DrainTimeout) as exc_info:
            # timeout=0.15 is shorter than the 5s sleep, so drain times out
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on", timeout=0.15)
        msg = str(exc_info.value)
        assert "debounce" in msg


@pytest.mark.parametrize("timeout", [math.nan, math.inf, -math.inf, -1.0])
async def test_drain_rejects_invalid_timeout(timeout: float) -> None:
    """Invalid drain timeouts fail immediately instead of disabling the deadline."""
    async with AppTestHarness(Depth1App, config={"instance_name": "depth1_app"}) as harness:
        with pytest.raises(ValueError, match="timeout must be finite and non-negative"):
            await asyncio.wait_for(harness.drain_task_bucket(timeout=timeout), timeout=0.2)


async def test_simulation_rejects_invalid_timeout_before_dispatch() -> None:
    """Timeout validation happens before the simulation can emit an event."""
    async with AppTestHarness(Depth1App, config={"instance_name": "depth1_app"}) as harness:
        hassette = harness.require_harness().hassette
        with patch.object(hassette, "send_event", new_callable=AsyncMock) as send_event:
            with pytest.raises(ValueError, match="timeout must be finite and non-negative"):
                await harness.simulate_state_change(
                    "sensor.test",
                    old_value="off",
                    new_value="on",
                    timeout=math.nan,
                )
            send_event.assert_not_awaited()


def test_drain_uses_public_accessors_not_private_attributes() -> None:
    """Drain implementation uses only public accessors, not private fields.

    Introspects the source of drain_task_bucket to confirm no direct access to
    private BusService or TaskBucket internals. This acts as a regression guard
    against future refactoring that re-introduces private attribute access.
    """
    source = inspect.getsource(AppTestHarness.drain_task_bucket)
    assert "dispatch_tracker" not in source, (
        "drain_task_bucket must not reach into bus_service.dispatch_tracker; "
        "use bus_service.dispatch_pending_count, is_dispatch_idle or await_dispatch_idle()"
    )
    assert "task_bucket._tasks" not in source, (
        "drain_task_bucket must not access app.task_bucket._tasks directly; use app.task_bucket.pending_tasks()"
    )


class FailingAndHangingTasksApp(App[DrainTestConfig]):
    """Handler that spawns one task that fails while the drain waits and one that outlives the drain."""

    release: asyncio.Event
    snapshot_taken: asyncio.Event

    async def on_initialize(self) -> None:
        self.release = asyncio.Event()
        self.snapshot_taken = asyncio.Event()
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="fail_and_hang")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        self.task_bucket.spawn(self.fail(), name=FAILING_TASK_NAME)
        self.task_bucket.spawn(self.release.wait(), name="fail_and_hang:hangs")

    async def fail(self) -> None:
        await self.snapshot_taken.wait()  # fail only once the drain holds a snapshot with this task in it
        raise ValueError("task boom")


async def drain_to_a_timeout_then_exit() -> None:
    async with AppTestHarness(FailingAndHangingTasksApp, config={"instance_name": "fail_and_hang"}) as harness:
        app = harness.app
        real_pending_tasks = app.task_bucket.pending_tasks

        def pending_tasks_signalling_snapshot() -> list[asyncio.Task[object]]:
            tasks = real_pending_tasks()
            if any(t.get_name() == FAILING_TASK_NAME for t in tasks):
                app.snapshot_taken.set()
            return tasks

        with (
            patch.object(app.task_bucket, "pending_tasks", new=pending_tasks_signalling_snapshot),
            pytest.raises(DrainTimeout) as exc_info,
        ):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on", timeout=0.2)
        kept = exc_info.value  # held through harness exit, as a test's own variable would be
        harness.app.release.set()
        assert kept is not None


async def test_a_failed_task_is_still_raised_at_exit_after_the_drain_times_out() -> None:
    """The drain's frame doesn't keep a failed task alive, so a kept DrainTimeout doesn't hide the failure."""
    with pytest.raises(ValueError, match="task boom"):
        await drain_to_a_timeout_then_exit()


async def simulate_then_exit(app_cls: type[App[Any]], instance_name: str, reached: list[str]) -> None:
    """Simulate one state change inside a harness, recording that the simulate call returned before the exit."""
    async with AppTestHarness(app_cls, config={"instance_name": instance_name}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        reached.append("simulated")
