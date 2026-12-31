"""Integration tests for a scheduler job replacing itself from inside its own callback.

A job re-arming under its own name via ``if_exists="replace"`` removes the very registration whose
invocation is running. That invocation must finish rather than deadlock (async callback awaiting its
own cancellation) or be cancelled mid-run (sync callback in a worker thread).
"""

import asyncio
import time

import pytest

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.testing import AppTestHarness, wait_for
from tests.support.cancel_probe import CancelProbe
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.scheduler_dispatch_helpers import dispatch_at_fire_time, get_job_by_name, start_overrun


class _SelfReplaceConfig(AppConfig):
    """Config for the self-replace app: the execution mode under test."""

    mode: str = "single"


class _SelfReplaceApp(App[_SelfReplaceConfig]):
    """One-shot hold timer that re-arms itself via ``if_exists="replace"`` on its first firing."""

    fire_count: int
    callback_finished: bool
    refired: asyncio.Event

    async def on_initialize(self) -> None:
        self.fire_count = 0
        self.callback_finished = False
        self.refired = asyncio.Event()
        await self.arm()

    async def arm(self) -> None:
        self.scheduler.run_in(self.hold, delay=10, name="hold", if_exists="replace", mode=self.app_config.mode)

    async def hold(self) -> None:
        self.fire_count += 1
        if self.fire_count == 1:
            await self.arm()
        else:
            self.refired.set()
        self.callback_finished = True


@pytest.mark.parametrize("mode", ["single", "queued", "restart", "parallel"])
async def test_job_replaces_itself_from_own_callback(mode: str) -> None:
    """``run_in(..., if_exists="replace")`` from a job's own callback re-arms it instead of hanging.

    The replace path removes the running job, whose guard tracks the very task executing the
    callback; that invocation must run to completion rather than being cancelled or awaited.
    """
    async with AppTestHarness(_SelfReplaceApp, config={"instance_name": "self_replace_app", "mode": mode}) as harness:
        app = harness.app
        scheduler_service = harness.require_harness().hassette._scheduler_service
        assert scheduler_service is not None
        original = next(j for j in app.scheduler.list_jobs() if j.name == "hold")
        assert original.next_run is not None

        count = await asyncio.wait_for(
            harness.set_time(original.next_run.add(seconds=1)), timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        assert count == 1
        assert app.callback_finished, "the self-replacing invocation must run to completion"
        replacement = next(j for j in app.scheduler.list_jobs() if j.name == "hold")
        assert replacement is not original, "the job should have been replaced by a fresh registration"
        assert original._dequeued, "the old registration should be removed"
        assert replacement in await scheduler_service.get_all_jobs(), "the replacement should be on the heap"

        assert replacement.next_run is not None
        second_count = await asyncio.wait_for(
            harness.set_time(replacement.next_run.add(seconds=1)), timeout=HANG_GUARD_TIMEOUT_SECONDS
        )
        assert second_count == 1
        assert app.refired.is_set()
        assert app.fire_count == 2, "the replacement should fire on its own schedule"


class _SyncSelfReplaceApp(App[_SelfReplaceConfig]):
    """Sync-callback variant: the callback runs in a worker thread and re-arms via ``scheduler.sync``."""

    fire_count: int
    callback_finished: bool

    async def on_initialize(self) -> None:
        self.fire_count = 0
        self.callback_finished = False
        self.scheduler.run_in(self.hold, delay=10, name="hold", if_exists="replace", mode=self.app_config.mode)

    def hold(self) -> None:
        self.fire_count += 1
        if self.fire_count == 1:
            self.scheduler.sync.run_in(self.hold, delay=10, name="hold", if_exists="replace", mode=self.app_config.mode)
            # Give a cancelled dispatch time to return before the callback finishes, so a
            # dispatch that stopped waiting on the worker thread is observable.
            time.sleep(0.2)
        self.callback_finished = True


# parallel is omitted: removal never cancels a parallel invocation (only its owner's teardown does).
@pytest.mark.parametrize("mode", ["single", "queued", "restart"])
async def test_sync_job_replaces_itself_from_own_callback(mode: str) -> None:
    """A sync callback re-arming itself is not cancelled; the dispatch waits for the worker thread.

    The sync facade runs the replace in a separate event-loop task, not the tracked invocation
    task, so self-release detection must recognize it through the invocation's context.
    """
    async with AppTestHarness(
        _SyncSelfReplaceApp, config={"instance_name": "sync_self_replace_app", "mode": mode}
    ) as harness:
        app = harness.app
        original = next(j for j in app.scheduler.list_jobs() if j.name == "hold")
        assert original.next_run is not None

        count = await asyncio.wait_for(
            harness.set_time(original.next_run.add(seconds=1)), timeout=HANG_GUARD_TIMEOUT_SECONDS
        )

        assert count == 1
        assert app.callback_finished, "the dispatch must wait for the sync callback to finish"
        replacement = next(j for j in app.scheduler.list_jobs() if j.name == "hold")
        assert replacement is not original
        assert original._dequeued


class _ReplacedWhileRunningApp(App[AppConfig]):
    """A job whose run blocks until cancelled, for replacing it from outside its own callback."""

    probe: CancelProbe

    async def on_initialize(self) -> None:
        self.probe = CancelProbe()
        self.scheduler.run_in(self.probe.run_until_cancelled, delay=10, name="blocking")


async def test_replacing_a_running_job_from_outside_cancels_its_run() -> None:
    """A replace issued from anywhere but the job's own run cancels the replaced job's in-flight run."""
    async with AppTestHarness(_ReplacedWhileRunningApp, config={"instance_name": "replaced_running_app"}) as harness:
        app = harness.app
        original = await get_job_by_name(harness, "blocking")
        dispatch = await dispatch_at_fire_time(harness, original)
        await asyncio.wait_for(app.probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        replacement = app.scheduler.run_in(
            app.probe.run_until_cancelled, delay=10, name="blocking", if_exists="replace"
        )

        await asyncio.wait_for(app.probe.cancelled.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        await asyncio.wait_for(dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert replacement is not original
        assert app.scheduler.list_jobs() == [replacement]


class _QueuedSelfReplaceApp(App[AppConfig]):
    """A queued job that replaces itself mid-run, then keeps running until told to finish."""

    async def on_initialize(self) -> None:
        self.started = asyncio.Event()
        self.replace_now = asyncio.Event()
        self.finish = asyncio.Event()
        self.runs = 0
        self.arm()

    def arm(self) -> None:
        self.scheduler.run_every(self.tick, seconds=10, name="tick", mode="queued", if_exists="replace")

    async def tick(self) -> None:
        self.runs += 1
        self.started.set()
        await self.replace_now.wait()
        self.arm()
        await self.finish.wait()


async def test_queued_trigger_ends_when_the_running_job_replaces_itself() -> None:
    """A trigger waiting behind a run that replaces its own job is dropped at once, not when that run finishes."""
    async with AppTestHarness(_QueuedSelfReplaceApp, config={"instance_name": "queued_self_replace"}) as harness:
        app = harness.app
        job, own_dispatch, next_job = await start_overrun(harness, "tick", app.started)
        queued_dispatch = await dispatch_at_fire_time(harness, next_job)
        await wait_for(lambda: len(job.guard.pending) == 1, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        app.replace_now.set()
        await asyncio.wait_for(queued_dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert not own_dispatch.done(), "the replacing run's own dispatch must wait for it to finish"

        app.finish.set()
        await asyncio.wait_for(own_dispatch, timeout=HANG_GUARD_TIMEOUT_SECONDS)
        assert app.runs == 1, "the dropped trigger must not run"
