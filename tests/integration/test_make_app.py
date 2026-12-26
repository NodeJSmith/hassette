"""``hassette.testing.make_app``: a real app, doubles for its collaborators, no lifecycle (spec 181)."""

import asyncio
import copy
import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager
from itertools import islice
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, NonCallableMagicMock, call, seal

import pytest
from hassette_wire import ResourceStatus
from whenever import Instant

from hassette import App, AppConfig, AppSync
from hassette.api import Api
from hassette.bus import Bus, Subscription
from hassette.integration import (
    Integration,
    IntegrationBinarySensor,
    IntegrationButton,
    IntegrationSensor,
    IntegrationSwitch,
    IntegrationSyncFacade,
)
from hassette.models import entities
from hassette.models.entities import BaseEntity
from hassette.models.states import LightState
from hassette.resources.base import Resource
from hassette.scheduler import Job, Scheduler
from hassette.state_manager import StateManager
from hassette.store import AsyncStore
from hassette.testing import AppConfigurationError, AppTestHarness, make_app
from hassette.utils import date_utils
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

START = Instant.from_utc(2026, 1, 2, 3, 4, 5)
CONFIG = {"instance_name": "lights"}
AWAITABLE_ANNOTATIONS = ("Coroutine", "Awaitable")
DOUBLED = {"api": Api, "bus": Bus, "scheduler": Scheduler, "integration": Integration}

STATEFUL_KINDS = ("sensor", "binary_sensor", "switch")
HANDLE_CLASSES = (Job, Subscription, IntegrationButton, IntegrationSwitch, IntegrationSensor, IntegrationBinarySensor)


class LightsConfig(AppConfig):
    light: str = "light.kitchen"


class LightsApp(App[LightsConfig]):
    initialized = False

    async def on_initialize(self) -> None:
        self.initialized = True

    async def switch_on(self) -> None:
        await self.api.turn_on(self.app_config.light)

    async def watch(self) -> None:
        self.bus.on_state_change(self.app_config.light, handler=self.switch_on, name="watch")
        self.scheduler.run_in(self.switch_on, 5, name="later")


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

        app.bus.on_state_change.assert_called_once()  # pyright: ignore[reportAttributeAccessIssue]
        app.scheduler.run_in.assert_called_once_with(app.switch_on, 5, name="later")  # pyright: ignore[reportAttributeAccessIssue]
        app.api.turn_on.assert_awaited_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]


async def test_doubles_reject_calls_the_real_class_would() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        with pytest.raises(AttributeError):
            app.api.turn_lights_on("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            app.scheduler.run_in(app.switch_on, 5)  # pyright: ignore[reportCallIssue]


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


async def test_child_doubles_keep_stubs_and_report_to_the_parent() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        sentinel = MagicMock()
        app.api.get_state.return_value = sentinel  # pyright: ignore[reportAttributeAccessIssue]
        assert app.api.get_state is app.api.get_state
        assert await app.api.get_state("light.kitchen") is sentinel
        app.api.sync.turn_on("light.kitchen")
        assert app.api.mock_calls == [call.get_state("light.kitchen"), call.sync.turn_on("light.kitchen")]  # pyright: ignore[reportAttributeAccessIssue]


async def test_child_reset_mock_resets_the_method_and_facade_doubles() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        await app.api.turn_on("light.kitchen")
        app.api.sync.helpers.list("input_boolean")
        app.bus.on_state_change("light.kitchen", handler=app.remember, name="seen")
        app.api.reset_mock()  # pyright: ignore[reportAttributeAccessIssue]
        app.bus.reset_mock()  # pyright: ignore[reportAttributeAccessIssue]
        app.api.turn_on.assert_not_awaited()  # pyright: ignore[reportAttributeAccessIssue]
        app.api.sync.helpers.list.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]
        app.bus.on_state_change.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]
        assert app.api.mock_calls == []  # pyright: ignore[reportAttributeAccessIssue]


async def test_sealed_doubles_keep_their_attributes_and_reject_new_ones() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        for double in (app.api, app.bus, app.states):
            seal(double)
        await app.api.turn_on("light.kitchen")
        app.states.light.get("light.kitchen")
        with pytest.raises(AttributeError):
            _ = app.bus.not_a_bus_method  # pyright: ignore[reportAttributeAccessIssue]


async def test_sealing_reaches_doubles_built_after_the_seal() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        seal(app.scheduler)
        seal(app.states)
        app.scheduler.sync.run_in(app.remember, 5, name="later")  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(AttributeError):
            app.scheduler.sync.not_a_facade_method = 1  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(AttributeError):
            app.states.light.not_a_domain_method = 1  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(AttributeError):
            app.states[LightState].not_a_domain_method = 1  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize("touched", [True, False])
async def test_deleted_attributes_stay_deleted(touched: bool) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        if touched:
            _ = app.api.get_state, app.api.sync, app.states.light
        del app.api.get_state
        del app.api.sync
        del app.states.light  # pyright: ignore[reportAttributeAccessIssue]
        assert not hasattr(app.api, "get_state")
        assert not hasattr(app.api, "sync")
        assert not hasattr(app.states, "light")


def plain_defs_returning_awaitables(cls: type) -> list[str]:
    """Public plain ``def``s of ``cls`` annotated to return an awaitable; autospec can't make those ``AsyncMock``s."""
    return [
        name
        for name, member in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
        and not inspect.iscoroutinefunction(member)
        and any(kind in str(inspect.signature(member).return_annotation) for kind in AWAITABLE_ANNOTATIONS)
    ]


def walk_doubles(real: Resource, double: object, path: str) -> Iterator[tuple[str, Resource, object]]:
    """``(path, real, double)`` for ``real`` and every child resource under it, each paired with its double.

    A child is found through the public attribute of its parent that holds it, the way app code reaches it. This
    looks through ``dir`` (properties included), not ``vars`` as ``build_attribute_double`` does, so a child exposed
    some other way shows up here without a matching double. A child no public attribute holds fails outright.
    """
    yield path, real, double
    for child in real.children:
        names = [name for name in dir(real) if not name.startswith("_") and getattr(real, name, None) is child]
        assert names, f"{path} has a {type(child).__name__} child that no public attribute holds"
        yield from walk_doubles(child, getattr(double, names[0]), f"{path}.{names[0]}")


async def test_every_child_resource_has_a_specced_double() -> None:
    async with make_app(SyncLightsApp, CONFIG) as app:
        for attr, cls in DOUBLED.items():
            # app.children still holds the real collaborators the doubles replaced.
            real = next(child for child in app.children if type(child) is cls)
            for path, real_child, double in walk_doubles(real, getattr(app, attr), f"app.{attr}"):
                assert isinstance(double, NonCallableMagicMock), path
                assert isinstance(double, type(real_child)), path
                assert not plain_defs_returning_awaitables(type(real_child)), path


def handle_methods(real: Resource) -> dict[str, type]:
    """Every public method of ``real`` annotated to return a handle class, with that class."""
    by_name = {cls.__name__: cls for cls in HANDLE_CLASSES}
    found = {}
    for name, member in inspect.getmembers(type(real), inspect.isfunction):
        annotation = inspect.signature(member).return_annotation
        annotation_name = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", "")
        if not name.startswith("_") and annotation_name in by_name:
            found[name] = by_name[annotation_name]
    return found


async def test_every_registration_method_returns_a_mock_shaped_like_its_handle() -> None:
    covered = set()
    async with make_app(SyncLightsApp, CONFIG) as app:
        for attr, cls in DOUBLED.items():
            real = next(child for child in app.children if type(child) is cls)
            for path, real_child, double in walk_doubles(real, getattr(app, attr), f"app.{attr}"):
                for name, handle_cls in handle_methods(real_child).items():
                    handle = getattr(double, name).return_value
                    assert isinstance(handle, handle_cls), f"{path}.{name}"
                    with pytest.raises(AttributeError):
                        _ = handle.not_a_method
                    covered.add(f"{path}.{name}")
    # Spot checks, so an annotation the walk can't read fails here instead of dropping out of it.
    assert covered >= {
        "app.bus.on_state_change",
        "app.bus.sync.on_state_change",
        "app.scheduler.run_in",
        "app.scheduler.schedule",
        "app.scheduler.sync.run_in",
    }
    # Named by prefix, so a new add_* method whose handle class nobody listed fails here.
    for cls, path in ((Integration, "app.integration"), (IntegrationSyncFacade, "app.integration.sync")):
        declared = {name for name in dir(cls) if name.startswith("add_") and name != "add_child"}
        assert {f"{path}.{name}" for name in declared} <= covered


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize("kind", STATEFUL_KINDS)
async def test_entity_handle_writes_can_be_awaited(kind: str, sync: bool) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        integration = app.integration.sync if sync else app.integration
        kwargs = {"on_toggle": app.switch_on} if kind == "switch" else {}
        handle = getattr(integration, f"add_{kind}")("porch", name="Porch", **kwargs)
        await handle.set(True)
        await handle.set_unavailable()
        handle.set.assert_awaited_once_with(True)
        handle.set_unavailable.assert_awaited_once_with()


async def test_handles_have_the_data_attributes_of_the_real_class() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        switch = app.integration.add_switch("porch", name="Porch", on_toggle=app.switch_on)
        switch.subscription.cancel()
        assert isinstance(switch.subscription, Subscription)
        _ = switch.declaration, switch.state.value
        job = app.scheduler.run_in(app.switch_on, 5, name="later")
        _ = job.next_run, job.owner_id
        # Data attributes that hold a callable can be called.
        app.bus.on_state_change("light.porch", handler=app.switch_on, name="porch").unsubscribe()
        job.job()


async def test_each_registration_gets_its_own_handle() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        first, second, third = (app.integration.add_sensor(key, name=key) for key in ("a", "b", "c"))
        await first.set(1)
        await second.set(2)
        for handle, value in ((first, 1), (second, 2)):
            handle.set.assert_awaited_once_with(value)  # pyright: ignore[reportAttributeAccessIssue]
        third.set.assert_not_awaited()  # pyright: ignore[reportAttributeAccessIssue]


async def test_return_value_is_the_first_handle() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        job = app.scheduler.run_in(app.switch_on, 5, name="later")
        app.scheduler.run_in(app.switch_on, 5, name="other")
        job.remove()
        app.scheduler.run_in.return_value.remove.assert_called_once_with()  # pyright: ignore[reportAttributeAccessIssue]


async def test_a_tests_own_return_value_or_side_effect_wins() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        run_in: MagicMock = app.scheduler.run_in  # pyright: ignore[reportAssignmentType]
        app.scheduler.run_in(app.switch_on, 5, name="before")
        run_in.return_value = "mine"
        assert [app.scheduler.run_in(app.switch_on, 5, name=name) for name in ("a", "b")] == ["mine", "mine"]
        run_in.side_effect = ["one", "two"]
        assert [app.scheduler.run_in(app.switch_on, 5, name=name) for name in ("a", "b")] == ["one", "two"]


@pytest.mark.parametrize("target", ["integration", "add_sensor"])
@pytest.mark.parametrize("flags", [{}, {"return_value": True}, {"side_effect": True}])
async def test_reset_mock_resets_every_handle(target: str, flags: dict[str, bool]) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        handles = [app.integration.add_sensor(key, name=key) for key in ("a", "b")]
        for handle in handles:
            await handle.set(1)
        mock: MagicMock = app.integration if target == "integration" else app.integration.add_sensor  # pyright: ignore[reportAssignmentType]
        mock.reset_mock(**flags)
        for handle in handles:
            handle.set.assert_not_awaited()  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.parametrize("target", ["integration", "add_sensor"])
@pytest.mark.parametrize("flags", [{}, {"return_value": True}, {"side_effect": True}])
async def test_registrations_after_a_reset_get_new_handles(target: str, flags: dict[str, bool]) -> None:
    async with make_app(LightsApp, CONFIG) as app:
        handles = [app.integration.add_sensor(key, name=key) for key in ("a", "b")]
        mock: MagicMock = app.integration if target == "integration" else app.integration.add_sensor  # pyright: ignore[reportAssignmentType]
        mock.reset_mock(**flags)
        assert isinstance(app.integration.add_sensor.return_value, IntegrationSensor)  # pyright: ignore[reportAttributeAccessIssue]
        handles += [app.integration.add_sensor(key, name=key) for key in ("c", "d")]
        assert len({id(handle) for handle in handles}) == 4
        await handles[-1].set(1)


async def test_handles_from_a_sealed_double_are_sealed() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        seal(app.integration)
        for key in ("a", "b"):
            handle = app.integration.add_sensor(key, name=key)
            await handle.set(1)
            handle.value = 3  # pyright: ignore[reportAttributeAccessIssue]
            assert handle.value == 3
            _ = handle.is_unavailable
            with pytest.raises(AttributeError):
                handle.not_a_method = 1  # pyright: ignore[reportAttributeAccessIssue]


async def test_sealing_reaches_handles_already_returned() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        handles = [app.integration.add_sensor(key, name=key) for key in ("a", "b")]
        seal(app.integration)
        for handle in handles:
            with pytest.raises(AttributeError):
                handle.not_a_method = 1  # pyright: ignore[reportAttributeAccessIssue]


def test_entity_service_methods_are_async_so_get_entity_stubs_are_awaitable() -> None:
    entity_classes = [cls for cls in vars(entities).values() if isinstance(cls, type) and issubclass(cls, BaseEntity)]
    assert len(entity_classes) > 1
    for cls in entity_classes:
        assert not plain_defs_returning_awaitables(cls), cls.__name__


async def test_states_has_the_mock_api() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        app.states.get("light.kitchen")
        assert app.states.mock_calls == [call.get("light.kitchen")]  # pyright: ignore[reportAttributeAccessIssue]
        app.states.get.assert_called_once_with("light.kitchen")  # pyright: ignore[reportAttributeAccessIssue]


async def test_states_reset_mock_also_resets_the_domain_doubles() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        app.states.get("light.kitchen")
        app.states.light.get("light.kitchen")
        app.states[LightState].get("light.kitchen")
        app.states.reset_mock()  # pyright: ignore[reportAttributeAccessIssue]
        app.states.get.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]
        app.states.light.get.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]
        app.states[LightState].get.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]


async def test_states_reset_mock_keeps_model_access() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        before = app.states[LightState]
        app.states.reset_mock(return_value=True, side_effect=True)  # pyright: ignore[reportAttributeAccessIssue]
        assert app.states[LightState] is before
        with pytest.raises(TypeError):
            app.states[int]  # pyright: ignore[reportArgumentType]


async def test_states_is_a_state_manager_mock() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        assert isinstance(app.states, StateManager)
        assert isinstance(app.states, NonCallableMagicMock)


async def test_states_membership_and_iteration_are_configurable() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        assert LightState not in app.states
        assert list(islice(app.states, 3)) == []
        app.states.__contains__.return_value = True  # pyright: ignore[reportAttributeAccessIssue]
        app.states.__iter__.return_value = iter(["light"])  # pyright: ignore[reportAttributeAccessIssue]
        assert LightState in app.states
        assert list(islice(app.states, 3)) == ["light"]


async def test_states_methods_keep_their_signatures() -> None:
    async with make_app(LightsApp, CONFIG) as app:
        app.states.is_home.return_value = True  # pyright: ignore[reportAttributeAccessIssue]
        assert app.states.is_home("person.jessica") is True
        with pytest.raises(TypeError):
            app.states.is_home("a", "b", "c")  # pyright: ignore[reportCallIssue]


async def test_states_can_be_copied() -> None:
    # copy looks up private names on an instance __init__ hasn't run on; __getattr__ must not recurse on them.
    async with make_app(LightsApp, CONFIG) as app:
        assert copy.copy(app.states) is not app.states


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


@pytest.mark.parametrize("build", [make_app, AppTestHarness])
async def test_a_block_where_nothing_goes_wrong_logs_no_warning(
    build: Callable[..., AbstractAsyncContextManager[object]], caplog: pytest.LogCaptureFixture
) -> None:
    async with build(LightsApp, CONFIG):
        pass
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == []


async def test_clock_is_frozen_at_start() -> None:
    async with make_app(LightsApp, CONFIG, start_time=START, timezone="UTC") as app:
        first = app.now()
        await asyncio.sleep(0.01)
        assert app.now() == first
        assert first.to_instant() == START


async def test_date_utils_reads_the_frozen_clock_inside_the_block() -> None:
    async with make_app(LightsApp, CONFIG, start_time=START, timezone="UTC"):
        assert date_utils.now().to_instant() == START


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
        assert app.hassette.config.data_dir == tmp_path
        await app.store.set("kept", 1)
    async with make_app(LightsApp, CONFIG, tmp_path=tmp_path) as app:
        assert await app.store.get("kept") == 1


async def test_tasks_are_cancelled_before_the_store_closes() -> None:
    started = asyncio.Event()
    written: list[bool] = []

    async def write_on_cancel(app: LightsApp) -> None:
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            await app.store.set("cancelled", True)
            written.append(True)

    async with make_app(LightsApp, CONFIG) as app:
        app.task_bucket.spawn(write_on_cancel(app), name="write_on_cancel")
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert written == [True]


async def test_tasks_are_cancelled_even_after_the_test_reassigns_task_bucket() -> None:
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    async with make_app(LightsApp, CONFIG) as app:
        task = app.task_bucket.spawn(forever(), name="forever")
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        app.task_bucket = MagicMock()
    assert task.cancelled()


async def test_task_bucket_runs_work_and_is_cancelled_on_exit() -> None:
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    async with make_app(LightsApp, CONFIG) as app:
        task = app.task_bucket.spawn(forever(), name="forever")
        assert await app.task_bucket.run_in_thread(lambda: 2 + 2) == 4
        await asyncio.wait_for(started.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
    assert task.cancelled()


async def spawn_and_drop_a_failing_task(*, then_raise: BaseException | None = None) -> None:
    """Spawn a task that raises and drop it, as app code does, then raise ``then_raise`` from the block if given.

    A task the test still holds isn't reported, so the task isn't kept.
    """
    ran = asyncio.Event()

    async def boom() -> None:
        ran.set()
        raise ValueError("spawned boom")

    async with make_app(LightsApp, CONFIG) as app:
        app.task_bucket.spawn(boom(), name="boom")
        await asyncio.wait_for(ran.wait(), timeout=HANG_GUARD_TIMEOUT_SECONDS)
        if then_raise is not None:
            raise then_raise


async def test_a_spawned_task_failure_fails_the_block() -> None:
    with pytest.raises(ValueError, match="spawned boom"):
        await spawn_and_drop_a_failing_task()


async def test_block_exception_carries_spawned_task_failures_as_notes() -> None:
    with pytest.raises(KeyError) as exc_info:
        await spawn_and_drop_a_failing_task(then_raise=KeyError("block"))
    assert any("spawned boom" in note for note in exc_info.value.__notes__)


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
