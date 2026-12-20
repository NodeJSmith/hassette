"""``hassette.testing.make_app``: a real app, doubles for its collaborators, no lifecycle (spec 181)."""

import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, NonCallableMagicMock

import pytest
from hassette_wire import ResourceStatus
from whenever import Instant

from hassette import App, AppConfig, AppSync
from hassette.models.states import LightState
from hassette.store import AsyncStore
from hassette.testing import AppConfigurationError, make_app

START = Instant.from_utc(2026, 1, 2, 3, 4, 5)
CONFIG = {"instance_name": "lights"}


class LightsConfig(AppConfig):
    light: str = "light.kitchen"


class LightsApp(App[LightsConfig]):
    initialized = False

    async def on_initialize(self) -> None:
        self.initialized = True

    async def switch_on(self) -> None:
        await self.api.turn_on(self.app_config.light)

    async def watch(self) -> None:
        await self.bus.on_state_change(self.app_config.light, handler=self.switch_on, name="watch")
        await self.scheduler.run_in(self.switch_on, 5, name="later")


class SyncLightsApp(AppSync[LightsConfig]):
    def remember(self) -> None:
        self.store.sync.set("seen", True)
        self.api.sync.turn_on(self.app_config.light)


async def test_returns_a_real_unstarted_app_built_by_its_class() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        assert type(app) is LightsApp
        assert app.app_config.light == "light.kitchen"
        assert app.app_key == "lights_app"
        assert app.parent is None
        assert app not in app.hassette.children
        assert app.initialized is False
        assert app.status == ResourceStatus.NOT_STARTED
        assert all(child.status == ResourceStatus.NOT_STARTED for child in app.children)


async def test_invalid_config_raises_app_configuration_error() -> None:
    with pytest.raises(AppConfigurationError):
        async with make_app(LightsApp, {"instance_name": "lights", "light": 5}):
            pass
    with pytest.raises(AppConfigurationError):
        async with make_app(LightsApp, {}):
            pass


async def test_unknown_keyword_raises_type_error() -> None:
    # The call itself raises, before the block is entered: make_app binds its arguments when called.
    with pytest.raises(TypeError):
        make_app(LightsApp, CONFIG, api=AsyncMock())  # pyright: ignore[reportCallIssue]


async def test_doubles_are_awaitable_and_record_calls() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        await app.watch()
        await app.switch_on()

        app.bus.on_state_change.assert_awaited_once()  # pyright: ignore[reportAttributeAccessIssue]
        app.scheduler.run_in.assert_awaited_once_with(app.switch_on, 5, name="later")  # pyright: ignore[reportAttributeAccessIssue]
        app.api.turn_on.assert_awaited_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]


async def test_doubles_reject_calls_the_real_class_would() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        with pytest.raises(AttributeError):
            app.api.turn_lights_on("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            await app.scheduler.run_in(app.switch_on, 5)  # pyright: ignore[reportCallIssue]


async def test_states_domain_access_is_stubbable() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        sentinel = MagicMock()
        app.states.light.get.return_value = sentinel  # pyright: ignore[reportAttributeAccessIssue]
        assert app.states.light.get("light.kitchen") is sentinel
        assert app.states[LightState] is app.states[LightState]
        assert isinstance(app.states.numeric_sensor, NonCallableMagicMock)
        app.states.get("light.kitchen")
        app.states.get.assert_called_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(AttributeError):
            _ = app.states.not_a_registered_domain  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            app.states[str]  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("name", ["name", "_private", "not_a_registered_domain"])
async def test_states_rejects_the_names_the_real_state_manager_rejects(name: str) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        with pytest.raises(AttributeError):
            getattr(app.states, name)


async def test_sync_facades_and_helpers_are_specced() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        app.api.sync.turn_on("light.kitchen")
        app.api.sync.turn_on.assert_called_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            app.api.sync.turn_on()  # pyright: ignore[reportCallIssue]
        for child in (app.bus, app.scheduler, app.integration):
            assert isinstance(child.sync, NonCallableMagicMock)
        assert isinstance(app.api.helpers, NonCallableMagicMock)
        assert isinstance(app.api.sync.helpers, NonCallableMagicMock)


async def test_assigned_double_replaces_the_default() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        api = MagicMock()
        api.turn_on = AsyncMock()
        app.api = api
        await app.switch_on()
        api.turn_on.assert_awaited_once_with("light.kitchen")


async def test_logger_is_the_apps_own(caplog: pytest.LogCaptureFixture) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        assert isinstance(app.logger, logging.Logger)
        assert app.logger.name == "hassette.apps.lights"
        with caplog.at_level(logging.INFO):
            app.logger.info("hello from the app")
    assert "hello from the app" in caplog.text


async def test_clock_is_frozen_at_start() -> None:
    async with make_app(LightsApp, CONFIG, start=START, timezone="UTC") as app:
        first = app.now()
        await asyncio.sleep(0.01)
        assert app.now() == first
        assert first.to_instant() == START


async def test_store_is_real_seeded_and_closed_on_exit() -> None:
    async with make_app(LightsApp, CONFIG, store={"count": 3}) as app:
        assert await app.store.get("count") == 3
        await app.store.set("name", "kitchen")
        assert await app.store.get("name") == "kitchen"
        store = app.store
        data_dir = app.hassette.config.data_dir
    with pytest.raises(RuntimeError):
        await store.get("name")
    assert not await asyncio.to_thread(Path(data_dir).exists)


async def test_tmp_path_holds_the_store_and_is_kept(tmp_path: Path) -> None:
    async with make_app(LightsApp, CONFIG, tmp_path=tmp_path) as app:
        await app.store.set("kept", 1)
    async with make_app(LightsApp, CONFIG, tmp_path=tmp_path) as app:
        assert await app.store.get("kept") == 1


async def test_task_bucket_runs_work_and_is_cancelled_on_exit() -> None:
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    async with make_app(LightsApp, CONFIG) as app:
        task = app.task_bucket.spawn(forever(), name="forever")
        assert await app.task_bucket.run_in_thread(lambda: 2 + 2) == 4
        await asyncio.wait_for(started.wait(), timeout=1)
    assert task.cancelled()


async def spawn_and_drop_a_failing_task() -> None:
    """Spawn a task that raises and drop it, as app code does: a task the test still holds isn't reported."""
    ran = asyncio.Event()

    async def boom() -> None:
        ran.set()
        raise ValueError("spawned boom")

    async with make_app(LightsApp, CONFIG) as app:
        app.task_bucket.spawn(boom(), name="boom")
        await asyncio.wait_for(ran.wait(), timeout=1)


async def test_a_spawned_task_failure_fails_the_block() -> None:
    with pytest.raises(ValueError, match="spawned boom"):
        await spawn_and_drop_a_failing_task()


async def test_block_exception_is_not_replaced_by_teardown_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    real_close = AsyncStore.close

    async def failing_close(self: AsyncStore) -> None:
        await real_close(self)
        raise OSError("teardown boom")

    monkeypatch.setattr(AsyncStore, "close", failing_close)
    with pytest.raises(KeyError) as exc_info:
        async with make_app(LightsApp, CONFIG):
            raise KeyError("block")
    assert any("make_app teardown also failed" in note for note in exc_info.value.__notes__)


async def test_sync_store_raises_on_the_loop_and_works_off_it() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        with pytest.raises(RuntimeError):
            app.remember()
        await asyncio.to_thread(app.remember)
        assert await app.store.get("seen") is True
