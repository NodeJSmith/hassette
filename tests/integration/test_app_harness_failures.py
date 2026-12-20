"""What AppTestHarness raises for the app's failures, and which bucket owns the work an app starts (spec 170).

The harness is ``Hassette.failure_sink`` for its whole life and, when the block exits cleanly, raises the first
collected failure owned by the app, with each other one attached as a note (D8, D12). Lifecycle hooks run under
the app's own bucket (D1, D3), and error handlers run in the failed callback's owner's bucket (D2), so their
failures name the app.
"""

import asyncio
import contextvars
import logging
from dataclasses import dataclass
from typing import Any

import pytest
from hassette_wire import ResourceStatus

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.events import RawStateChangeEvent
from hassette.resources.base import Resource
from hassette.resources.service import Service
from hassette.testing import AppTestHarness, wait_for
from tests.support.scheduler_dispatch_helpers import dispatch_at_fire_time, get_job_by_name


class FailureConfig(AppConfig):
    """Minimal config for failure tests."""


class RaisingHandlerApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="raises")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        raise ValueError("handler boom")


async def test_a_handler_failure_is_raised_when_the_block_exits() -> None:
    reached: list[str] = []
    with pytest.raises(ValueError, match="handler boom"):
        await simulate_then_exit(RaisingHandlerApp, "raising_handler", reached)
    assert reached == ["simulated"], "simulate_state_change raised the failure instead of the block's exit"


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
    reached: list[str] = []
    with pytest.raises(ValueError, match="handler boom") as exc_info:
        await simulate_then_exit(BrokenErrorHandlerApp, "broken_error_handler", reached)
    assert reached == ["simulated"], "simulate_state_change raised the failure instead of the block's exit"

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
    """Failures arriving during teardown are still read: the harness yields two loop turns before the exit read (D8)."""
    with pytest.raises(RuntimeError, match="stop boom"):
        async with AppTestHarness(FailsDuringStopApp, config={"instance_name": "fails_during_stop"}):
            pass


class RaisingShutdownApp(App[FailureConfig]):
    async def on_shutdown(self) -> None:
        raise KeyError("shut")


async def test_an_apps_raising_shutdown_hook_is_raised_on_a_clean_exit() -> None:
    with pytest.raises(KeyError, match="shut") as exc_info:
        async with AppTestHarness(RaisingShutdownApp, config={"instance_name": "raising_shutdown"}):
            pass

    assert not any("KeyError" in note for note in getattr(exc_info.value, "__notes__", [])), (
        "the shutdown failure was reported more than once"
    )


async def test_when_the_body_raises_a_shutdown_hook_failure_is_attached_as_a_note() -> None:
    with pytest.raises(AssertionError, match="body failed") as exc_info:
        async with AppTestHarness(RaisingShutdownApp, config={"instance_name": "raising_shutdown"}):
            raise AssertionError("body failed")

    assert any("KeyError: 'shut'" in note for note in exc_info.value.__notes__)


class ExplicitContextTaskApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        asyncio.create_task(self.fail(), context=contextvars.Context())  # noqa: RUF006 - unreferenced on purpose: only an unretrieved failure reaches the handler

    async def fail(self) -> None:
        raise ValueError("explicit context boom")


async def test_a_task_created_with_an_explicit_context_is_still_owned_by_the_app() -> None:
    """The bucket that admitted the task owns its failure, even though its context carries no bucket."""
    with pytest.raises(ValueError, match="explicit context boom"):
        async with AppTestHarness(ExplicitContextTaskApp, config={"instance_name": "explicit_context"}):
            await asyncio.sleep(0)


class FailingHandlerApp(App[FailureConfig]):
    """Registers one handler in the mode named by ``mode``; the handler calls ``pytest.fail()``."""

    mode: str = "single"

    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="fails", mode=self.mode)

    async def on_change(self, event: RawStateChangeEvent) -> None:
        pytest.fail("handler said fail")


@pytest.mark.parametrize("mode", ["single", "restart", "queued", "parallel"])
async def test_pytest_fail_in_a_handler_fails_the_test_in_every_execution_mode(mode: str) -> None:
    app_cls = type("FailingHandlerAppInMode", (FailingHandlerApp,), {"mode": mode})
    reached: list[str] = []
    with pytest.raises(pytest.fail.Exception, match="handler said fail"):
        await simulate_then_exit(app_cls, f"failing_{mode}", reached)
    assert reached == ["simulated"], "simulate_state_change raised the failure instead of the block's exit"


@dataclass(frozen=True)
class FrozenDataclassError(Exception):  # add_note raises FrozenInstanceError on it
    reason: str


async def report_a_frozen_failure_then_another() -> None:
    async with AppTestHarness(RaisingHandlerApp, config={"instance_name": "raising_handler"}) as harness:
        hassette = harness.require_harness().hassette
        hassette.report_failure(harness.app, FrozenDataclassError("frozen"))
        hassette.report_failure(harness.app, ValueError("second"))


async def test_a_failure_that_cannot_take_a_note_is_still_raised() -> None:
    with pytest.raises(FrozenDataclassError):
        await report_a_frozen_failure_then_another()


class ShutdownRaisingService(Service):
    """An optional app-owned service: its serve wrapper sets STOPPED before ``on_shutdown`` runs."""

    required = False

    async def serve(self) -> None:
        await asyncio.Event().wait()

    async def on_shutdown(self) -> None:
        raise RuntimeError("service shutdown boom")


class OwnsShutdownRaisingServiceApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        self.add_child(ShutdownRaisingService)


async def run_the_service_app_recording_reports(reports: list[tuple[Resource, BaseException]]) -> None:
    async with AppTestHarness(OwnsShutdownRaisingServiceApp, config={"instance_name": "owns_service"}) as harness:
        hassette = harness.require_harness().hassette
        real_report = hassette.report_failure

        def spy(owner: Resource, exc: BaseException, note: str | None = None) -> None:
            reports.append((owner, exc))
            real_report(owner, exc, note=note)

        hassette.report_failure = spy


async def test_a_services_shutdown_hook_failure_is_reported_once_even_though_the_service_is_stopped() -> None:
    reports: list[tuple[Resource, BaseException]] = []
    with pytest.raises(RuntimeError, match="service shutdown boom"):
        await run_the_service_app_recording_reports(reports)

    assert [type(owner).__name__ for owner, _ in reports] == ["ShutdownRaisingService"]


class ServeRaisingService(Service):
    required = False

    async def serve(self) -> None:
        raise RuntimeError("serve boom")


class OwnsServeRaisingServiceApp(App[FailureConfig]):
    async def on_initialize(self) -> None:
        self.add_child(ServeRaisingService)


async def run_the_serve_failing_app(failures: list[BaseException]) -> None:
    """Fill ``failures`` with the harness's collected app failures before its exit re-raises the first one."""
    async with AppTestHarness(OwnsServeRaisingServiceApp, config={"instance_name": "owns_serve"}) as harness:
        service = next(c for c in harness.app.children if isinstance(c, ServeRaisingService))
        await wait_for(lambda: service.status == ResourceStatus.FAILED, desc="the service's serve() to fail")
        collector = harness._failures
        assert collector is not None
        failures.extend(collector.app_failures())


async def test_a_services_serve_failure_is_reported_once_and_raised_on_exit() -> None:
    """The harness replaces service-failure routing, but the failure is still reported (spec 171 D7)."""
    failures: list[BaseException] = []
    with pytest.raises(RuntimeError, match="serve boom"):
        await run_the_serve_failing_app(failures)

    assert [str(exc) for exc in failures] == ["serve boom"]


async def simulate_then_exit(app_cls: type[App[Any]], instance_name: str, reached: list[str]) -> None:
    """Simulate one state change inside a harness, recording that the simulate call returned before the exit."""
    async with AppTestHarness(app_cls, config={"instance_name": instance_name}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        reached.append("simulated")


class BrokenResource(Resource):
    """An app-owned resource outside the app's children, whose initialization fails."""

    async def on_initialize(self) -> None:
        raise ValueError("broken resource")


class AwaitsBrokenFrontDoorApp(App[FailureConfig]):
    """A handler and a job that each await a failing resource's ``initialize()`` (spec 172 D3)."""

    broken: BrokenResource

    async def on_initialize(self) -> None:
        self.broken = BrokenResource(self.hassette, parent=self)
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="awaits_broken")
        await self.scheduler.run_in(self.awaits_broken, 60, name="awaits_broken_job")

    async def on_change(self, event: RawStateChangeEvent) -> None:
        await self.broken.initialize()

    async def awaits_broken(self) -> None:
        await self.broken.initialize()


async def run_and_count_reports(
    trigger: str, reports: list[tuple[Resource, BaseException]], sunk: list[tuple[Resource, BaseException]]
) -> None:
    async with AppTestHarness(AwaitsBrokenFrontDoorApp, config={"instance_name": "awaits_broken"}) as harness:
        hassette = harness.require_harness().hassette
        real_report = hassette.report_failure
        real_sink = hassette.failure_sink
        assert real_sink is not None

        def spy(owner: Resource, exc: BaseException, note: str | None = None) -> None:
            reports.append((owner, exc))
            real_report(owner, exc, note=note)

        def sink_spy(owner: Resource, exc: BaseException) -> None:
            sunk.append((owner, exc))
            real_sink(owner, exc)

        hassette.report_failure = spy
        hassette.failure_sink = sink_spy
        if trigger == "handler":
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        else:
            await dispatch_at_fire_time(harness, await get_job_by_name(harness, "awaits_broken_job"))
            await wait_for(lambda: len(reports) >= 2, desc="the job's failure to be absorbed")


@pytest.mark.parametrize("trigger", ["handler", "job"])
async def test_a_callback_awaiting_a_failed_front_door_reports_the_root_once(
    trigger: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The resource reports its own failure; the callback's absorption is a WARNING with no sink entry."""
    reports: list[tuple[Resource, BaseException]] = []
    sunk: list[tuple[Resource, BaseException]] = []
    with pytest.raises(ValueError, match="broken resource"):
        await run_and_count_reports(trigger, reports, sunk)

    assert [(type(owner).__name__, type(exc).__name__) for owner, exc in reports] == [
        ("BrokenResource", "ValueError"),
        ("Bus" if trigger == "handler" else "Scheduler", "ResourceFailedError"),
    ]
    # Only the root reaches the sink; the callback's absorbed wrapper doesn't.
    assert [(type(owner).__name__, type(exc).__name__) for owner, exc in sunk] == [("BrokenResource", "ValueError")]
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "broken resource" in r.getMessage()]
    assert len(errors) == 1, [r.getMessage() for r in errors]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "failed to initialize" in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert warnings[0].exc_info is None
