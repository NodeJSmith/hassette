"""AppTestHarness fails the test with the app's own exception at startup, in handlers, and at teardown (spec 169)."""

import asyncio
from typing import ClassVar
from unittest.mock import patch

import pytest
from hassette_wire import ResourceStatus
from whenever import ZonedDateTime

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.bus.error_context import BusErrorContext
from hassette.resources.service import Service
from hassette.resources.shutdown_outcome import ShutdownResult, incomplete_outcome
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.testing import AppTestHarness, HandlerError, HassetteHarness, wait_for
from hassette.testing._harness_support import Timeouts
from hassette.testing._time_control import FREEZE_TIME_LOCK

TEARDOWN_MESSAGE = "errors during AppTestHarness teardown"


class FailConfig(AppConfig):
    pass


@pytest.fixture(autouse=True)
def clear_seen() -> None:
    """The apps below record error-handler contexts on the class; each test starts with none."""
    ErrorHandlerApp.seen.clear()
    BusPredicateFailApp.seen.clear()
    JobFailApp.seen.clear()


class HandlerFailApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="failing")

    async def on_change(self) -> None:
        raise ValueError("handler boom")


async def test_direct_handler_failure_raises_at_the_simulate_call() -> None:
    """A listener that raises fails the simulate call that ran it, noted with the listener (#1329)."""
    async with AppTestHarness(HandlerFailApp, config={"instance_name": "handler_fail"}) as harness:
        with pytest.raises(HandlerError) as info:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")

    (exc,) = info.value.exceptions
    assert isinstance(exc, ValueError)
    assert len(exc.__notes__) == 1
    assert exc.__notes__[0].startswith("handler: ")
    assert "on_change" in exc.__notes__[0]


async def test_handler_failure_is_raised_once() -> None:
    """A reported failure is cleared once raised, so the next call and the exit don't raise it again."""
    async with AppTestHarness(HandlerFailApp, config={"instance_name": "handler_fail"}) as harness:
        with pytest.raises(HandlerError):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        await harness.drain_task_bucket()  # raises if the failure were still collected
    # Reaching here means the exit raised nothing either.


class ErrorHandlerApp(App[FailConfig]):
    seen: ClassVar[list[BusErrorContext]] = []

    async def on_initialize(self) -> None:
        await self.bus.on_state_change(
            "sensor.test", handler=self.on_change, name="with_error_handler", on_error=self.on_error
        )

    async def on_change(self) -> None:
        raise ValueError("handler boom")

    async def on_error(self, ctx: BusErrorContext) -> None:
        self.seen.append(ctx)
        raise RuntimeError("error handler boom")


async def test_error_handler_runs_and_the_original_still_fails() -> None:
    """The error handler runs, the original still fails the test, and the handler's own failure follows it (D4)."""
    async with AppTestHarness(ErrorHandlerApp, config={"instance_name": "error_handler"}) as harness:
        with pytest.raises(HandlerError) as info:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")

    assert [type(exc) for exc in info.value.exceptions] == [ValueError, RuntimeError]
    assert info.value.exceptions[1].__notes__[0].startswith("error handler: ")
    assert len(ErrorHandlerApp.seen) == 1
    assert isinstance(ErrorHandlerApp.seen[0].exception, ValueError)


class BusPredicateFailApp(App[FailConfig]):
    seen: ClassVar[list[BusErrorContext]] = []

    async def on_initialize(self) -> None:
        await self.bus.on_state_change(
            "sensor.test", handler=self.on_change, name="bad_predicate", where=self.bad, on_error=self.on_error
        )

    def bad(self, event: object) -> bool:
        raise KeyError("predicate boom")

    async def on_change(self) -> None:
        pass

    async def on_error(self, ctx: BusErrorContext) -> None:
        self.seen.append(ctx)


async def test_bus_predicate_failure_raises_and_runs_its_error_handler() -> None:
    """A raising bus predicate fails the call, and the error handler production would spawn really runs."""
    async with AppTestHarness(BusPredicateFailApp, config={"instance_name": "bus_predicate"}) as harness:
        with pytest.raises(HandlerError) as info:
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")
        # The predicate's error handler runs in the bus service's bucket, which the drain doesn't wait for.
        await wait_for(lambda: len(BusPredicateFailApp.seen) == 1, desc="predicate error handler ran")

    (exc,) = info.value.exceptions
    assert isinstance(exc, KeyError)
    assert exc.__notes__[0].startswith("predicate: ")
    assert len(BusPredicateFailApp.seen) == 1


class JobFailApp(App[FailConfig]):
    seen: ClassVar[list[SchedulerErrorContext]] = []

    async def on_initialize(self) -> None:
        await self.scheduler.run_daily(self.job, at="07:00", name="failing_job", on_error=self.on_error)

    async def job(self) -> None:
        raise ValueError("job boom")

    async def on_error(self, ctx: SchedulerErrorContext) -> None:
        self.seen.append(ctx)


async def due_time(harness: AppTestHarness, name: str) -> ZonedDateTime:
    scheduler_service = harness.require_harness().hassette._scheduler_service
    assert scheduler_service is not None
    jobs = await scheduler_service._job_queue.get_all()
    job = next(j for j in jobs if j.name == name)
    assert job.next_run is not None
    return job.next_run


async def test_job_failure_raises_from_trigger_due_jobs() -> None:
    """A job that raises fails trigger_due_jobs after it runs, noted with the job name; its error handler runs."""
    async with AppTestHarness(JobFailApp, config={"instance_name": "job_fail"}) as harness:
        harness.freeze_time((await due_time(harness, "failing_job")).add(seconds=1))
        with pytest.raises(HandlerError) as info:
            await harness.trigger_due_jobs()

    (exc,) = info.value.exceptions
    assert isinstance(exc, ValueError)
    assert exc.__notes__ == ["job: failing_job"]
    assert len(JobFailApp.seen) == 1


class JobPredicateFailApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        await self.scheduler.run_daily(self.job, at="07:00", name="guarded_job", where=self.bad)

    def bad(self) -> bool:
        raise KeyError("job predicate boom")

    async def job(self) -> None:
        pass


async def test_job_predicate_failure_raises_from_trigger_due_jobs() -> None:
    """A raising job predicate fails trigger_due_jobs, noted with the job name."""
    async with AppTestHarness(JobPredicateFailApp, config={"instance_name": "job_predicate"}) as harness:
        harness.freeze_time((await due_time(harness, "guarded_job")).add(seconds=1))
        with pytest.raises(HandlerError) as info:
            await harness.trigger_due_jobs()

    (exc,) = info.value.exceptions
    assert isinstance(exc, KeyError)
    assert exc.__notes__ == ["predicate: guarded_job"]


class LateTaskApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        self.task_bucket.spawn(self.fail_soon(), name="late_task")

    async def fail_soon(self) -> None:
        await asyncio.sleep(0.01)
        raise ValueError("late boom")


async def test_failure_outside_any_harness_call_fails_the_clean_exit() -> None:
    """A failure no harness call raised fails the test at exit, nested as one HandlerError (D3, D8)."""
    with pytest.raises(ExceptionGroup) as info:
        async with AppTestHarness(LateTaskApp, config={"instance_name": "late_task"}):
            pass

    assert info.value.message == TEARDOWN_MESSAGE
    (nested,) = info.value.exceptions
    assert type(nested) is HandlerError
    (exc,) = nested.exceptions
    assert isinstance(exc, ValueError)
    assert exc.__notes__ == ["task: late_task"]


class FailInHandlerApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="fails_test")

    async def on_change(self) -> None:
        pytest.fail("handler called pytest.fail")


async def test_pytest_fail_in_a_handler_is_raised_directly() -> None:
    """A non-Exception failure can't join a group, so it reaches the test as is (D1)."""
    async with AppTestHarness(FailInHandlerApp, config={"instance_name": "fail_in_handler"}) as harness:
        with pytest.raises(pytest.fail.Exception, match=r"handler called pytest\.fail"):
            await harness.simulate_state_change("sensor.test", old_value="off", new_value="on")


class OwnedService(Service):
    required = False

    async def serve(self) -> None:
        raise ValueError("serve boom")


class ServiceOwnerApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        self.add_child(OwnedService)


async def test_app_owned_service_failure_raises() -> None:
    """An app-owned service whose serve() fails reaches the test through report_service_failure (D12)."""
    async with AppTestHarness(ServiceOwnerApp, config={"instance_name": "service_owner"}) as harness:
        hassette = harness.require_harness().hassette
        await wait_for(lambda: bool(hassette.failure_reports), desc="serve() failure reported")
        with pytest.raises(HandlerError) as info:
            await harness.drain_task_bucket()

    (exc,) = info.value.exceptions
    assert isinstance(exc, ValueError)
    assert exc.__notes__[0].startswith("service: ")


class InitFailApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        raise KeyError("init boom")


async def test_startup_failure_raises_the_original_exception() -> None:
    """A failing on_initialize raises its own exception, noted with the app, not a startup timeout (#1328)."""
    with pytest.raises(KeyError) as info:
        async with AppTestHarness(InitFailApp, config={"instance_name": "init_fail"}):
            pass

    assert "AppTestHarness: init_fail_app failed during on_initialize" in info.value.__notes__


class HangingInitApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        await asyncio.Event().wait()


async def test_startup_hang_raises_timeout_naming_the_app() -> None:
    """An on_initialize that never returns raises TimeoutError naming the app, not a hang."""
    with patch.object(Timeouts, "WAIT_FOR_READY", 0.2), pytest.raises(TimeoutError, match="hanging_init_app"):
        async with AppTestHarness(HangingInitApp, config={"instance_name": "hanging"}):
            pass


class NoopApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        await self.bus.on_state_change("sensor.test", handler=self.on_change, name="noop")

    async def on_change(self) -> None:
        pass


async def test_startup_returns_once_an_app_with_children_is_running() -> None:
    """The initialization attempt the harness awaits finishes only after RUNNING, children included (D6)."""
    async with AppTestHarness(NoopApp, config={"instance_name": "child_app"}) as harness:
        assert harness.app.children
        assert harness.app.status is ResourceStatus.RUNNING


class ShutdownFailApp(App[FailConfig]):
    async def on_shutdown(self) -> None:
        raise LookupError("shutdown boom")


async def test_shutdown_failure_fails_the_clean_exit() -> None:
    """An on_shutdown that raises fails a clean exit with the original exception and the outcome (#1340)."""
    with pytest.raises(ExceptionGroup) as info:
        async with AppTestHarness(ShutdownFailApp, config={"instance_name": "shutdown_fail"}):
            pass

    assert info.value.message.startswith(f"{TEARDOWN_MESSAGE}: FAILED (")
    (exc,) = info.value.exceptions
    assert isinstance(exc, LookupError)


async def test_shutdown_failure_is_a_note_on_a_failing_body() -> None:
    """When the body raised, it stays primary and the teardown failure is attached as a note (D7)."""
    with pytest.raises(AssertionError, match="body failed") as info:
        async with AppTestHarness(ShutdownFailApp, config={"instance_name": "shutdown_fail"}):
            raise AssertionError("body failed")

    notes = info.value.__notes__
    assert any(note.startswith("AppTestHarness: app shutdown FAILED") for note in notes)
    assert any("LookupError: shutdown boom" in note for note in notes)


async def fail_close() -> None:
    raise OSError("store close boom")


async def fake_incomplete_shutdown():
    return incomplete_outcome("forced")


async def test_store_close_failure_fails_the_clean_exit() -> None:
    """App.cleanup() closing the store reports its failure; the harness doesn't close the store itself (D7)."""
    apps: list[App] = []

    async def run() -> None:
        async with AppTestHarness(NoopApp, config={"instance_name": "child_app"}) as harness:
            apps.append(harness.app)
            harness.app.store.close = fail_close  # pyright: ignore[reportAttributeAccessIssue]

    with pytest.raises(ExceptionGroup) as info:
        await run()
    store = apps[0].store
    await type(store).close(store)  # the failing close left the connection open

    assert info.value.message.startswith(f"{TEARDOWN_MESSAGE}: FAILED (")
    (exc,) = info.value.exceptions
    assert isinstance(exc, OSError)


async def test_outcome_without_a_report_raises_a_summary() -> None:
    """A non-DONE outcome with no reported exception still fails the exit, with a summary member (D9, D12)."""
    apps: list[App] = []

    async def run() -> None:
        async with AppTestHarness(NoopApp, config={"instance_name": "child_app"}) as harness:
            apps.append(harness.app)
            harness.app.shutdown = fake_incomplete_shutdown  # pyright: ignore[reportAttributeAccessIssue]

    with pytest.raises(ExceptionGroup) as info:
        await run()
    await apps[0].store.close()  # the faked shutdown never ran cleanup()

    assert info.value.message == f"{TEARDOWN_MESSAGE}: INCOMPLETE (forced)"
    (summary,) = info.value.exceptions
    assert isinstance(summary, RuntimeError)
    assert ShutdownResult.INCOMPLETE.name in str(summary)


async def test_failing_harness_stop_is_a_note_on_a_failing_body() -> None:
    """HassetteHarness.stop()'s group no longer replaces the body's exception (#1340)."""
    real_stop = HassetteHarness.stop

    async def failing_stop(self: HassetteHarness) -> None:
        await real_stop(self)
        raise ExceptionGroup("errors during harness teardown", [RuntimeError("stop boom")])

    with patch.object(HassetteHarness, "stop", failing_stop), pytest.raises(AssertionError) as info:
        async with AppTestHarness(NoopApp, config={"instance_name": "child_app"}):
            raise AssertionError("body failed")

    assert any(note.startswith("during teardown, HassetteHarness.stop()") for note in info.value.__notes__)


class LateFailApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        self.task_bucket.spawn(self.fail_soon(), name="late_fail")

    async def fail_soon(self) -> None:
        await asyncio.sleep(0.01)
        pytest.fail("late task called pytest.fail")


async def test_pytest_fail_found_at_exit_is_raised_directly_after_teardown() -> None:
    """A non-Exception failure the exit drain finds reaches the test as is, and the app still shuts down."""
    apps: list[App] = []
    with pytest.raises(pytest.fail.Exception, match=r"late task called pytest\.fail"):
        async with AppTestHarness(LateFailApp, config={"instance_name": "late_fail"}) as harness:
            apps.append(harness.app)

    assert apps[0].status is ResourceStatus.STOPPED


class SlowTaskApp(App[FailConfig]):
    async def on_initialize(self) -> None:
        self.task_bucket.spawn(asyncio.sleep(30), name="slow_task")


async def test_cancelled_exit_drain_still_tears_down() -> None:
    """Cancelling the test while the exit drain waits still shuts the app down and releases the frozen clock."""
    exit_drain_started = asyncio.Event()
    real_drain = AppTestHarness.drain_task_bucket
    apps: list[App] = []

    async def signalling_drain(self: AppTestHarness, *, timeout: float = 2.0) -> None:
        exit_drain_started.set()
        await real_drain(self, timeout=timeout)

    async def run() -> None:
        async with AppTestHarness(SlowTaskApp, config={"instance_name": "slow_task"}) as harness:
            apps.append(harness.app)
            harness.freeze_time(ZonedDateTime(2026, 1, 1, 12, tz="UTC"))

    with patch.object(AppTestHarness, "drain_task_bucket", signalling_drain):
        task = asyncio.create_task(run())
        await asyncio.wait_for(exit_drain_started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert apps[0].status is ResourceStatus.STOPPED
    assert not FREEZE_TIME_LOCK.locked()
