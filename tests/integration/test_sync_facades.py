"""Integration tests for the Bus/Scheduler/Api synchronous facades.

``AppSync`` runs its lifecycle hooks in a worker thread. ``self.bus.sync`` and ``self.scheduler.sync`` run each
registration on the event loop through ``task_bucket.run_callback_sync``; ``self.api.sync`` drives the Api's
coroutines there through ``task_bucket.run_sync``.

These tests confirm registration works from ``on_initialize_sync`` and records the caller's own line as its source,
that removal from a worker thread releases guards on the loop thread, and that calling a facade from inside the
event loop fails fast.
"""

import asyncio
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hassette import context
from hassette.app.app import AppSync
from hassette.app.app_config import AppConfig
from hassette.events import RawStateChangeEvent
from hassette.events.base import AnyEvent
from hassette.execution_mode import ExecutionModeGuard
from hassette.models.entities.cover import CoverEntity
from hassette.models.helpers import CreateInputBooleanParams
from hassette.models.states import CoverState
from hassette.testing import AppTestHarness

THIS_FILE = str(Path(__file__).resolve())


class SyncFacadeConfig(AppConfig):
    """Minimal AppConfig for sync-facade tests."""


class SyncRegisteringApp(AppSync[SyncFacadeConfig]):
    """Registers a bus listener, a scheduled job, and fires a service from its sync init hook."""

    def on_initialize_sync(self) -> None:
        self.bus.sync.on_state_change("sensor.temp", handler=self.on_temp, name="sync_temp")
        self.scheduler.sync.run_in(self.delayed_task, 60, name="sync_delayed")
        self.scheduler.sync.run_in(self.delayed_task, 30, minutes=1, name="sync_delayed_units")
        self.api.sync.turn_on("light.kitchen")

    def on_temp(self, event: RawStateChangeEvent) -> None:
        pass

    def delayed_task(self) -> None:
        pass


class SyncHomeassistantLifecycleApp(AppSync[SyncFacadeConfig]):
    """Registers listeners for HA restart/start/stop via self.bus.sync from its sync init hook."""

    def on_initialize_sync(self) -> None:
        self.bus.sync.on_homeassistant_restart(handler=self.on_ha_event, name="sync_ha_restart")
        self.bus.sync.on_homeassistant_start(handler=self.on_ha_event, name="sync_ha_start")
        self.bus.sync.on_homeassistant_stop(handler=self.on_ha_event, name="sync_ha_stop")

    def on_ha_event(self, event: AnyEvent) -> None:
        pass


async def test_bus_sync_facade_registers_listener_from_sync_init():
    """A listener registered via self.bus.sync in on_initialize_sync is live with a real db_id."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        listeners = harness.bus.get_listeners()
        by_name = {listener.identity.name: listener for listener in listeners}

        assert "sync_temp" in by_name, f"Expected 'sync_temp' listener, got {sorted(by_name, key=str)}"
        db_id = by_name["sync_temp"].db_id
        assert isinstance(db_id, int), f"Listener db_id should be an int after sync registration, got {db_id!r}"
        assert db_id > 0, f"Listener db_id should be a real row id, got {db_id}"


async def test_bus_sync_facade_registers_ha_lifecycle_listeners_from_sync_init():
    """bus.sync.on_homeassistant_restart/start/stop registered from on_initialize_sync are live."""
    async with AppTestHarness(
        SyncHomeassistantLifecycleApp, config={"instance_name": "sync_homeassistant_lifecycle_app"}
    ) as harness:
        listeners = harness.bus.get_listeners()
        by_name = {listener.identity.name: listener for listener in listeners}

        for name in ("sync_ha_restart", "sync_ha_start", "sync_ha_stop"):
            assert name in by_name, f"Expected {name!r} listener, got {sorted(by_name, key=str)}"
            db_id = by_name[name].db_id
            assert isinstance(db_id, int), f"Listener db_id should be an int after sync registration, got {db_id!r}"
            assert db_id > 0, f"Listener db_id should be a real row id, got {db_id}"


async def test_scheduler_sync_facade_schedules_job_from_sync_init():
    """A job scheduled via self.scheduler.sync in on_initialize_sync is live with a real db_id."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        jobs = harness.scheduler.list_jobs()
        by_name = {job.name: job for job in jobs}

        assert "sync_delayed" in by_name, f"Expected 'sync_delayed' job, got {sorted(by_name)}"
        db_id = by_name["sync_delayed"].db_id
        assert isinstance(db_id, int), f"Job db_id should be an int after sync registration, got {db_id!r}"
        assert db_id > 0, f"Job db_id should be a real row id, got {db_id}"


async def test_scheduler_sync_facade_run_in_accepts_unit_keywords():
    """self.scheduler.sync.run_in forwards minutes= to the async scheduler; the components add up."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        job = next(job for job in harness.scheduler.list_jobs() if job.name == "sync_delayed_units")

        assert job.trigger is not None
        assert job.trigger.trigger_detail() == "90s"


async def test_bus_sync_facade_raises_inside_event_loop():
    """Calling the bus facade from the loop thread fails fast instead of deadlocking."""

    def noop(event: RawStateChangeEvent) -> None:  # factory-local: sync handler with event param for facade tests
        pass

    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        with pytest.raises(RuntimeError, match=r"\(\w+\.on_state_change\) was called from within an event loop"):
            harness.bus.sync.on_state_change("sensor.other", handler=noop, name="loop_call")


async def test_scheduler_sync_facade_raises_inside_event_loop():
    """Calling the scheduler facade from the loop thread fails fast instead of deadlocking."""

    def noop() -> None:  # factory-local: sync no-arg handler for facade tests
        pass

    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        with pytest.raises(RuntimeError, match=r"\(\w+\.run_in\) was called from within an event loop"):
            harness.scheduler.sync.run_in(noop, 30, name="loop_job")


async def test_api_sync_facade_fires_service_from_sync_init() -> None:
    """A service fired via self.api.sync in on_initialize_sync is recorded like an async one."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        harness.api.assert_called("turn_on", entity_id="light.kitchen")


async def test_api_sync_facade_writes_helpers_from_a_worker_thread() -> None:
    """``self.api.sync.helpers`` reads and writes the harness's stored helpers."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        helpers = harness.api.sync.helpers
        await asyncio.to_thread(helpers.create, CreateInputBooleanParams(name="Away"))

        assert [record.id for record in await asyncio.to_thread(helpers.list, "input_boolean")] == ["away"]
        harness.api.assert_called("create_input_boolean", name="Away")


async def test_api_sync_facade_raises_inside_event_loop() -> None:
    """A test can't call ``harness.api.sync`` directly from the loop thread, as in production."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        with pytest.raises(RuntimeError, match=r"turn_on\) was called from within an event loop"):
            harness.api.sync.turn_on("light.hall")

        await asyncio.to_thread(harness.api.sync.turn_on, "light.hall")
        harness.api.assert_called("turn_on", entity_id="light.hall")


async def test_bus_sync_facade_wait_for_uses_none_timeout_on_bridge() -> None:
    """BusSyncFacade.wait_for passes timeout_seconds=None to run_sync regardless of the caller's timeout.

    Bus.wait_for's own asyncio.wait_for(fut, timeout=timeout) is the sole deadline authority.
    The sync bridge uses timeout_seconds=None ("block forever") so registration overhead never
    races the inner timeout.
    """
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        fake_event = MagicMock()

        def fake_run_sync(coro, **_kwargs):
            coro.close()
            return fake_event

        with patch.object(harness.bus.sync.task_bucket, "run_sync", side_effect=fake_run_sync) as mock_run_sync:
            result = harness.bus.sync.wait_for("some.topic", timeout=30)
            assert result is fake_event
            assert mock_run_sync.call_args.kwargs["timeout_seconds"] is None

        with patch.object(harness.bus.sync.task_bucket, "run_sync", side_effect=fake_run_sync) as mock_run_sync:
            harness.bus.sync.wait_for("some.topic", timeout=None)
            assert mock_run_sync.call_args.kwargs["timeout_seconds"] is None


async def test_entity_sync_facade_delegates_to_call_service() -> None:
    """entity.sync.<method>() delegates to the real (non-mocked) sync call_service with correct args.

    Points the entity's context api at the harness's FakeApi so the full delegation chain
    ``entity.sync.open_cover`` -> ``entity.api.sync.call_service`` runs against the real sync
    facade, not a MagicMock. The run_sync bridge itself is covered separately by
    ``test_task_bucket.test_run_sync_drives_coroutine_from_worker_thread``.
    """
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        # Point the entity's api at the harness's FakeApi through a stand-in current root, matching the
        # make_*_entity wiring in the unit tests; the harness's root is current again after the block.
        hassette_stub = MagicMock()
        hassette_stub.api = harness.api
        with context.use_hassette(lambda: hassette_stub):
            state = CoverState.model_validate(
                {"entity_id": "cover.garage", "state": "open", "attributes": {}, "context": {}}
            )
            cover = CoverEntity(state=state)
            await asyncio.to_thread(cover.sync.open_cover)
            await asyncio.to_thread(cover.sync.set_cover_position, position=60)

        cover_call = {"domain": "cover", "entity_id": "cover.garage"}
        harness.api.assert_called("call_service", service="open_cover", **cover_call)
        harness.api.assert_called("call_service", service="set_cover_position", position=60, **cover_call)


async def test_sync_facade_registrations_record_the_callers_line() -> None:
    """A listener and a job registered through the sync facades record the app's own line as their source."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        listener = next(lst for lst in harness.app.bus.get_listeners() if lst.identity.name == "sync_temp")
        job = next(j for j in harness.app.scheduler.list_jobs() if j.name == "sync_delayed")

        assert listener.identity.source_location.startswith(THIS_FILE)
        assert job.source_location.startswith(THIS_FILE)


async def test_removal_from_a_worker_thread_releases_guards_on_the_loop_thread() -> None:
    """Removing a listener or a job from a worker thread releases its guard on the loop thread."""
    loop_thread = threading.get_ident()
    release_threads: list[int] = []
    original_release = ExecutionModeGuard.release

    def recording_release(guard: ExecutionModeGuard, pending_done: set[asyncio.Future[None]]) -> None:
        release_threads.append(threading.get_ident())
        original_release(guard, pending_done)

    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        listener = next(lst for lst in harness.app.bus.get_listeners() if lst.identity.name == "sync_temp")
        job = next(j for j in harness.app.scheduler.list_jobs() if j.name == "sync_delayed")

        with patch.object(ExecutionModeGuard, "release", recording_release):
            await asyncio.to_thread(harness.app.bus.remove_listener, listener)
            await asyncio.to_thread(job.remove)

        assert release_threads == [loop_thread, loop_thread]
        assert listener not in harness.app.bus.get_listeners()
        assert job not in harness.app.scheduler.list_jobs()


async def test_group_removal_from_a_worker_thread_is_one_step_on_the_loop() -> None:
    """The loop runs nothing else between two members' removals, so a half-removed group is never visible."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        scheduler = harness.app.scheduler
        for name in ("first", "second", "third"):
            scheduler.run_in(harness.app.delayed_task, 3600, name=name, group="morning")
        with patch.object(
            scheduler.task_bucket, "run_callback_sync", wraps=scheduler.task_bucket.run_callback_sync
        ) as hop:
            await asyncio.to_thread(scheduler.sync.remove_group, "morning")

        assert hop.call_count == 1
        assert scheduler.list_jobs(group="morning") == []


@pytest.mark.parametrize(
    ("register", "facade"),
    [
        pytest.param(
            lambda app: app.bus.on_state_change("sensor.other", handler=app.on_temp, name="off_thread"),
            "self.bus.sync",
            id="bus",
        ),
        pytest.param(
            lambda app: app.scheduler.run_in(app.delayed_task, 30, name="off_thread"),
            "self.scheduler.sync",
            id="scheduler",
        ),
        pytest.param(
            lambda app: app.integration.add_sensor("off_thread", name="Off thread"),
            "self.integration.sync",
            id="integration",
        ),
    ],
)
async def test_direct_registration_from_a_worker_thread_raises(register, facade: str) -> None:
    """A direct registration call off the loop thread raises and names the facade, and registers nothing."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        app = harness.app
        listeners_before = list(app.bus.get_listeners())
        jobs_before = list(app.scheduler.list_jobs())

        with pytest.raises(RuntimeError, match=rf"off the event loop thread.*{facade.replace('.', r'\.')}"):
            await asyncio.to_thread(register, app)

        assert list(app.bus.get_listeners()) == listeners_before
        assert list(app.scheduler.list_jobs()) == jobs_before
