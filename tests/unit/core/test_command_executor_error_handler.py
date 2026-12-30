"""Tests for CommandExecutor error handler invocation path."""

# house-lint: ignore-file[HSL104] - the Scheduler class repeats the Bus class's test shapes by design

import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.bus.error_context import BusErrorContext
from hassette.pipeline_counters import PipelineCounter
from hassette.scheduler.error_context import SchedulerErrorContext
from tests.support.factories import make_invoke_handler_cmd
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

from .conftest import drain_spawned_tasks, make_execute_job_cmd, make_executor, make_mock_cmd_listener

pytestmark = pytest.mark.usefixtures("patch_command_executor_repository")


async def errors_seen_by_listener_handler(side_effect: Any) -> list[BusErrorContext]:
    """Run one listener handler with a per-registration error handler; return the contexts it received."""
    executor = make_executor()
    received: list[BusErrorContext] = []

    async def error_handler(ctx: BusErrorContext) -> None:
        received.append(ctx)

    listener = make_mock_cmd_listener(side_effect=side_effect, error_handler=error_handler)
    await executor.execute_handler(make_invoke_handler_cmd(listener=listener))
    await drain_spawned_tasks(executor)
    return received


async def errors_seen_by_job_handler(side_effect: Any) -> list[SchedulerErrorContext]:
    """Run one job with a per-job error handler; return the contexts it received."""
    executor = make_executor()
    received: list[SchedulerErrorContext] = []

    async def error_handler(ctx: SchedulerErrorContext) -> None:
        received.append(ctx)

    cmd = make_execute_job_cmd(side_effect=side_effect, job_error_handler=error_handler)
    await executor.execute_job(cmd)
    await drain_spawned_tasks(executor)
    return received


async def test_draining_ignores_a_task_left_behind_by_an_earlier_test() -> None:
    """The session loop is shared, so an earlier test's stuck task must not block this file's tests."""
    leftover = asyncio.create_task(asyncio.Event().wait())
    try:
        received = await asyncio.wait_for(
            errors_seen_by_listener_handler(RuntimeError("boom")), timeout=HANG_GUARD_TIMEOUT_SECONDS
        )
    finally:
        leftover.cancel()

    assert len(received) == 1


class TestBusErrorHandlerInvocation:
    async def test_error_handler_invoked_on_exception(self) -> None:
        """When handler raises, error handler is called with a BusErrorContext."""
        received_ctx = await errors_seen_by_listener_handler(RuntimeError("boom"))

        assert len(received_ctx) == 1
        ctx = received_ctx[0]
        assert isinstance(ctx.exception, RuntimeError)
        assert "boom" in str(ctx.exception)

    async def test_error_handler_receives_correct_context(self) -> None:
        """BusErrorContext fields are correctly populated from cmd and result."""
        executor = make_executor()
        received_ctx: list[BusErrorContext] = []

        async def error_handler(ctx: BusErrorContext) -> None:
            received_ctx.append(ctx)

        listener = make_mock_cmd_listener(error_handler=error_handler)
        exc = ValueError("ctx test")
        listener.invoker.invoke = AsyncMock(side_effect=exc)
        event = MagicMock()
        cmd = make_invoke_handler_cmd(listener=listener)
        cmd.event = event
        cmd.topic = "hass.state_changed"

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert len(received_ctx) == 1
        ctx = received_ctx[0]
        assert ctx.exception is exc
        assert isinstance(ctx.traceback, str)
        assert "ValueError" in ctx.traceback
        assert ctx.topic == "hass.state_changed"
        assert ctx.listener_name == repr(listener)
        assert ctx.event is event

    async def test_error_handler_not_invoked_on_success(self) -> None:
        """No error handler call when handler completes successfully."""
        assert await errors_seen_by_listener_handler(None) == []

    async def test_error_handler_not_invoked_on_cancelled(self) -> None:
        """CancelledError does not invoke the error handler (re-raised from _execute)."""
        executor = make_executor()
        called = []

        async def error_handler(ctx: BusErrorContext) -> None:
            called.append(ctx)

        listener = make_mock_cmd_listener(error_handler=error_handler)
        listener.invoker.invoke = AsyncMock(side_effect=asyncio.CancelledError)
        cmd = make_invoke_handler_cmd(listener=listener)

        with pytest.raises(asyncio.CancelledError):
            await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert called == []

    async def test_error_handler_invoked_on_timeout(self) -> None:
        """TimeoutError invokes the error handler (result.exc is populated)."""
        called = await errors_seen_by_listener_handler(TimeoutError("timed out"))

        assert len(called) == 1
        assert isinstance(called[0].exception, TimeoutError)

    async def test_per_registration_handler_wins_over_app_level(self) -> None:
        """Per-registration error_handler takes priority over app_level_error_handler."""
        executor = make_executor()
        per_reg_called = []
        app_called = []

        async def per_reg_handler(ctx: BusErrorContext) -> None:
            per_reg_called.append(ctx)

        async def app_handler(ctx: BusErrorContext) -> None:
            app_called.append(ctx)

        listener = make_mock_cmd_listener(error_handler=per_reg_handler)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("oops"))
        cmd = make_invoke_handler_cmd(listener=listener, app_level_error_handler=app_handler)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert len(per_reg_called) == 1
        assert app_called == []

    async def test_app_level_handler_used_when_no_per_registration(self) -> None:
        """App-level error handler is used when listener has no per-registration handler."""
        executor = make_executor()
        app_called = []

        async def app_handler(ctx: BusErrorContext) -> None:
            app_called.append(ctx)

        listener = make_mock_cmd_listener(error_handler=None)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("app level"))
        cmd = make_invoke_handler_cmd(listener=listener, app_level_error_handler=app_handler)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert len(app_called) == 1

    async def test_no_handler_existing_behavior_unchanged(self) -> None:
        """When no error handler is set, execution proceeds normally without error."""
        executor = make_executor()
        listener = make_mock_cmd_listener(error_handler=None)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("unhandled"))
        cmd = make_invoke_handler_cmd(listener=listener, app_level_error_handler=None)

        # Should not raise
        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        # No tasks spawned
        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 0

    async def test_error_handler_failure_reported_with_owner(self) -> None:
        """An error handler that raises is reported with the listener's owner, never propagated."""
        executor = make_executor()
        handler_exc = ValueError("handler is broken")

        async def bad_handler(_ctx: BusErrorContext) -> None:
            raise handler_exc

        listener = make_mock_cmd_listener(error_handler=bad_handler)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("original"))
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 1
        report = cast("MagicMock", executor.hassette.report_failure)
        last = report.call_args_list[-1]
        assert last.args == (listener.invoker.task_bucket.parent, handler_exc)
        assert "raised by an error handler" in last.kwargs["note"]

    async def test_error_handler_failure_increments_counter(self) -> None:
        """ERROR_HANDLER_HANDLER_RAISED is incremented each time a handler fails."""
        executor = make_executor()

        async def bad_handler(_ctx: BusErrorContext) -> None:
            raise RuntimeError("fail")

        for _ in range(3):
            listener = make_mock_cmd_listener(error_handler=bad_handler)
            listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("original"))
            cmd = make_invoke_handler_cmd(listener=listener)
            await executor.execute_handler(cmd)

        await drain_spawned_tasks(executor)
        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 3

    async def test_error_handler_timeout_logs_warning(self) -> None:
        """When error handler times out, ERROR_HANDLER_HANDLER_RAISED is incremented."""
        executor = make_executor()
        executor.hassette.config.lifecycle.error_handler_timeout_seconds = 0.01

        async def slow_handler(_ctx: BusErrorContext) -> None:
            await asyncio.sleep(10)  # will be cancelled by timeout

        listener = make_mock_cmd_listener(error_handler=slow_handler)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("original"))
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 1

    async def test_error_handler_runs_in_owner_bucket(self) -> None:
        """The error handler is spawned in the failed handler's owner's bucket, not the executor's (D2)."""
        executor = make_executor()

        async def error_handler(ctx: BusErrorContext) -> None:
            pass

        listener = make_mock_cmd_listener(error_handler=error_handler)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("original"))
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        owner_spawn = cast("MagicMock", listener.invoker.task_bucket.spawn)
        assert [c.kwargs["name"] for c in owner_spawn.call_args_list] == ["executor:bus_error_handler:error_handler"]
        assert executor._spawned_tasks == []  # pyright: ignore[reportAttributeAccessIssue]  # set by make_executor()

    async def test_error_handler_skipped_once_owner_stopped(self) -> None:
        """After the owner's shutdown stage, the error handler isn't spawned; the failure is still reported."""
        executor = make_executor()
        called: list[BusErrorContext] = []

        async def error_handler(ctx: BusErrorContext) -> None:
            called.append(ctx)

        listener = make_mock_cmd_listener(error_handler=error_handler)
        listener.invoker.task_bucket.shutdown_stage_finished = True
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("late"))
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        cast("MagicMock", listener.invoker.task_bucket.spawn).assert_not_called()
        assert called == []
        cast("MagicMock", executor.hassette.report_failure).assert_called_once()

    async def test_handler_failure_reported_and_custom_handler_still_runs(self) -> None:
        """The handler failure is reported with the listener's owner; the custom handler runs after, not instead."""
        executor = make_executor()
        error_handler_called = []

        async def error_handler(ctx: BusErrorContext) -> None:
            error_handler_called.append(ctx)

        listener = make_mock_cmd_listener(error_handler=error_handler)
        exc = RuntimeError("test")
        listener.invoker.invoke = AsyncMock(side_effect=exc)
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        report = cast("MagicMock", executor.hassette.report_failure)
        report.assert_called_once()
        assert report.call_args.args == (listener.invoker.task_bucket.parent, exc)
        assert "in handler Listener<test>" in report.call_args.kwargs["note"]
        assert len(error_handler_called) == 1

    async def test_error_handler_failures_are_counted(self) -> None:
        """A failing error handler counts under ERROR_HANDLER_HANDLER_RAISED."""
        executor = make_executor()
        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 0

        async def bad_handler(_ctx: BusErrorContext) -> None:
            raise RuntimeError("oops")

        listener = make_mock_cmd_listener(error_handler=bad_handler)
        listener.invoker.invoke = AsyncMock(side_effect=RuntimeError("original"))
        cmd = make_invoke_handler_cmd(listener=listener)

        await executor.execute_handler(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 1


class TestSchedulerErrorHandlerInvocation:
    async def test_error_handler_invoked_on_exception(self) -> None:
        """When job raises, error handler is called with a SchedulerErrorContext."""
        received_ctx = await errors_seen_by_job_handler(RuntimeError("job boom"))

        assert len(received_ctx) == 1
        ctx = received_ctx[0]
        assert isinstance(ctx.exception, RuntimeError)

    async def test_error_handler_receives_correct_context(self) -> None:
        """SchedulerErrorContext fields are correctly populated from cmd and result."""
        executor = make_executor()
        received_ctx: list[SchedulerErrorContext] = []

        async def error_handler(ctx: SchedulerErrorContext) -> None:
            received_ctx.append(ctx)

        exc = ValueError("sched test")
        cmd = make_execute_job_cmd(job_error_handler=error_handler)
        cmd.job.name = "my_job"
        cmd.job.group = "group_a"
        cmd.job.args = (1, 2)
        cmd.job.kwargs = {"key": "val"}
        cmd.callable = AsyncMock(side_effect=exc)

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert len(received_ctx) == 1
        ctx = received_ctx[0]
        assert ctx.exception is exc
        assert isinstance(ctx.traceback, str)
        assert "ValueError" in ctx.traceback
        assert ctx.job_name == "my_job"
        assert ctx.job_group == "group_a"
        assert ctx.args == (1, 2)
        assert ctx.kwargs == {"key": "val"}

    async def test_error_handler_not_invoked_on_success(self) -> None:
        """No error handler call when job succeeds."""
        assert await errors_seen_by_job_handler(None) == []

    async def test_per_registration_handler_wins_over_app_level(self) -> None:
        """Per-job error_handler takes priority over app_level_error_handler."""
        executor = make_executor()
        per_reg_called = []
        app_called = []

        async def per_reg(ctx: SchedulerErrorContext) -> None:
            per_reg_called.append(ctx)

        async def app_handler(ctx: SchedulerErrorContext) -> None:
            app_called.append(ctx)

        cmd = make_execute_job_cmd(job_error_handler=per_reg, app_level_error_handler=app_handler)
        cmd.callable = AsyncMock(side_effect=RuntimeError("oops"))

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert len(per_reg_called) == 1
        assert app_called == []

    async def test_app_level_handler_used_when_no_per_registration(self) -> None:
        """App-level error handler used when job has no per-registration handler."""
        executor = make_executor()
        app_called = []

        async def app_handler(ctx: SchedulerErrorContext) -> None:
            app_called.append(ctx)

        cmd = make_execute_job_cmd(job_error_handler=None, app_level_error_handler=app_handler)
        cmd.callable = AsyncMock(side_effect=RuntimeError("fail"))

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert len(app_called) == 1

    async def test_no_handler_existing_behavior_unchanged(self) -> None:
        """When no error handler set, execution proceeds normally."""
        executor = make_executor()
        cmd = make_execute_job_cmd(job_error_handler=None, app_level_error_handler=None)
        cmd.callable = AsyncMock(side_effect=RuntimeError("unhandled"))

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 0

    async def test_error_handler_failure_increments_counter(self) -> None:
        """ERROR_HANDLER_HANDLER_RAISED incremented when scheduler handler raises."""
        executor = make_executor()

        async def bad(_ctx: SchedulerErrorContext) -> None:
            raise RuntimeError("handler fail")

        cmd = make_execute_job_cmd(job_error_handler=bad)
        cmd.callable = AsyncMock(side_effect=RuntimeError("original"))

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 1

    async def test_error_handler_timeout_increments_counter(self) -> None:
        """ERROR_HANDLER_HANDLER_RAISED incremented when scheduler handler times out."""
        executor = make_executor()
        executor.hassette.config.lifecycle.error_handler_timeout_seconds = 0.01

        async def slow(_ctx: SchedulerErrorContext) -> None:
            await asyncio.sleep(10)

        cmd = make_execute_job_cmd(job_error_handler=slow)
        cmd.callable = AsyncMock(side_effect=RuntimeError("original"))

        await executor.execute_job(cmd)
        await drain_spawned_tasks(executor)

        assert executor.hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED) == 1
