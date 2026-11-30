"""App-declared buttons, switches, sensors and binary sensors through AppTestHarness (spec 157)."""

from collections.abc import Callable
from pathlib import Path

import pytest
from hassette_wire import ExecutionMode

from hassette import (
    App,
    AppConfig,
    AppSync,
    D,
    HassetteConfig,
    IntegrationBinarySensor,
    IntegrationButton,
    IntegrationCommandRejectedError,
    IntegrationDeclarationClosedError,
    IntegrationHandleClosedError,
    IntegrationSensor,
    IntegrationSwitch,
)
from hassette.integration.declarations import (
    UNAVAILABLE_STATE,
    CommandDispatchResult,
    EntityState,
    IntegrationPlatform,
)
from hassette.testing import AppTestHarness, HassetteHarness
from tests.support.app_staging_helpers import APP_KEY, build_config_class, stage_app

INTEGRATION_COMMIT_FILENAME = "integration_commit_app.py"


class EntitiesConfig(AppConfig):
    """Config for the entity test apps."""


class EntitiesApp(App[EntitiesConfig]):
    """Declares one of each platform; sets the sensor and the switch during init."""

    feed: IntegrationButton
    show: IntegrationSwitch
    temp: IntegrationSensor
    home: IntegrationBinarySensor

    async def on_initialize(self) -> None:
        self.presses = 0
        self.toggles: list[bool] = []
        self.init_reads: list[object] = []
        self.feed = await self.integration.add_button("feed", name="Feed", on_press=self.on_feed)
        self.show = await self.integration.add_switch("show", name="Show", on_toggle=self.on_show)
        self.temp = await self.integration.add_sensor("temp", name="Temp", unit="°C", device_class="temperature")
        self.init_reads.append(self.temp.value)
        await self.temp.set(21.5, attributes={"source": "init"})
        self.init_reads.append(self.temp.value)
        self.home = await self.integration.add_binary_sensor("home", name="Home", device_class="presence")

    async def on_feed(self) -> None:
        self.presses += 1

    async def on_show(self, on: D.SwitchCommand) -> None:
        self.toggles.append(on)
        if self.app_config.instance_name != "forgetful":
            await self.show.set(on)


def state_of(harness: AppTestHarness, key: str) -> EntityState:
    return next(entity.state for entity in harness.integration_entities if entity.declaration.key == key)


async def test_declarations_and_init_values_are_committed() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        assert [entity.declaration.key for entity in harness.integration_entities] == ["feed", "home", "show", "temp"]
        assert state_of(harness, "temp") == EntityState(21.5, {"source": "init"})
        assert state_of(harness, "home") == EntityState(None, {})
        assert harness.app.home.is_on is None
        assert state_of(harness, "show") == EntityState(False, {})
        assert harness.app.init_reads == [None, 21.5]


async def test_button_press_runs_handler_registered_as_named_listener() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        await harness.simulate_button_press("feed")
        assert harness.app.presses == 1
        names = {listener.identity.name for listener in harness.bus.get_listeners()}
        assert {"integration.button.feed", "integration.switch.show"} <= names


async def test_switch_toggle_passes_value_and_handler_sets_state() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        await harness.simulate_switch_toggle("show", True)
        assert harness.app.toggles == [True]
        assert harness.app.show.is_on
        assert state_of(harness, "show").value is True


async def test_switch_keeps_state_when_handler_does_not_set_it() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "forgetful"}) as harness:
        await harness.simulate_switch_toggle("show", True)
        assert harness.app.toggles == [True]
        assert not harness.app.show.is_on


async def test_simulating_an_undeclared_key_raises() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        with pytest.raises(IntegrationCommandRejectedError, match="declared no such entity") as exc_info:
            await harness.simulate_switch_toggle("feed", True)
        assert exc_info.value.reason is CommandDispatchResult.NOT_DECLARED
        assert (exc_info.value.key, exc_info.value.platform) == ("feed", IntegrationPlatform.SWITCH)


async def test_a_press_after_the_instance_stopped_raises() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        await harness.app.shutdown()
        with pytest.raises(IntegrationCommandRejectedError, match="isn't running") as press_info:
            await harness.simulate_button_press("feed")
        with pytest.raises(IntegrationCommandRejectedError, match="isn't running") as toggle_info:
            await harness.simulate_switch_toggle("show", True)
        assert press_info.value.reason is CommandDispatchResult.NOT_RUNNING
        assert toggle_info.value.reason is CommandDispatchResult.NOT_RUNNING
        assert press_info.value.instance_name == "entities"
        assert harness.app.presses == 0
        assert harness.app.toggles == []


async def test_declaring_after_the_commit_raises() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        with pytest.raises(IntegrationDeclarationClosedError):
            await harness.app.integration.add_sensor("late", name="Late")


async def test_set_replaces_attributes_and_identical_set_writes_nothing() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        service = harness.require_harness().integration_service
        await harness.app.temp.set(22, attributes={"x": 1})
        revision = service.entity_revision
        await harness.app.temp.set(22, attributes={"x": 1})
        assert service.entity_revision == revision
        await harness.app.temp.set(23)
        assert service.entity_revision == revision + 1
        assert harness.app.temp.state == EntityState(23, {})


async def test_binary_sensor_set_on_off_and_unknown() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        home = harness.app.home
        await home.set(True, attributes={"since": "08:00"})
        assert home.is_on is True
        assert state_of(harness, "home") == EntityState(True, {"since": "08:00"})
        await home.set(False)
        assert home.is_on is False
        await home.set(None)
        assert home.is_on is None
        with pytest.raises(ValueError, match="takes a bool or None"):
            await home.set("on")  # pyright: ignore[reportArgumentType]
        assert home.is_on is None


async def test_set_unavailable_clears_the_state_and_set_makes_it_available() -> None:
    """Spec 162 D1: a value-less state; a repeat writes nothing; ``set()`` clears it, even ``set(None)``."""
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        service = harness.require_harness().integration_service
        temp = harness.app.temp
        await temp.set_unavailable()
        assert temp.is_unavailable
        assert not temp.is_unknown
        assert temp.value is None
        assert temp.attributes == {}
        assert state_of(harness, "temp") == UNAVAILABLE_STATE
        revision = service.entity_revision
        await temp.set_unavailable()
        assert service.entity_revision == revision
        await temp.set(21.5, attributes={"source": "init"})
        assert not temp.is_unavailable
        assert temp.state == EntityState(21.5, {"source": "init"})
        await temp.set_unavailable()
        await temp.set(None)
        assert temp.is_unknown
        assert not temp.is_unavailable


async def test_switch_can_be_unknown_or_unavailable() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        show = harness.app.show
        await show.set(True)
        await show.set(None)
        assert show.is_unknown
        assert show.is_on is False
        await show.set_unavailable()
        assert show.is_unavailable
        assert show.is_on is False
        await harness.app.home.set_unavailable()
        assert harness.app.home.is_on is None
        assert harness.app.home.is_unavailable


class UnavailableAtInitApp(App[EntitiesConfig]):
    """Marks a sensor unavailable during initialization and declares a switch that starts unknown."""

    async def on_initialize(self) -> None:
        self.temp = await self.integration.add_sensor("temp", name="Temp", unit="°C")
        await self.temp.set(20)
        await self.temp.set_unavailable()
        self.init_unavailable = self.temp.is_unavailable
        self.show = await self.integration.add_switch("show", name="Show", on_toggle=self.on_show, initial=None)

    async def on_show(self) -> None:
        pass


async def test_set_unavailable_during_init_is_committed() -> None:
    async with AppTestHarness(UnavailableAtInitApp, config={"instance_name": "init_unavailable"}) as harness:
        assert harness.app.init_unavailable
        assert state_of(harness, "temp") == UNAVAILABLE_STATE
        assert harness.app.show.is_unknown


async def test_set_unavailable_after_the_instance_stopped_raises() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        temp = harness.app.temp
        await harness.app.shutdown()
        with pytest.raises(IntegrationHandleClosedError):
            await temp.set_unavailable()


async def test_rejected_value_leaves_state_unchanged() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        with pytest.raises(ValueError, match="numeric sensor"):
            await harness.app.temp.set("hot")
        with pytest.raises(ValueError, match="takes a bool"):
            await harness.app.show.set(1)  # pyright: ignore[reportArgumentType]
        assert harness.app.temp.value == 21.5


async def test_set_after_the_instance_stopped_raises() -> None:
    async with AppTestHarness(EntitiesApp, config={"instance_name": "entities"}) as harness:
        temp = harness.app.temp
        await harness.app.shutdown()
        with pytest.raises(IntegrationHandleClosedError):
            await temp.set(30)
        with pytest.raises(IntegrationHandleClosedError, match=r"Cannot use 'temp'.*has stopped or its declarations"):
            _ = temp.value


class BadDeclarationsApp(App[EntitiesConfig]):
    """Records the error each invalid declaration raises at the call."""

    async def on_initialize(self) -> None:
        self.errors: list[str] = []
        await self.integration.add_sensor("dup", name="Dup")
        for call in (
            lambda: self.integration.add_button("dup", name="Dup", on_press=self.noop),
            lambda: self.integration.add_button("Bad-Key", name="Bad", on_press=self.noop),
            lambda: self.integration.add_switch("s", name="S", on_toggle=self.noop, default_entity_id="button.s"),
            lambda: self.integration.add_sensor("e", name="E", device_class="enum"),
            lambda: self.integration.add_button("b", name="B", on_press=self.noop, entity_category="system"),
            lambda: self.integration.add_sensor("i", name="I", icon="cat"),
            lambda: self.integration.add_binary_sensor("bs", name="BS", device_class="temperature"),
        ):
            try:
                call()
            except ValueError as exc:
                self.errors.append(str(exc))

    async def noop(self) -> None:
        pass


async def test_invalid_declarations_raise_at_the_call() -> None:
    async with AppTestHarness(BadDeclarationsApp, config={"instance_name": "bad"}) as harness:
        errors = harness.app.errors
        assert len(errors) == 7
        assert "already declared" in errors[0]
        assert "Bad-Key" in errors[1]
        assert "default_entity_id" in errors[2]
        assert "needs options" in errors[3]
        assert "entity_category" in errors[4]
        assert "icon" in errors[5]
        assert "binary sensor 'bs' has unknown device_class" in errors[6]
        assert [entity.declaration.key for entity in harness.integration_entities] == ["dup"]


class SyncEntitiesApp(AppSync[EntitiesConfig]):
    """Declares and sets through the sync facade."""

    def on_initialize_sync(self) -> None:
        self.mode = self.integration.sync.add_sensor("mode", name="Mode", device_class="enum", options=["a", "b"])
        self.integration.sync.set(self.mode, "b")
        self.flag = self.integration.sync.add_binary_sensor("flag", name="Flag")
        self.integration.sync.set(self.flag, True)
        self.gone = self.integration.sync.add_sensor("gone", name="Gone")
        self.integration.sync.set_unavailable(self.gone)


async def test_sync_facade_declares_and_sets() -> None:
    async with AppTestHarness(SyncEntitiesApp, config={"instance_name": "sync_entities"}) as harness:
        assert state_of(harness, "mode").value == "b"
        assert state_of(harness, "flag").value is True
        assert state_of(harness, "gone") == UNAVAILABLE_STATE


class QueuedButtonApp(App[EntitiesConfig]):
    """Declares a button with a non-default execution mode."""

    async def on_initialize(self) -> None:
        self.feed = await self.integration.add_button("feed", name="Feed", on_press=self.on_feed, mode="queued")

    async def on_feed(self) -> None:
        pass


async def test_button_mode_reaches_its_listener() -> None:
    async with AppTestHarness(QueuedButtonApp, config={"instance_name": "queued"}) as harness:
        assert harness.app.feed.subscription.listener.options.mode is ExecutionMode.QUEUED


def write_integration_commit_app(app_dir: Path) -> None:
    source = Path(__file__).parents[1] / "data" / "apps" / "integration_commit_app.py"
    (app_dir / INTEGRATION_COMMIT_FILENAME).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


async def test_harness_reset_keeps_re_bootstrapped_apps_entities_and_ownership(
    hassette_harness: Callable[[HassetteConfig], HassetteHarness], tmp_path: Path
) -> None:
    staged = stage_app(
        tmp_path,
        writer=write_integration_commit_app,
        filename=INTEGRATION_COMMIT_FILENAME,
        class_name="IntegrationCommitApp",
        module_name="integration_commit_app",
    )
    config = build_config_class(toml_file=staged.toml_file, env_files=[], scratch_dir=tmp_path / "data")()
    async with hassette_harness(config).with_app_handler().with_integration() as harness:
        service = harness.integration_service

        await harness.reset()

        [app] = [a for a in harness.app_handler.registry.all_apps() if a.app_key == APP_KEY]
        event = service.admit_command(APP_KEY, app.instance_name, "temp", IntegrationPlatform.SENSOR, None)
        assert not isinstance(event, CommandDispatchResult)
        assert [e.declaration.key for e in service.entities(APP_KEY, app.instance_name)] == ["temp"]
