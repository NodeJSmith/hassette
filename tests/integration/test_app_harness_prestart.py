"""``AppTestHarness(start_app=False)``: arranging before the app starts, and starting it (#1330)."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from hassette_wire import ResourceStatus
from whenever import TimeDelta, ZonedDateTime

from hassette import App, AppConfig, AppSync
from hassette.core.app_lifecycle_service import AppLifecycleService
from hassette.models.helpers import CounterRecord
from hassette.testing import AppTestHarness, wait_for

DOOR = "binary_sensor.door"
START = ZonedDateTime(2024, 6, 1, 12, tz="UTC")

NEEDS_STARTED_APP: dict[str, Callable[[AppTestHarness], Awaitable[object]]] = {
    "simulate_state_change": lambda h: h.simulate_state_change(DOOR, old_value="off", new_value="on"),
    "simulate_attribute_change": lambda h: h.simulate_attribute_change(DOOR, "battery", old_value=1, new_value=2),
    "simulate_call_service": lambda h: h.simulate_call_service("light", "turn_on"),
    "simulate_app_running": lambda h: h.simulate_app_running(),
    "simulate_button_press": lambda h: h.simulate_button_press("feed"),
    "simulate_switch_toggle": lambda h: h.simulate_switch_toggle("paused", True),
    "drain_task_bucket": lambda h: h.drain_task_bucket(),
}


class DoorMissingError(Exception):
    pass


class DoorApp(App[AppConfig]):
    """Reads the door at startup, in ``on_initialize`` and again in its own RUNNING handler."""

    seen: list[object]

    async def on_initialize(self) -> None:
        self.seen = [self.states.get(DOOR), (await self.api.get_state(DOOR)).value]
        self.bus.on_app_running(handler=self.on_running, name="running")
        self.bus.on_state_change(DOOR, handler=self.on_door, name="door")

    async def on_running(self) -> None:
        self.seen.append((await self.api.get_state(DOOR)).value)

    async def on_door(self) -> None:
        await self.api.turn_on("light.hall")


class IdleApp(App[AppConfig]):
    """Does nothing on its own."""


class FailsToStartApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        await self.api.turn_on("light.porch")
        raise DoorMissingError("no door")


def unstarted[AppT: App](app_cls: type[AppT], **kwargs: object) -> AppTestHarness[AppT]:
    return AppTestHarness(app_cls, config={"instance_name": "arranged"}, start_app=False, **kwargs)  # pyright: ignore[reportArgumentType]


async def test_states_seeded_before_the_start_reach_startup_code() -> None:
    async with unstarted(DoorApp) as harness:
        await harness.set_states({DOOR: ("on", {"device_class": "door"})})
        await harness.start_app()

        cached, *from_api = harness.app.seen
        assert cached is not None
        assert from_api == [True, True], "on_initialize and the startup RUNNING handler each read the seeded state"
        assert harness.app.status is ResourceStatus.RUNNING

        await harness.simulate_state_change(DOOR, old_value="on", new_value="off")
        harness.api_recorder.assert_called("turn_on", entity_id="light.hall")


async def test_helpers_seeded_before_the_start_reach_on_initialize() -> None:
    names: list[str | None] = []

    class ReadsHelpersApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            names.extend(record.name for record in await self.api.helpers.list("counter"))

    async with unstarted(ReadsHelpersApp) as harness:
        harness.seed_helper(CounterRecord(id="visits", name="Visits"))
        await harness.start_app()

    assert names == ["Visits"]


async def test_an_api_read_can_be_stubbed_before_the_start() -> None:
    """``get_history`` raises on the recorder unless a test replaces it; writes are still recorded."""

    class ReadsHistoryApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            if not await self.api.get_history(DOOR, START):
                await self.api.turn_on("light.hall")

    async with unstarted(ReadsHistoryApp) as harness:
        harness.api_recorder.get_history = AsyncMock(return_value=[])
        await harness.start_app()

        harness.api_recorder.get_history.assert_awaited_once_with(DOOR, START)
        harness.api_recorder.assert_called("turn_on", entity_id="light.hall")


async def test_a_sync_apps_api_read_can_be_stubbed_before_the_start() -> None:
    history: list[object] = []

    class ReadsHistorySyncApp(AppSync[AppConfig]):
        def on_initialize_sync(self) -> None:
            history.append(self.api.sync.get_history(DOOR, START))

    async with unstarted(ReadsHistorySyncApp) as harness:
        harness.api_recorder.sync.get_history = MagicMock(return_value=["entry"])
        await harness.start_app()

    assert history == [["entry"]]


@pytest.mark.parametrize("move", ["advance_time", "set_time"])
async def test_moving_the_clock_before_the_start_ages_a_seeded_state(move: str) -> None:
    ages: list[TimeDelta] = []

    class ReadsAgeApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            state = await self.api.get_state(DOOR)
            assert state.last_changed is not None
            ages.append(self.now() - state.last_changed)
            self.scheduler.run_in(self.job, 60, name="later")

        async def job(self) -> None:
            pass

    async with unstarted(ReadsAgeApp, start_time=START) as harness:
        await harness.set_state(DOOR, "on")
        if move == "advance_time":
            fired = await harness.advance_time(minutes=10)
        else:
            fired = await harness.set_time(START.add(minutes=10))
        assert fired == 0
        await harness.start_app()

        assert ages == [TimeDelta(minutes=10)]
        assert await harness.advance_time(minutes=1) == 1


async def test_the_app_store_is_not_open_before_the_start() -> None:
    async with unstarted(IdleApp, store={"key": "value"}) as harness:
        with pytest.raises(RuntimeError, match="not initialized"):
            await harness.app.store.get("key")
        await harness.start_app()
        assert await harness.app.store.get("key") == "value"


@pytest.fixture
async def door_harness() -> AsyncIterator[AppTestHarness[DoorApp]]:
    async with unstarted(DoorApp) as harness:
        yield harness


async def test_a_fixture_can_yield_a_harness_the_test_arranges(door_harness: AppTestHarness[DoorApp]) -> None:
    await door_harness.set_state(DOOR, "off")
    await door_harness.start_app()

    assert door_harness.app.seen[1:] == [False, False]


@pytest.mark.parametrize("operation", NEEDS_STARTED_APP.values(), ids=NEEDS_STARTED_APP.keys())
async def test_simulating_before_the_start_raises(operation: Callable[[AppTestHarness], Awaitable[object]]) -> None:
    async with unstarted(IdleApp) as harness:
        with pytest.raises(RuntimeError, match=r"await harness\.start_app\(\)"):
            await operation(harness)
        await harness.start_app()


async def test_reading_declared_entities_before_the_start_raises() -> None:
    async with unstarted(IdleApp) as harness:
        with pytest.raises(RuntimeError, match=r"await harness\.start_app\(\)"):
            _ = harness.integration_entities
        await harness.start_app()
        assert harness.integration_entities == []


async def test_starting_an_app_that_entry_started_raises() -> None:
    async with AppTestHarness(IdleApp, config={"instance_name": "auto"}) as harness:
        with pytest.raises(RuntimeError, match="already started"):
            await harness.start_app()
        assert harness.app.status is ResourceStatus.RUNNING


async def test_starting_twice_raises() -> None:
    async with unstarted(IdleApp) as harness:
        await harness.start_app()
        with pytest.raises(RuntimeError, match="already started"):
            await harness.start_app()


class WaitsToStartApp(App[AppConfig]):
    """``on_initialize`` holds until the test releases it."""

    reached: asyncio.Event
    release: asyncio.Event

    async def on_initialize(self) -> None:
        self.reached.set()
        await self.release.wait()


def hold_start(harness: AppTestHarness[WaitsToStartApp]) -> WaitsToStartApp:
    app = harness.app
    app.reached, app.release = asyncio.Event(), asyncio.Event()
    return app


async def test_seeding_time_and_simulation_are_refused_while_the_app_is_starting() -> None:
    async with unstarted(WaitsToStartApp) as harness:
        app = hold_start(harness)
        start = asyncio.create_task(harness.start_app())
        await app.reached.wait()

        with pytest.raises(RuntimeError, match="already started"):
            await harness.start_app()
        for operation in (
            harness.set_state(DOOR, "on"),
            harness.advance_time(seconds=1),
            harness.simulate_state_change(DOOR, old_value="off", new_value="on"),
        ):
            with pytest.raises(RuntimeError, match="hasn't finished"):
                await operation

        app.release.set()
        await start
        await harness.set_state(DOOR, "on")


async def test_a_cancelled_start_leaves_the_harness_failed_and_cleans_up() -> None:
    async with unstarted(WaitsToStartApp) as harness:
        app = hold_start(harness)
        start = asyncio.create_task(harness.start_app())
        await app.reached.wait()
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start

        with pytest.raises(RuntimeError, match="failed or hasn't finished"):
            await harness.drain_task_bucket()

    assert app.status is ResourceStatus.STOPPED


async def test_a_start_still_running_at_exit_does_not_reopen_the_harness() -> None:
    # Held in a startup handler, not in on_initialize, where the exit would cancel the start itself. Here it cancels
    # only the handler, so the start finishes normally, on a harness that is already closed.
    handler_entered = asyncio.Event()

    class HeldStartupHandlerApp(App[AppConfig]):
        async def on_initialize(self) -> None:
            self.bus.on_app_running(handler=self.on_running, name="running")

        async def on_running(self) -> None:
            handler_entered.set()
            await asyncio.Event().wait()

    async with unstarted(HeldStartupHandlerApp) as harness:
        start = asyncio.create_task(harness.start_app())
        await handler_entered.wait()
        assert not start.done()

    await start
    with pytest.raises(RuntimeError, match="closed"):
        _ = harness.app


async def test_a_block_that_never_starts_the_app_raises() -> None:
    with pytest.raises(RuntimeError, match=r"without starting IdleApp(.|\n)*start_app\(\)(.|\n)*make_app"):
        async with unstarted(IdleApp) as harness:
            harness.api_recorder.assert_not_called("turn_on")


async def test_a_missing_start_does_not_hide_the_blocks_own_exception() -> None:
    with pytest.raises(AssertionError, match="body failed") as exc_info:
        async with unstarted(IdleApp):
            raise AssertionError("body failed")

    assert not getattr(exc_info.value, "__notes__", [])


async def test_a_failure_while_arranging_is_noted_on_the_missing_start() -> None:
    async def fails() -> None:
        raise DoorMissingError("no door")

    with pytest.raises(RuntimeError, match="without starting") as exc_info:  # noqa: PT012
        async with unstarted(IdleApp) as harness:
            harness.app.task_bucket.spawn(fails(), name="fails")
            await wait_for(lambda: bool(harness.app_failures()), desc="the task's failure to be collected")

    assert any("DoorMissingError: no door" in note for note in exc_info.value.__notes__)


async def test_a_pytest_fail_while_arranging_is_raised_over_the_missing_start() -> None:
    with pytest.raises(pytest.fail.Exception, match="hard stop") as exc_info:
        async with unstarted(IdleApp) as harness:
            harness.require_harness().hassette.report_failure(harness.app, pytest.fail.Exception("hard stop"))

    assert any("without starting IdleApp" in note for note in exc_info.value.__notes__)


async def test_an_unstarted_apps_tasks_are_cancelled_at_exit() -> None:
    task: asyncio.Task[None] | None = None

    with pytest.raises(RuntimeError, match="without starting"):
        async with unstarted(IdleApp) as harness:
            task = harness.app.task_bucket.spawn(asyncio.Event().wait(), name="forever")  # pyright: ignore[reportAssignmentType]

    assert task is not None
    assert task.cancelled()


async def test_an_unstarted_apps_children_are_stopped_at_exit_without_its_shutdown_hook() -> None:
    """A job the test fired before the start runs in the scheduler's bucket, not the app's."""
    job_task: asyncio.Task[None] | None = None
    job_started = asyncio.Event()
    shutdown_hook_calls: list[str] = []

    class RecordsShutdownApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            shutdown_hook_calls.append("on_shutdown")

    async def never_returns() -> None:
        nonlocal job_task
        job_task = asyncio.current_task()
        job_started.set()
        await asyncio.Event().wait()

    with pytest.raises(RuntimeError, match="without starting"):  # noqa: PT012
        async with unstarted(RecordsShutdownApp) as harness:
            harness.scheduler.run_in(never_returns, 5, name="never_returns")
            # advance_time waits for the job it fires, so only an abandoned advance leaves one running.
            advance = asyncio.create_task(harness.advance_time(seconds=5))
            await job_started.wait()
            advance.cancel()

    assert job_task is not None
    assert job_task.done()
    assert shutdown_hook_calls == []


async def test_a_started_apps_tasks_are_still_running_in_on_shutdown() -> None:
    """A started app's tasks live until its own shutdown. Only a never-started app skips that hook."""
    running_at_shutdown: list[bool] = []

    class LongTaskApp(App[AppConfig]):
        async def on_shutdown(self) -> None:
            running_at_shutdown.append(not task.done())

    async with unstarted(LongTaskApp) as harness:
        task = harness.app.task_bucket.spawn(asyncio.Event().wait(), name="forever")
        await harness.start_app()

    assert running_at_shutdown == [True]


async def test_a_startup_failure_the_test_caught_is_not_raised_again() -> None:
    async with unstarted(FailsToStartApp) as harness:
        with pytest.raises(DoorMissingError) as exc_info:
            await harness.start_app()
        harness.api_recorder.assert_called("turn_on", entity_id="light.porch")

    assert harness.app_failures() == [exc_info.value]


async def test_a_startup_timeout_the_test_caught_is_not_raised_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(AppLifecycleService, "startup_timeout", 0.05)
    async with unstarted(WaitsToStartApp) as harness:
        hold_start(harness)
        with pytest.raises(TimeoutError):
            await harness.start_app()
    # Reaching here is the assertion: the exit raised nothing.


async def test_a_caught_startup_failure_is_not_noted_on_a_later_exception() -> None:
    with pytest.raises(AssertionError, match="body failed") as exc_info:  # noqa: PT012
        async with unstarted(FailsToStartApp) as harness:
            with pytest.raises(DoorMissingError):
                await harness.start_app()
            raise AssertionError("body failed")

    assert not getattr(exc_info.value, "__notes__", [])


async def test_another_failure_still_raises_after_a_caught_startup_failure() -> None:
    async def fails() -> None:
        raise ValueError("background task")

    with pytest.raises(ValueError, match="background task") as exc_info:  # noqa: PT012
        async with unstarted(FailsToStartApp) as harness:
            harness.app.task_bucket.spawn(fails(), name="fails")
            await wait_for(lambda: bool(harness.app_failures()), desc="the task's failure to be collected")
            with pytest.raises(DoorMissingError):
                await harness.start_app()

    assert not any("DoorMissingError" in note for note in exc_info.value.__notes__)
    assert len(harness.app_failures()) == 2


async def test_an_uncaught_startup_failure_propagates_as_itself() -> None:
    with pytest.raises(DoorMissingError) as exc_info:
        async with unstarted(FailsToStartApp) as harness:
            await harness.start_app()

    assert not any("Also failed" in note for note in exc_info.value.__notes__)


async def test_after_a_failed_start_only_reads_of_the_app_still_answer() -> None:
    async with unstarted(FailsToStartApp) as harness:
        with pytest.raises(DoorMissingError):
            await harness.start_app()

        app = harness.app
        assert (harness.bus, harness.scheduler, harness.states) == (app.bus, app.scheduler, app.states)
        for operation in (
            harness.set_state(DOOR, "on"),
            harness.set_states({}),
            harness.advance_time(seconds=1),
            harness.set_time(START),
            harness.simulate_state_change(DOOR, old_value="off", new_value="on"),
            harness.simulate_button_press("feed"),
            harness.drain_task_bucket(),
        ):
            with pytest.raises(RuntimeError, match="failed or hasn't finished"):
                await operation
        with pytest.raises(RuntimeError, match="failed or hasn't finished"):
            harness.seed_helper(CounterRecord(id="visits", name="Visits"))
        with pytest.raises(RuntimeError, match="already started"):
            await harness.start_app()
