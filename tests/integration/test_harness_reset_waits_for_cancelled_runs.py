"""``HassetteHarness.reset()`` cancels running error handlers and waits for cancelled runs to unwind.

Removal cancels an in-flight run without waiting for it, and never cancels an error handler's task, so
``reset()`` does the waiting and the cancelling: neither a run's cleanup nor an error handler may leak into the
next test of a shared harness.
"""

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest

from hassette.scheduler import SchedulerErrorContext
from hassette.testing import wait_for
from hassette.testing.exceptions import DrainTimeout
from tests.support.cancel_probe import CancelProbe, UnwindProbe
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from hassette.config.config import HassetteConfig
    from hassette.testing import HassetteHarness


@pytest.fixture
async def harness(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]", test_config: "HassetteConfig"
) -> "AsyncIterator[HassetteHarness]":
    """A running harness with no apps."""
    async with hassette_harness(test_config) as running:
        yield running


def make_error_context() -> SchedulerErrorContext:
    return SchedulerErrorContext(
        exception=ValueError("job failed"),
        traceback="",
        execution_id=None,
        job_name="failing_job",
        job_group=None,
        args=(),
        kwargs={},
    )


def error_handler_running(probe: CancelProbe) -> "Callable[[SchedulerErrorContext], Awaitable[None]]":
    """Return an error handler that runs ``probe`` until it is cancelled."""

    async def handler(_ctx: SchedulerErrorContext) -> None:
        await probe.run_until_cancelled()

    return handler


async def test_reset_returns_only_after_a_cancelled_job_run_unwinds(harness: "HassetteHarness") -> None:
    probe = UnwindProbe()

    job = harness.scheduler.run_in(probe.run_until_cancelled, 3600, name="reset_unwind_job", mode="single")
    service = harness.scheduler_service
    service._job_queue.remove_job(job)
    assert job.next_run is not None
    harness._require_manual_clock().set(job.next_run.add(seconds=1))
    dispatch = asyncio.create_task(service.dispatch_and_log(job))
    await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    reset = asyncio.create_task(harness.reset())
    # reset() has cancelled the run and is now waiting on its cleanup, which the gate holds open.
    await wait_for(lambda: job.guard.released, timeout=HANG_GUARD_TIMEOUT_SECONDS, desc="job released")
    assert not probe.cleanup_ran.is_set()
    assert not reset.done()

    probe.cleanup_gate.set()
    await asyncio.wait_for(reset, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert probe.cleanup_ran.is_set()
    await asyncio.wait_for(dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def test_reset_cancels_a_running_error_handler(harness: "HassetteHarness") -> None:
    probe = CancelProbe()

    async def fail() -> None:
        raise ValueError("job failed")

    job = harness.scheduler.run_in(fail, 1, name="failing_job", on_error=error_handler_running(probe))
    assert job.next_run is not None
    harness._require_manual_clock().set(job.next_run)
    await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    await asyncio.wait_for(harness.reset(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert probe.cancelled.is_set()
    assert not harness.mock_executor.pending_error_handlers()


async def test_reset_cancels_an_error_handler_started_by_a_cancelled_run_unwinding(harness: "HassetteHarness") -> None:
    run_started = asyncio.Event()
    probe = CancelProbe()

    async def fail_while_unwinding() -> None:
        run_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            raise ValueError("cleanup failed")

    job = harness.scheduler.run_in(
        fail_while_unwinding, 1, name="failing_cleanup", mode="single", on_error=error_handler_running(probe)
    )
    assert job.next_run is not None
    harness._require_manual_clock().set(job.next_run)
    await asyncio.wait_for(run_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    await asyncio.wait_for(harness.reset(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    harness.mock_executor.spawn_error_handler.assert_called_once()
    assert not harness.mock_executor.pending_error_handlers()


async def test_reset_waits_for_an_error_handler_outside_the_root_bus_and_scheduler_buckets(
    harness: "HassetteHarness",
) -> None:
    probe = UnwindProbe()

    # Stands in for an app's own Bus or Scheduler bucket, which is where an app's error handlers run.
    harness.mock_executor.spawn_error_handler(
        error_handler_running(probe), make_error_context(), harness.task_bucket, name="app_error_handler"
    )
    await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    reset = asyncio.create_task(harness.reset())
    await asyncio.wait_for(probe.cleanup_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert not reset.done()

    probe.cleanup_gate.set()
    await asyncio.wait_for(reset, timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert probe.cleanup_ran.is_set()
    assert not harness.mock_executor.pending_error_handlers()


async def test_reset_does_not_interrupt_an_error_handler_already_unwinding(harness: "HassetteHarness") -> None:
    probe = UnwindProbe()

    task = harness.mock_executor.spawn_error_handler(
        error_handler_running(probe),
        make_error_context(),
        harness.scheduler.task_bucket,
        name="unwinding_error_handler",
    )
    await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    task.cancel()
    await asyncio.wait_for(probe.cleanup_started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    with pytest.raises(DrainTimeout, match="unwinding_error_handler"):
        await harness._cancel_error_handlers_and_wait(timeout=0.05)
    assert not task.done()

    probe.cleanup_gate.set()
    await asyncio.wait_for(harness.reset(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert probe.cleanup_ran.is_set()


async def test_reset_that_times_out_still_cancels_a_newly_started_error_handler(harness: "HassetteHarness") -> None:
    stuck = UnwindProbe()
    handler = CancelProbe()

    bucket = harness.scheduler.task_bucket

    async def start_handler_while_unwinding() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            harness.mock_executor.spawn_error_handler(
                error_handler_running(handler), make_error_context(), bucket, name="late_handler"
            )

    stuck_run = bucket.spawn(stuck.run_until_cancelled(), name="stuck_cleanup")
    failing_run = bucket.spawn(start_handler_while_unwinding(), name="failing_cleanup")
    await asyncio.wait_for(stuck.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    await asyncio.sleep(0)
    stuck_run.cancel()
    failing_run.cancel()

    # The message names only tasks being cancelled, so naming the handler shows it was.
    with pytest.raises(DrainTimeout, match="late_handler"):
        await harness._cancel_error_handlers_and_wait(timeout=0.05)

    stuck.cleanup_gate.set()
    await asyncio.wait_for(harness.reset(), timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def test_reset_raises_drain_timeout_naming_the_stuck_task(harness: "HassetteHarness") -> None:
    probe = UnwindProbe()
    task = harness.scheduler.task_bucket.spawn(probe.run_until_cancelled(), name="stuck_cleanup")
    await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    task.cancel()
    try:
        with pytest.raises(DrainTimeout, match="stuck_cleanup"):
            await harness._cancel_error_handlers_and_wait(timeout=0.05)
    finally:
        probe.cleanup_gate.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
