"""Integration tests for CommandExecutor error handler invocation paths."""

import asyncio
from unittest.mock import MagicMock

import pytest
from hassette_wire import ExecutionStatus

from hassette.bus.error_context import BusErrorContext
from hassette.commands import ExecuteJob
from hassette.core.command_executor import CommandExecutor
from hassette.scheduler.error_context import SchedulerErrorContext
from hassette.testing import wait_for
from tests.support.factories import make_mock_listener
from tests.support.helpers import settle

from .conftest import invoke_cmd, make_mock_job, pop_execution_record

WAIT_TIMEOUT = 2.0


def owned_listener(executor: CommandExecutor) -> MagicMock:
    """A mock listener whose invoker bucket is ``executor``'s real one, so the error handler it spawns runs.

    Its identity fields are strings: the executor binds them into structlog's context, which copies them, and a
    mock there would drag the real bucket into the copy.
    """
    listener = make_mock_listener()
    listener.identity.app_key = listener.app_key
    listener.identity.instance_name = "test_instance"
    listener.invoker.task_bucket = executor.task_bucket
    return listener


async def test_error_handler_runs_after_framework_log(executor: CommandExecutor) -> None:
    """Error handler is invoked after framework logging — not instead of it."""
    listener = owned_listener(executor)
    listener.invoke.side_effect = ValueError("handler error")
    listener.invoker.invoke.side_effect = ValueError("handler error")

    # dup-ignore-start: recorder-list + async error_handler boilerplate mirrors
    # tests/unit/core/test_command_executor_error_handler.py's TestBusErrorHandlerInvocation
    # (annotated there as a whole for its own Bus/Scheduler mirror). This is the
    # integration-tier variant — a real CommandExecutor + real DB via the `executor` fixture
    # above, instead of the unit tier's fully-mocked executor — so it stays a separate,
    # deliberately parallel setup rather than sharing a cross-tier helper.
    handler_called = asyncio.Event()
    received_ctx: list[BusErrorContext] = []

    async def error_handler(ctx: BusErrorContext) -> None:
        received_ctx.append(ctx)
        handler_called.set()

    # dup-ignore-end

    cmd = invoke_cmd(listener, topic="test.topic", app_level_error_handler=error_handler)

    await executor.execute(cmd)

    await asyncio.wait_for(handler_called.wait(), timeout=WAIT_TIMEOUT)

    assert len(received_ctx) == 1
    assert isinstance(received_ctx[0].exception, ValueError)
    assert received_ctx[0].topic == "test.topic"
    # Framework still recorded the error in the write queue
    record = pop_execution_record(executor)
    assert record.status is ExecutionStatus.ERROR


async def test_sync_error_handler_wraps_in_thread(executor: CommandExecutor) -> None:
    """A sync error handler is wrapped via make_async_adapter and runs without error."""
    listener = owned_listener(executor)
    listener.invoke.side_effect = RuntimeError("sync handler test")
    listener.invoker.invoke.side_effect = RuntimeError("sync handler test")

    handler_called = asyncio.Event()
    received_ctx: list[BusErrorContext] = []
    # Capture the running loop on the async test thread so the sync handler
    # can signal it via call_soon_threadsafe (thread-safe, no loop lookup needed).
    loop = asyncio.get_running_loop()

    def sync_error_handler(ctx: BusErrorContext) -> None:
        received_ctx.append(ctx)
        loop.call_soon_threadsafe(handler_called.set)

    cmd = invoke_cmd(listener, topic="test.sync", app_level_error_handler=sync_error_handler)

    await executor.execute(cmd)

    await asyncio.wait_for(handler_called.wait(), timeout=WAIT_TIMEOUT)

    assert len(received_ctx) == 1
    assert isinstance(received_ctx[0].exception, RuntimeError)


async def test_double_failure_logged_and_counted(executor: CommandExecutor) -> None:
    """When both the listener and its error handler raise, _error_handler_failures is incremented."""
    listener = owned_listener(executor)
    listener.invoke.side_effect = ValueError("original error")
    listener.invoker.invoke.side_effect = ValueError("original error")

    handler_ran = asyncio.Event()

    async def failing_error_handler(_ctx: BusErrorContext) -> None:
        handler_ran.set()
        raise RuntimeError("error handler also failed")

    cmd = invoke_cmd(listener, topic="test.double_fail", app_level_error_handler=failing_error_handler)

    await executor.execute(cmd)

    await asyncio.wait_for(handler_ran.wait(), timeout=WAIT_TIMEOUT)
    await wait_for(lambda: executor.get_error_handler_failures() >= 1, desc="error handler failure recorded")

    assert executor.get_error_handler_failures() >= 1


async def test_cancelled_error_not_routed_to_handler(executor: CommandExecutor) -> None:
    """CancelledError is re-raised and never routed to the user error handler."""
    listener = owned_listener(executor)
    listener.invoke.side_effect = asyncio.CancelledError()
    listener.invoker.invoke.side_effect = asyncio.CancelledError()

    handler_called = asyncio.Event()

    async def error_handler(_ctx: BusErrorContext) -> None:
        handler_called.set()

    cmd = invoke_cmd(listener, topic="test.cancelled", app_level_error_handler=error_handler)

    with pytest.raises(asyncio.CancelledError):
        await executor.execute(cmd)

    await settle()
    assert not handler_called.is_set(), "Error handler must not be called for CancelledError"


async def test_timeout_error_routed_to_handler(executor: CommandExecutor) -> None:
    """TimeoutError is captured and routed to the user error handler."""
    listener = owned_listener(executor)

    async def slow_handler(_event) -> None:
        await asyncio.sleep(10)

    listener.invoke = slow_handler
    listener.invoker.invoke = slow_handler

    # dup-ignore-start: recorder-list + async error_handler boilerplate — see the matching
    # comment in test_error_handler_runs_after_framework_log above.
    handler_called = asyncio.Event()
    received_ctx: list[BusErrorContext] = []

    async def error_handler(ctx: BusErrorContext) -> None:
        received_ctx.append(ctx)
        handler_called.set()

    # dup-ignore-end

    cmd = invoke_cmd(listener, effective_timeout=0.05, topic="test.timeout", app_level_error_handler=error_handler)

    await executor.execute(cmd)

    await asyncio.wait_for(handler_called.wait(), timeout=WAIT_TIMEOUT)
    assert len(received_ctx) == 1
    assert isinstance(received_ctx[0].exception, TimeoutError)

    # Write queue should have a timed_out record
    record = pop_execution_record(executor)
    assert record.status is ExecutionStatus.TIMED_OUT


async def test_error_handler_timeout_counted(executor: CommandExecutor) -> None:
    """An error handler that sleeps past its timeout is counted as an error-handler failure."""
    # Set a short timeout for testing
    executor.hassette.config.lifecycle.error_handler_timeout_seconds = 0.1

    job = make_mock_job()
    job.instance_name = "test_instance"  # a string: a mock in structlog's copied context would drag the bucket along
    job._scheduler.task_bucket = executor.task_bucket
    job_ran = asyncio.Event()

    async def slow_error_handler(_ctx: SchedulerErrorContext) -> None:
        job_ran.set()
        await asyncio.sleep(10)  # Exceeds the 0.1s timeout

    async def failing_job() -> None:
        raise ValueError("job failed")

    cmd = ExecuteJob(
        job=job,
        callable=failing_job,
        job_db_id=1,
        source_tier="app",
        effective_timeout=None,
        app_level_error_handler=slow_error_handler,
    )

    await executor.execute(cmd)

    await asyncio.wait_for(job_ran.wait(), timeout=WAIT_TIMEOUT)
    # Wait for timeout to trigger
    await asyncio.sleep(0.2)

    assert executor.get_error_handler_failures() >= 1
