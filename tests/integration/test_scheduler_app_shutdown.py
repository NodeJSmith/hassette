"""An app's scheduled jobs start nothing new once its shutdown starts (#4678).

``on_shutdown`` runs before the app's ``Scheduler`` child stops and removes its jobs, so a job that comes due, is
submitted, or reaches the front of its queue while the hook runs must be skipped rather than run against state the
hook is tearing down.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest
from hassette_wire import ExecutionMode

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.exceptions import SchedulerStoppedError
from hassette.scheduler.classes import Job
from hassette.testing import AppTestHarness, wait_for
from tests.support.cancel_probe import CancelProbe
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

CONFIG = {"instance_name": "stopping"}


class StoppingApp(App[AppConfig]):
    """Counts its job's runs and hands ``on_shutdown`` to the test through ``at_shutdown``."""

    at_shutdown: Callable[[], Awaitable[None]] | None = None
    runs: int = 0

    async def on_shutdown(self) -> None:
        if self.at_shutdown is not None:
            await self.at_shutdown()

    async def work(self) -> None:
        self.runs += 1


async def stop(app: StoppingApp) -> None:
    outcome = await asyncio.wait_for(app.shutdown(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    # A failed assertion inside at_shutdown surfaces here as a failed hook.
    assert outcome.reason is None
    assert outcome.is_restart_safe


@pytest.mark.parametrize(
    "schedule",
    [
        lambda app: app.scheduler.run_in(app.work, 60, name="work"),
        lambda app: app.scheduler.run_every(app.work, seconds=60, name="work"),
    ],
    ids=["one_shot", "repeating"],
)
async def test_a_job_due_during_on_shutdown_does_not_run(schedule: Callable[[StoppingApp], Job]) -> None:
    async with AppTestHarness(StoppingApp, config=CONFIG) as harness:
        app = harness.app
        root = harness.require_harness()
        schedule(app)
        hook_finished = False

        async def pass_the_due_time() -> None:
            nonlocal hook_finished
            assert await root.advance_time(seconds=90) == 1, "the job never came due"
            assert root.scheduler_service.next_fire_time() is None, "the job was enqueued again"
            hook_finished = True

        app.at_shutdown = pass_the_due_time
        await stop(app)

        assert hook_finished
        assert app.runs == 0


async def test_submit_during_on_shutdown_raises() -> None:
    async with AppTestHarness(StoppingApp, config=CONFIG) as harness:
        app = harness.app
        job = app.scheduler.register(app.work, name="work")
        raised: list[SchedulerStoppedError] = []

        async def submit() -> None:
            with pytest.raises(SchedulerStoppedError) as exc_info:
                job.submit()
            raised.append(exc_info.value)

        app.at_shutdown = submit
        await stop(app)

        assert len(raised) == 1
        assert app.runs == 0


async def test_a_running_job_keeps_running_through_on_shutdown_and_is_then_cancelled() -> None:
    async with AppTestHarness(StoppingApp, config=CONFIG) as harness:
        app = harness.app
        probe = CancelProbe()
        app.scheduler.register(probe.run_until_cancelled, name="long").submit()
        await asyncio.wait_for(probe.started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        cancelled_during_hook: list[bool] = []

        async def look_at_the_job() -> None:
            await asyncio.sleep(0)
            cancelled_during_hook.append(probe.cancelled.is_set())

        app.at_shutdown = look_at_the_job
        await stop(app)

        assert cancelled_during_hook == [False]
        assert probe.cancelled.is_set()


@pytest.mark.parametrize("finishes_in_hook", [True, False], ids=["drained_in_hook", "released_after_hook"])
@pytest.mark.parametrize(
    ("trigger_mode", "level"), [("manual", logging.WARNING), (None, logging.DEBUG)], ids=["manual", "automatic"]
)
async def test_an_invocation_queued_before_shutdown_is_dropped_with_a_log(
    caplog: pytest.LogCaptureFixture, trigger_mode: str | None, level: int, finishes_in_hook: bool
) -> None:
    """It is dropped whether the run ahead of it ends inside ``on_shutdown`` or is cancelled after it."""
    async with AppTestHarness(StoppingApp, config=CONFIG) as harness:
        app = harness.app
        service = harness.require_harness().scheduler_service
        started = asyncio.Event()
        finish = asyncio.Event()

        async def run_until_told() -> None:
            app.runs += 1
            started.set()
            await finish.wait()

        job = app.scheduler.register(run_until_told, name="queued", mode="queued")
        job.submit()
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        waiting = asyncio.create_task(service.run_job_with_guard(job, trigger_mode=trigger_mode))
        await wait_for(lambda: bool(job.guard.pending), desc="the second run to queue")

        async def let_the_first_run_finish() -> None:
            finish.set()
            await waiting

        if finishes_in_hook:
            app.at_shutdown = let_the_first_run_finish
        with caplog.at_level(logging.DEBUG, logger=service.logger.name):
            await stop(app)
            await asyncio.wait_for(waiting, timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert app.runs == 1
        assert [r.levelno for r in caplog.records if "the invocation didn't run" in r.getMessage()] == [level]


@pytest.mark.parametrize("mode", list(ExecutionMode))
@pytest.mark.parametrize(
    ("trigger_mode", "level"), [("manual", logging.WARNING), (None, logging.DEBUG)], ids=["manual", "automatic"]
)
async def test_an_invocation_whose_task_has_not_begun_when_shutdown_starts_is_dropped_with_a_log(
    caplog: pytest.LogCaptureFixture, trigger_mode: str | None, level: int, mode: ExecutionMode
) -> None:
    """The app can start stopping between the spawn of an invocation's task and that task's first step."""
    async with AppTestHarness(StoppingApp, config=CONFIG) as harness:
        app = harness.app
        service = harness.require_harness().scheduler_service
        job = app.scheduler.register(app.work, name="work", mode=mode)
        waiting = asyncio.create_task(service.run_job_with_guard(job, trigger_mode=trigger_mode))
        # One loop turn spawns the invocation's task; its first step needs another. Nothing below may yield before
        # stop() marks the app as shutting down, or the job would run legitimately.
        await asyncio.sleep(0)
        assert app.scheduler.task_bucket.pending_tasks(), "the invocation's task should be spawned by now"
        assert app.runs == 0

        async def let_the_invocation_settle() -> None:
            await waiting

        app.at_shutdown = let_the_invocation_settle
        with caplog.at_level(logging.DEBUG, logger=service.logger.name):
            await stop(app)

        assert app.runs == 0
        assert [r.levelno for r in caplog.records if "the invocation didn't run" in r.getMessage()] == [level]


async def test_a_restarted_app_runs_its_jobs() -> None:
    """Jobs registered in the second ``on_initialize`` count too: it runs before the ``Scheduler`` child restarts."""

    class SchedulesAtStartApp(StoppingApp):
        async def on_initialize(self) -> None:
            self.scheduler.run_every(self.work, seconds=60, name="work")

    async with AppTestHarness(SchedulesAtStartApp, config=CONFIG) as harness:
        app = harness.app
        await stop(app)
        await asyncio.wait_for(app.initialize(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        await harness.advance_time(seconds=150)
        assert app.runs == 2, "the repeating job should fire at 60 s and 120 s"

        app.scheduler.register(app.work, name="manual").submit()
        await harness.advance_time(seconds=0)
        assert app.runs == 3
