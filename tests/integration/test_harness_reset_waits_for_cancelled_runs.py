"""``HassetteHarness.reset()`` waits for the runs that removing jobs and listeners cancelled to unwind.

Removal cancels an in-flight run without waiting for it, so ``reset()`` does the waiting: a cancelled run's
cleanup must not leak into the next test of a shared harness.
"""

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest

from hassette.testing import wait_for
from hassette.testing.exceptions import DrainTimeout
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from hassette.config.config import HassetteConfig
    from hassette.testing import HassetteHarness


async def test_reset_returns_only_after_a_cancelled_job_run_unwinds(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]", test_config: "HassetteConfig"
) -> None:
    started = asyncio.Event()
    cleanup_gate = asyncio.Event()
    cleanup_ran = asyncio.Event()

    async def job_body() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await cleanup_gate.wait()
            cleanup_ran.set()
            raise

    async with hassette_harness(test_config) as harness:
        job = harness.scheduler.run_in(job_body, 3600, name="reset_unwind_job", mode="single")
        service = harness.scheduler_service
        service._job_queue.remove_job(job)
        assert job.next_run is not None
        harness._require_manual_clock().set(job.next_run.add(seconds=1))
        dispatch = asyncio.create_task(service.dispatch_and_log(job))
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        reset = asyncio.create_task(harness.reset())
        # reset() has cancelled the run and is now waiting on its cleanup, which the gate holds open.
        await wait_for(lambda: job.guard.released, timeout=HANG_GUARD_TIMEOUT_SECONDS, desc="job released")
        assert not cleanup_ran.is_set()
        assert not reset.done()

        cleanup_gate.set()
        await asyncio.wait_for(reset, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert cleanup_ran.is_set()
        await asyncio.wait_for(dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)


async def test_reset_raises_drain_timeout_naming_the_stuck_task(
    hassette_harness: "Callable[[HassetteConfig], HassetteHarness]", test_config: "HassetteConfig"
) -> None:
    async with hassette_harness(test_config) as harness:
        never = asyncio.Event()

        entered = asyncio.Event()

        async def stuck() -> None:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await never.wait()  # cancelled, but still unwinding
                raise

        task = harness.scheduler.task_bucket.spawn(stuck(), name="stuck_cleanup")
        await asyncio.wait_for(entered.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        task.cancel()
        try:
            with pytest.raises(DrainTimeout, match="stuck_cleanup"):
                await harness._wait_cancelled_runs(timeout=0.05)
        finally:
            never.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=HANG_GUARD_TIMEOUT_SECONDS)
