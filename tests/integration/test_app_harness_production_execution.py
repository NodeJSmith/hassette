"""AppTestHarness runs production's execution, app start and app stop (spec 183)."""

import asyncio
from typing import Any

import pytest
from hassette_wire import ResourceStatus

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.events import RawStateChangeEvent
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.testing import AppTestHarness, DrainTimeout, app_harness
from hassette.testing._harness_resources import HarnessIntegrationService
from hassette.testing.config import WAIT_FOR_READY_TIMEOUT_SECONDS
from tests.support.factories import make_hassette_event

SLOW_CALLBACK_SECONDS = 0.05
"""How long each slow handler, error handler and task below awaits; the wait under test must outlast it."""


class ExecutionConfig(AppConfig):
    """Minimal config for these tests."""


class SlowErrorHandlerApp(App[ExecutionConfig]):
    """Fails in the callback named by ``fails_in``; its error handler finishes only after a real wait."""

    fails_in: str = "handler"
    handled: list[str]

    async def on_initialize(self) -> None:
        self.handled = []
        broken_where = self.raises if self.fails_in == "handler_where" else None
        self.bus.on_state_change(
            "sensor.test", handler=self.on_change, where=broken_where, name="fails", on_error=self.on_bus_error
        )
        broken_job_where = self.job_raises if self.fails_in == "job_where" else None
        self.scheduler.run_in(self.job, 60, where=broken_job_where, name="fails_job", on_error=self.on_job_error)

    def raises(self, _event: Any) -> bool:
        raise ValueError("boom")

    def job_raises(self) -> bool:
        raise ValueError("boom")

    async def on_change(self) -> None:
        raise ValueError("boom")

    async def job(self) -> None:
        raise ValueError("boom")

    async def on_bus_error(self, ctx: BusErrorContext) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.handled.append(f"{type(ctx.exception).__name__} from {ctx.topic}")

    async def on_job_error(self, ctx: SchedulerErrorContext) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.handled.append(f"{type(ctx.exception).__name__} from {ctx.job_name}")


async def run_until_the_error_handler_is_checked(fails_in: str, handled: list[str]) -> None:
    app_cls = type("SlowErrorHandlerAppIn", (SlowErrorHandlerApp,), {"fails_in": fails_in})
    async with AppTestHarness(app_cls, config={"instance_name": "slow_error_handler"}) as harness:
        if fails_in.startswith("handler"):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        else:
            await harness.advance_time(seconds=60)
        handled.extend(harness.app.handled)


@pytest.mark.parametrize("fails_in", ["handler", "handler_where", "job", "job_where"])
async def test_the_triggering_call_waits_for_a_slow_error_handler(fails_in: str) -> None:
    """``simulate_*`` and ``advance_time`` return only once a failed callback's error handler has finished (D2)."""
    handled: list[str] = []
    with pytest.raises(ValueError, match="boom"):
        await run_until_the_error_handler_is_checked(fails_in, handled)

    source = "fails_job" if fails_in.startswith("job") else "hass.event.state_changed"
    assert len(handled) == 1
    assert handled[0].startswith(f"ValueError from {source}")


class ErrorHandlerStartsWorkApp(App[ExecutionConfig]):
    """Its error handler sends an event and starts a task; both need the drain's second look."""

    done: list[str]

    async def on_initialize(self) -> None:
        self.done = []
        self.bus.on_state_change("sensor.test", handler=self.fails, name="fails", on_error=self.on_error)
        self.bus.on(topic="test.follow_up", handler=self.on_follow_up, name="follow_up")

    async def fails(self) -> None:
        raise ValueError("boom")

    async def on_error(self, ctx: BusErrorContext) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        await self.hassette.send_event(make_hassette_event(topic="test.follow_up"))
        self.task_bucket.spawn(self.background(), name="background")

    async def on_follow_up(self) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.done.append("event")

    async def background(self) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.done.append("task")


async def run_an_error_handler_that_starts_work(done: list[str]) -> None:
    async with AppTestHarness(ErrorHandlerStartsWorkApp, config={"instance_name": "starts_work"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        done.extend(harness.app.done)


async def test_the_drain_waits_for_the_work_an_error_handler_starts() -> None:
    """An event the error handler sends and a task it spawns have both finished when the drain returns (D2)."""
    done: list[str] = []
    with pytest.raises(ValueError, match="boom"):
        await run_an_error_handler_that_starts_work(done)

    assert sorted(done) == ["event", "task"]


class HungErrorHandlerApp(App[ExecutionConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.test", handler=self.fails, name="fails", on_error=self.on_error)

    async def fails(self) -> None:
        raise ValueError("boom")

    async def on_error(self, ctx: BusErrorContext) -> None:
        await asyncio.Event().wait()


async def drain_past_a_hung_error_handler() -> None:
    async with AppTestHarness(HungErrorHandlerApp, config={"instance_name": "hung_error_handler"}) as harness:
        with pytest.raises(DrainTimeout, match="executor:bus_error_handler"):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on", timeout=0.2)


async def test_a_drain_timeout_names_the_error_handler_still_running() -> None:
    with pytest.raises(ValueError, match="boom"):
        await drain_past_a_hung_error_handler()


async def run_an_error_handler_past_its_limit(collected: list[BaseException]) -> None:
    async with AppTestHarness(HungErrorHandlerApp, config={"instance_name": "hung_error_handler"}) as harness:
        harness.require_harness().hassette.config.lifecycle.error_handler_timeout_seconds = 0.05
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        collected.extend(harness.app_failures())


async def test_an_error_handler_past_its_limit_is_an_app_failure() -> None:
    """Production's error-handler timeout applies, and hitting it is reported as the app's failure (D2)."""
    collected: list[BaseException] = []
    with pytest.raises(ValueError, match="boom"):
        await run_an_error_handler_past_its_limit(collected)

    assert [type(exc) for exc in collected] == [ValueError, TimeoutError]


class PytestFailApp(App[ExecutionConfig]):
    """Calls ``pytest.fail()`` in the callback named by ``fails_in``."""

    fails_in: str = "handler"

    async def on_initialize(self) -> None:
        self.bus.on_state_change("sensor.test", handler=self.on_change, name="fails", on_error=self.on_error)
        self.scheduler.run_in(self.job, 60, name="fails_job")

    async def on_change(self) -> None:
        if self.fails_in == "handler":
            pytest.fail("said fail")
        raise ValueError("boom")

    async def on_error(self, ctx: BusErrorContext) -> None:
        pytest.fail("said fail")

    async def job(self) -> None:
        pytest.fail("said fail")


async def collect_failures_at_the_drain(fails_in: str, collected: list[BaseException]) -> None:
    app_cls = type("PytestFailAppIn", (PytestFailApp,), {"fails_in": fails_in})
    async with AppTestHarness(app_cls, config={"instance_name": "pytest_fail"}) as harness:
        if fails_in == "job":
            await harness.advance_time(seconds=60)
        else:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        collected.extend(harness.app_failures())


@pytest.mark.parametrize("fails_in", ["handler", "job", "error_handler"])
async def test_pytest_fail_is_an_app_failure_once_the_drain_returns(fails_in: str) -> None:
    """``pytest.fail()`` is collected when it happens, not when a task is garbage-collected (D3)."""
    collected: list[BaseException] = []
    with pytest.raises(pytest.fail.Exception, match="said fail"):
        await collect_failures_at_the_drain(fails_in, collected)

    assert [str(exc) for exc in collected if isinstance(exc, pytest.fail.Exception)] == ["said fail"]


class StatusWatcherApp(App[ExecutionConfig]):
    """Records its own RUNNING events and how often it was stopped."""

    running_events: int
    stops: int

    async def on_initialize(self) -> None:
        self.running_events = 0
        self.stops = 0
        self.bus.on_app_running(handler=self.on_running, app_key=self.app_key, name="running")

    async def on_running(self) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.running_events += 1

    async def on_shutdown(self) -> None:
        self.stops += 1


async def test_the_app_is_registered_and_its_running_handler_has_finished_at_entry() -> None:
    """Production's start registers the app and sends its RUNNING event; entry waits for the handler (D4, D8)."""
    async with AppTestHarness(StatusWatcherApp, config={"instance_name": "watcher"}) as harness:
        assert harness.app.running_events == 1
        registry = harness.require_harness().app_handler.registry
        assert registry.get(harness.app.app_key, "watcher") is harness.app
        assert registry.get_status(harness.app.app_key, "watcher") is ResourceStatus.RUNNING


async def test_the_app_is_stopped_once_through_productions_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The root's shutdown stops the registered app (D5)."""
    async with AppTestHarness(StatusWatcherApp, config={"instance_name": "watcher"}) as harness:
        app = harness.app
        app_handler = harness.require_harness().app_handler
        stopped_by_lifecycle: list[App[Any]] = []
        real_shutdown_instance = app_handler.lifecycle.shutdown_instance

        async def spy(inst: App[Any], **kwargs: Any) -> Any:
            stopped_by_lifecycle.append(inst)
            return await real_shutdown_instance(inst, **kwargs)

        monkeypatch.setattr(app_handler.lifecycle, "shutdown_instance", spy)

    assert stopped_by_lifecycle == [app]
    assert app.stops == 1
    assert app_handler.registry.get(app.app_key, "watcher") is None


class StoppingHandlerFailsApp(App[ExecutionConfig]):
    """Its STOPPING handler raises; ``on_shutdown`` holds the stop open until that handler has run."""

    stopping_seen: asyncio.Event

    async def on_initialize(self) -> None:
        self.stopping_seen = asyncio.Event()
        self.bus.on_app_stopping(handler=self.on_stopping, app_key=self.app_key, name="stopping")

    async def on_stopping(self) -> None:
        self.stopping_seen.set()
        raise ValueError("stopping handler failed")

    async def on_shutdown(self) -> None:
        await self.stopping_seen.wait()


async def test_a_stopping_handler_that_raises_at_exit_fails_the_test() -> None:
    """The app gets its own STOPPING event as the block exits, and its handler's failure is raised (D5)."""
    with pytest.raises(ValueError, match="stopping handler failed"):
        async with AppTestHarness(StoppingHandlerFailsApp, config={"instance_name": "stopping_fails"}):
            pass


class HungRunningHandlerApp(App[ExecutionConfig]):
    """Its RUNNING handler waits for something only the test supplies."""

    release: asyncio.Event
    finished: bool

    async def on_initialize(self) -> None:
        self.release = asyncio.Event()
        self.finished = False
        self.bus.on_app_running(handler=self.on_running, app_key=self.app_key, name="running")

    async def on_running(self) -> None:
        await self.release.wait()
        self.finished = True


async def test_entry_continues_when_a_startup_handler_waits_on_the_test(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Entry's wait is bounded: it warns, and the test body still runs and can release the handler (D8)."""
    monkeypatch.setattr(app_harness, "STARTUP_HANDLER_WAIT_SECONDS", 0.1)
    async with AppTestHarness(HungRunningHandlerApp, config={"instance_name": "hung_running"}) as harness:
        assert not harness.app.finished
        assert "startup handlers were still running" in caplog.text
        harness.app.release.set()
        await harness.drain_task_bucket()
        assert harness.app.finished


class FailingRunningHandlerApp(App[ExecutionConfig]):
    """Its RUNNING handler fails, and the error handler finishes only after a real wait."""

    handled: bool

    async def on_initialize(self) -> None:
        self.handled = False
        self.bus.on_app_running(
            handler=self.on_running, app_key=self.app_key, name="running", on_error=self.on_running_error
        )

    async def on_running(self) -> None:
        raise ValueError("boom")

    async def on_running_error(self, ctx: BusErrorContext) -> None:
        await asyncio.sleep(SLOW_CALLBACK_SECONDS)
        self.handled = True


async def read_handled_at_entry(handled: list[bool]) -> None:
    async with AppTestHarness(FailingRunningHandlerApp, config={"instance_name": "failing_running"}) as harness:
        handled.append(harness.app.handled)


async def test_entry_waits_for_a_failed_startup_handlers_error_handler() -> None:
    """A startup handler's error handler has finished by the test's first line (D8)."""
    handled: list[bool] = []
    with pytest.raises(ValueError, match="boom"):
        await read_handled_at_entry(handled)

    assert handled == [True]


class EndlessTaskApp(App[ExecutionConfig]):
    async def on_initialize(self) -> None:
        self.task_bucket.spawn(asyncio.sleep(3600), name="endless")


async def test_entry_does_not_wait_for_the_apps_own_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app may start a task that never ends, so entry waits only for handlers (D8)."""
    monkeypatch.setattr(app_harness, "STARTUP_HANDLER_WAIT_SECONDS", 60.0)
    async with asyncio.timeout(30), AppTestHarness(EndlessTaskApp, config={"instance_name": "endless"}):
        pass


async def test_the_startup_timeout_is_the_harness_limit_not_productions() -> None:
    """Production's timeout code runs with the harness's shorter limit (D6)."""
    async with AppTestHarness(StatusWatcherApp, config={"instance_name": "watcher"}) as harness:
        lifecycle = harness.require_harness().app_handler.lifecycle
        assert lifecycle.startup_timeout == WAIT_FOR_READY_TIMEOUT_SECONDS


class DeclaresEntityApp(App[ExecutionConfig]):
    stops: int = 0

    async def on_initialize(self) -> None:
        self.integration.add_sensor("temperature", name="Temperature")

    async def on_shutdown(self) -> None:
        type(self).stops += 1


async def test_a_failed_declaration_commit_fails_entry_and_runs_the_shutdown_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As in production, an app whose declared entities can't be committed fails to start and is stopped (D4)."""

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(HarnessIntegrationService, "persist_instance_set", refuse)
    monkeypatch.setattr(DeclaresEntityApp, "stops", 0)

    with pytest.raises(OSError, match="disk full") as exc_info:
        async with AppTestHarness(DeclaresEntityApp, config={"instance_name": "declares"}):
            pytest.fail("entry should have failed")

    assert any("DeclaresEntityApp" in note for note in exc_info.value.__notes__)
    assert DeclaresEntityApp.stops == 1


class FailsToInitializeApp(App[ExecutionConfig]):
    stops: int = 0

    async def on_initialize(self) -> None:
        raise ValueError("boom")

    async def on_shutdown(self) -> None:
        type(self).stops += 1


async def test_a_failed_on_initialize_skips_the_shutdown_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in production, an app that never finished initializing doesn't run its own shutdown hooks (D4)."""
    monkeypatch.setattr(FailsToInitializeApp, "stops", 0)

    with pytest.raises(ValueError, match="boom"):
        async with AppTestHarness(FailsToInitializeApp, config={"instance_name": "fails_to_initialize"}):
            pytest.fail("entry should have failed")

    assert FailsToInitializeApp.stops == 0


class ShortTimeoutApp(App[ExecutionConfig]):
    errors: list[type[BaseException]]
    finished: bool

    async def on_initialize(self) -> None:
        self.errors = []
        self.finished = False
        self.bus.on_state_change(
            "sensor.test", handler=self.on_change, name="slow", timeout=0.05, on_error=self.on_error
        )

    async def on_change(self, event: RawStateChangeEvent) -> None:
        await asyncio.Event().wait()
        self.finished = True

    async def on_error(self, ctx: BusErrorContext) -> None:
        self.errors.append(type(ctx.exception))


async def test_a_handler_timeout_applies_and_does_not_fail_the_test() -> None:
    """A handler past its ``timeout=`` is cancelled and its error handler runs; the block exits cleanly (D7)."""
    async with AppTestHarness(ShortTimeoutApp, config={"instance_name": "short_timeout"}) as harness:
        await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        assert harness.app.errors == [TimeoutError]
        assert not harness.app.finished

    assert harness.app_failures() == []


class ShortJobTimeoutApp(App[ExecutionConfig]):
    errors: list[type[BaseException]]
    finished: bool

    async def on_initialize(self) -> None:
        self.errors = []
        self.finished = False
        self.scheduler.run_in(self.job, 60, name="slow_job", timeout=0.05, on_error=self.on_job_error)

    async def job(self) -> None:
        await asyncio.Event().wait()
        self.finished = True

    async def on_job_error(self, ctx: SchedulerErrorContext) -> None:
        self.errors.append(type(ctx.exception))


async def test_a_job_timeout_applies_and_does_not_fail_the_test() -> None:
    """A job past its ``timeout=`` is cancelled and its error handler runs; the block exits cleanly (D7)."""
    async with AppTestHarness(ShortJobTimeoutApp, config={"instance_name": "short_job_timeout"}) as harness:
        await harness.advance_time(seconds=60)
        assert harness.app.errors == [TimeoutError]
        assert not harness.app.finished

    assert harness.app_failures() == []
