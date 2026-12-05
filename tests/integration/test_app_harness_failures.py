"""What AppTestHarness raises for the app's failures, and which bucket owns the work an app starts (spec 170).

The harness is ``Hassette.failure_sink`` for its whole life and, when the block exits cleanly, raises the first
collected failure owned by the app, with each other one attached as a note (D8, D12). Lifecycle hooks run under
the app's own bucket (D1, D3), and error handlers run in the failed callback's owner's bucket (D2), so their
failures name the app.
"""

import asyncio

import pytest

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.events import RawStateChangeEvent
from hassette.testing import AppTestHarness


class FailureConfig(AppConfig):
    """Minimal config for failure tests."""


class RaisingHandlerApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="raises")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        raise ValueError("handler boom")


async def test_a_handler_failure_is_raised_when_the_block_exits() -> None:
    with pytest.raises(ValueError, match="handler boom"):
        async with AppTestHarness(RaisingHandlerApp, config={"instance_name": "raising_handler"}) as harness:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")


async def run_a_failing_handler_then_raise_in_the_body() -> None:
    async with AppTestHarness(RaisingHandlerApp, config={"instance_name": "raising_handler"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        raise AssertionError("body failed")


async def test_when_the_body_raises_its_exception_propagates_with_the_failures_as_notes() -> None:
    with pytest.raises(AssertionError, match="body failed") as exc_info:
        await run_a_failing_handler_then_raise_in_the_body()

    assert any("ValueError: handler boom" in note for note in exc_info.value.__notes__)


class BrokenErrorHandlerApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="raises", on_error=self.on_error)

    async def on_change(self, event: RawStateChangeEvent) -> None:
        raise ValueError("handler boom")

    async def on_error(self, ctx: BusErrorContext) -> None:
        raise RuntimeError("error handler boom")


async def test_an_error_handler_failure_is_attributed_to_the_app() -> None:
    with pytest.raises(ValueError, match="handler boom") as exc_info:
        async with AppTestHarness(BrokenErrorHandlerApp, config={"instance_name": "broken_error_handler"}) as harness:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")

    assert any("RuntimeError: error handler boom" in note for note in exc_info.value.__notes__)


async def report_an_exception_then_a_failed() -> None:
    async with AppTestHarness(RaisingHandlerApp, config={"instance_name": "raising_handler"}) as harness:
        hassette = harness.require_harness().hassette
        hassette.report_failure(harness.app, ValueError("first"))
        hassette.report_failure(harness.app, pytest.fail.Exception("hard stop"))


async def test_a_non_exception_failure_is_raised_in_preference() -> None:
    """``pytest.fail()``'s ``Failed`` is raised even when an ``Exception`` reached the sink first."""
    with pytest.raises(pytest.fail.Exception, match="hard stop") as exc_info:
        await report_an_exception_then_a_failed()

    assert any("ValueError: first" in note for note in exc_info.value.__notes__)


async def test_a_framework_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    """A failure whose owner has no ``App`` ancestor (D7) never fails the test."""
    async with AppTestHarness(RaisingHandlerApp, config={"instance_name": "raising_handler"}) as harness:
        hassette = harness.require_harness().hassette
        hassette.report_failure(hassette, RuntimeError("framework bug"))

    assert "framework bug" in caplog.text


class OrphanTaskInInitApp(App[FailureConfig]):
    """Starts a raw task in ``on_initialize`` that fails, with nobody awaiting it."""

    async def on_initialize(self) -> None:
        asyncio.create_task(self.fail_later())  # noqa: RUF006  # unretrieved on purpose

    async def fail_later(self) -> None:
        await asyncio.sleep(0)
        raise RuntimeError("orphan boom")


async def test_a_raw_task_from_on_initialize_is_owned_by_the_app() -> None:
    """The hook runs under the app's bucket, so its task's unretrieved failure names the app and is raised (D1)."""
    with pytest.raises(RuntimeError, match="orphan boom"):
        async with AppTestHarness(OrphanTaskInInitApp, config={"instance_name": "orphan_task"}):
            pass


class LongTaskInInitApp(App[FailureConfig]):
    """Starts a long-running raw task in ``on_initialize`` and keeps a handle on it."""

    long_task: "asyncio.Task[None]"

    async def on_initialize(self) -> None:
        self.long_task = asyncio.create_task(asyncio.sleep(3600))


async def test_a_raw_task_from_on_initialize_is_cancelled_when_the_app_stops() -> None:
    """A stopped app leaves nothing running (D3)."""
    async with AppTestHarness(LongTaskInInitApp, config={"instance_name": "long_task"}) as harness:
        task = harness.app.long_task
        assert not task.done()

    assert task.cancelled()


class ShutdownTaskApp(App[FailureConfig]):
    """Creates and awaits a task from ``on_shutdown`` (#1947)."""

    shutdown_result: list[str]

    async def on_initialize(self) -> None:
        self.shutdown_result = []

    async def on_shutdown(self) -> None:
        async def flush() -> str:
            await asyncio.sleep(0)
            return "flushed"

        self.shutdown_result.append(await asyncio.create_task(flush()))


async def test_a_shutdown_hook_can_create_and_await_a_task() -> None:
    async with AppTestHarness(ShutdownTaskApp, config={"instance_name": "shutdown_task"}) as harness:
        app = harness.app

    assert app.shutdown_result == ["flushed"]


class FailsDuringStopApp(App[FailureConfig]):
    """Starts a task from ``on_shutdown`` that fails, with nobody awaiting it."""

    async def on_shutdown(self) -> None:
        asyncio.create_task(self.fail_now())  # noqa: RUF006  # unretrieved on purpose
        await asyncio.sleep(0)

    async def fail_now(self) -> None:
        raise RuntimeError("stop boom")


async def test_an_app_task_failing_during_the_apps_stop_is_raised_on_exit() -> None:
    """Failures arriving during teardown are still read: the stop collects garbage before the exit read (D8)."""
    with pytest.raises(RuntimeError, match="stop boom"):
        async with AppTestHarness(FailsDuringStopApp, config={"instance_name": "fails_during_stop"}):
            pass
