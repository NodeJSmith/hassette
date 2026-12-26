"""Integration tests: an app whose own work calls its ``shutdown()`` gets an error and keeps running.

Stopping an app cancels its handlers, jobs and tasks, so a call from one of them would cancel its own caller partway
through. Every way an app's code can run is covered, because each reaches ``shutdown()`` on a different kind of task.
"""

import asyncio

import pytest
from hassette_wire import ResourceStatus

from hassette.app.app import App
from hassette.app.app_config import AppConfig
from hassette.exceptions import LifecycleReentryError
from hassette.testing import AppTestHarness
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS


class _SelfStoppingApp(App[AppConfig]):
    """Calls its own ``shutdown()`` from a handler, a job and tasks, recording what each call raised."""

    errors: list[BaseException]
    on_shutdown_ran: bool
    later_events: int

    async def on_initialize(self) -> None:
        self.errors = []
        self.on_shutdown_ran = False
        self.later_events = 0
        self.bus.on_state_change("light.async_handler", handler=self.stop_self, name="async_handler")
        self.bus.on_state_change("light.parallel", handler=self.stop_self, name="parallel", mode="parallel")
        self.bus.on_state_change("light.sync_handler", handler=self.stop_self_sync, name="sync_handler")
        self.bus.on_state_change("light.spawned", handler=self.stop_self_in_spawned_task, name="spawned")
        self.bus.on_state_change("light.gathered", handler=self.stop_self_in_gather, name="gathered")
        self.bus.on_state_change("light.later", handler=self.count_later_event, name="later")
        self.scheduler.run_in(self.stop_self, delay=10, name="job")

    async def on_shutdown(self) -> None:
        self.on_shutdown_ran = True

    async def stop_self(self) -> None:
        try:
            await self.shutdown()
        except asyncio.CancelledError as exc:
            self.errors.append(exc)
            raise
        except Exception as exc:
            self.errors.append(exc)

    def stop_self_sync(self) -> None:
        try:
            self.task_bucket.run_sync(self.shutdown())
        except Exception as exc:
            self.errors.append(exc)

    async def stop_self_in_spawned_task(self) -> None:
        await self.task_bucket.spawn(self.stop_self(), name="stop_self")

    async def stop_self_in_gather(self) -> None:
        await asyncio.gather(self.stop_self())

    async def count_later_event(self) -> None:
        self.later_events += 1


async def assert_rejected_and_still_running(harness: AppTestHarness[_SelfStoppingApp]) -> None:
    app = harness.app
    assert [type(exc) for exc in app.errors] == [LifecycleReentryError]
    assert not app.on_shutdown_ran, "the rejected call must not have torn anything down"
    assert app.status is ResourceStatus.RUNNING

    await harness.simulate_state_change("light.later", old_value="off", new_value="on")
    assert app.later_events == 1, "the app must keep handling events after the rejected call"


@pytest.mark.parametrize(
    "entity_id",
    ["light.async_handler", "light.parallel", "light.sync_handler", "light.spawned", "light.gathered"],
)
async def test_a_handler_that_shuts_down_its_own_app_gets_an_error(entity_id: str) -> None:
    async with AppTestHarness(_SelfStoppingApp, config={"instance_name": "self_stop"}) as harness:
        await asyncio.wait_for(
            harness.simulate_state_change(entity_id, old_value="off", new_value="on"), HANG_GUARD_TIMEOUT_SECONDS
        )
        await assert_rejected_and_still_running(harness)


async def test_a_job_that_shuts_down_its_own_app_gets_an_error() -> None:
    async with AppTestHarness(_SelfStoppingApp, config={"instance_name": "self_stop"}) as harness:
        job = next(j for j in harness.app.scheduler.list_jobs() if j.name == "job")
        assert job.next_run is not None
        await asyncio.wait_for(harness.set_time(job.next_run.add(seconds=1)), HANG_GUARD_TIMEOUT_SECONDS)
        await assert_rejected_and_still_running(harness)
