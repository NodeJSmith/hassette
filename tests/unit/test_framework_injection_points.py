"""Unit tests for framework injection points added for AppTestHarness.

Tests targeted changes to core framework classes:
1. context.set_global_hassette() returns Token[Hassette] | None
2. App api_factory constructor parameter controls which Api subclass is created
3. HassetteHarness.seed_state() acquires write lock with timeout and inserts state
4. TaskBucket exception recorder list — install/uninstall semantics
"""

import asyncio
import contextlib
import gc
import threading
import weakref
from contextvars import ContextVar, Token
from pathlib import Path
from typing import ClassVar
from unittest.mock import Mock, patch

import pytest
from fair_async_rlock import FairAsyncRLock

import hassette.context as ctx_module
import tests.unit.test_framework_injection_points as _this_module
from hassette.api import Api
from hassette.app import App, AppConfig
from hassette.context import (
    HASSETTE_INSTANCE as HASSETTE_INSTANCE,
)
from hassette.context import set_global_hassette
from hassette.core.state_proxy import StateProxy
from hassette.events import HassContextDict, HassStateDict
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready
from hassette.testing import AppConfigurationError, HassetteHarness, make_test_config
from hassette.testing._harness_support import Timeouts
from hassette.testing.app_harness import get_hermetic_subclass, make_hermetic_config
from tests.support.mock_hassette import make_mock_hassette

TEST_CONTEXT: HassContextDict = {"id": "test", "parent_id": None, "user_id": None}


class _HermeticApp(App):
    """App class passed to make_hermetic_config; only its name appears in errors."""


def sensor_temp_state() -> HassStateDict:
    """A fresh minimal state dict for sensor.temp."""
    return {"entity_id": "sensor.temp", "state": "25", "attributes": {}, "context": TEST_CONTEXT}


def build_mock_hassette():
    hassette = make_mock_hassette(
        sealed=False,
        logging={"log_level": "DEBUG", "apps": "DEBUG"},
    )
    hassette.task_bucket = Mock()
    hassette.task_bucket.spawn = Mock()
    return hassette


@pytest.fixture(autouse=False)
def clean_hassette_context():
    """Temporarily replace HASSETTE_INSTANCE with a fresh placeholder for tests.

    Since ContextVar has no way to "unset" once set, we use a module-level
    patch approach: monkeypatch hassette.context to use temporary ContextVars
    so tests run against a clean slate.
    """
    # Replace the module-level ContextVars with fresh ones
    _orig_instance = ctx_module.HASSETTE_INSTANCE
    _orig_location = ctx_module.HASSETTE_SET_LOCATION

    _fresh_instance: ContextVar = ContextVar("HASSETTE_INSTANCE")
    _fresh_location: ContextVar = ContextVar("HASSETTE_SET_LOCATION", default=None)

    ctx_module.HASSETTE_INSTANCE = _fresh_instance  # pyright: ignore[reportAttributeAccessIssue]
    ctx_module.HASSETTE_SET_LOCATION = _fresh_location  # pyright: ignore[reportAttributeAccessIssue]

    # Also patch the name imported in the test module itself
    _orig_test_instance = _this_module.HASSETTE_INSTANCE
    _this_module.HASSETTE_INSTANCE = _fresh_instance  # pyright: ignore[reportAttributeAccessIssue]

    yield _fresh_instance

    # Restore originals
    ctx_module.HASSETTE_INSTANCE = _orig_instance  # pyright: ignore[reportAttributeAccessIssue]
    ctx_module.HASSETTE_SET_LOCATION = _orig_location  # pyright: ignore[reportAttributeAccessIssue]
    _this_module.HASSETTE_INSTANCE = _orig_test_instance  # pyright: ignore[reportAttributeAccessIssue]


class TestSetGlobalHassetteReturnsToken:
    """set_global_hassette() returns a Token[Hassette] so callers can reset it."""

    def test_returns_token_on_first_set(self, clean_hassette_context) -> None:
        """Calling set_global_hassette with a new instance returns a Token."""
        hassette = build_mock_hassette()
        fresh_instance = clean_hassette_context  # the fresh ContextVar

        result = set_global_hassette(hassette)

        assert result is not None
        assert isinstance(result, Token)

        # Clean up: reset the ContextVar using the returned token
        fresh_instance.reset(result)

    def test_returned_token_can_reset_contextvar(self, clean_hassette_context) -> None:
        """The returned token restores the ContextVar to its pre-set state."""
        hassette = build_mock_hassette()
        fresh_instance = clean_hassette_context

        token = set_global_hassette(hassette)
        assert token is not None

        # After setting, the ContextVar holds hassette
        assert fresh_instance.get(None) is hassette

        # Resetting with the token clears the ContextVar
        fresh_instance.reset(token)
        assert fresh_instance.get(None) is None

    def test_same_instance_returns_none(self, clean_hassette_context) -> None:
        """When the same instance is already set, returns None (early-return path)."""
        hassette = build_mock_hassette()
        fresh_instance = clean_hassette_context

        first_token = set_global_hassette(hassette)
        assert first_token is not None

        # Setting the same instance again returns None
        second_result = set_global_hassette(hassette)
        assert second_result is None

        # Clean up
        fresh_instance.reset(first_token)


class TestHarnessTeardownClearsSingletonOnError:
    """Harness teardown clears the global Hassette singleton even when teardown raises.

    Regression for #1059. An exception escaping ``HassetteHarness.stop()`` before the contextvar
    reset leaks HASSETTE_INSTANCE, so every later test sharing the process fails with "Hassette
    instance is already set". The reset must run in a ``finally`` so it survives any escape.
    """

    async def test_singleton_reset_runs_when_teardown_raises(
        self, tmp_path: Path, clean_hassette_context, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fresh_instance = clean_hassette_context  # the isolated HASSETTE_INSTANCE ContextVar

        config = make_test_config(data_dir=tmp_path)
        harness = HassetteHarness(config, skip_global_set=False)
        harness.with_bus().with_scheduler().with_state_proxy().with_state_registry()

        await harness.start()
        # The harness set the global singleton on the isolated contextvar.
        assert fresh_instance.get(None) is harness.hassette

        class _TeardownBoom(BaseException):
            """A BaseException bypasses stop()'s ``except Exception`` collectors, which would
            otherwise stash the error and re-raise it as an ExceptionGroup only after the reset
            has already run. It escapes the teardown body mid-flight instead — the case the
            ``finally`` exists to cover.
            """

        async def _boom() -> None:
            raise _TeardownBoom("forced teardown failure after children stopped")

        # Inject an escape into the teardown body, after children are cleanly stopped. The
        # ``finally`` around the reset must clear HASSETTE_INSTANCE regardless of the escape.
        monkeypatch.setattr(harness._exit_stack, "aclose", _boom)

        with pytest.raises(_TeardownBoom):
            await harness.stop()

        # Core invariant: the singleton was reset despite the teardown failure.
        assert fresh_instance.get(None) is None


class TestAppApiFactory:
    """App api_factory constructor parameter controls which resource class is used for api."""

    def test_default_uses_api_class(self) -> None:
        """When api_factory is not passed, App.__init__ creates an Api instance."""

        class _TestConfig(AppConfig):
            model_config: ClassVar[dict[str, str]] = {"env_prefix": "test_wp01_default_"}

        class _TestApp(App[_TestConfig]):
            pass

        hassette = build_mock_hassette()
        config = _TestConfig(instance_name="test")

        original_add_child = Resource.add_child

        created_classes: list[type] = []

        def spy_add_child(self, cls, *args, **kwargs):  # pyright: ignore[reportUnknownParameterType]
            created_classes.append(cls)
            return original_add_child(self, cls, *args, **kwargs)

        with patch.object(Resource, "add_child", spy_add_child):
            _TestApp(hassette, app_config=config, app_key="test_app")

        assert Api in created_classes, f"Expected Api to be created, got: {created_classes}"

    def test_custom_factory_is_used(self) -> None:
        """When api_factory is passed, App.__init__ uses it instead of Api."""

        class _TestConfig(AppConfig):
            model_config: ClassVar[dict[str, str]] = {"env_prefix": "test_wp01_custom_"}

        class _FakeApi(Resource):
            """Test double for Api."""

            async def on_initialize(self) -> None:
                mark_ready(self, reason="FakeApi initialized")

        class _TestApp(App[_TestConfig]):
            pass

        hassette = build_mock_hassette()
        config = _TestConfig(instance_name="test")

        original_add_child = Resource.add_child
        created_classes: list[type] = []

        def spy_add_child(self, cls, *args, **kwargs):  # pyright: ignore[reportUnknownParameterType]
            created_classes.append(cls)
            return original_add_child(self, cls, *args, **kwargs)

        with patch.object(Resource, "add_child", spy_add_child):
            app = _TestApp(hassette, app_config=config, app_key="test_app", api_factory=_FakeApi)

        assert _FakeApi in created_classes, f"Expected _FakeApi, got: {created_classes}"
        assert Api not in created_classes, "Api should not be created when api_factory is passed"
        assert isinstance(app.api, _FakeApi)


class TestHarnessSeedState:
    """HassetteHarness.seed_state() writes to the StateProxy cache under the lock."""

    def make_harness_with_proxy(self, tmp_path: Path) -> tuple[HassetteHarness, StateProxy]:
        """Build a HassetteHarness with a minimal StateProxy (no full lifecycle)."""
        config = make_test_config(data_dir=tmp_path)
        harness = HassetteHarness(config, skip_global_set=True)

        # Install a minimal StateProxy directly on the mock hassette
        proxy = object.__new__(StateProxy)
        proxy.states = {}  # pyright: ignore[reportAttributeAccessIssue]
        proxy.lock = FairAsyncRLock()  # pyright: ignore[reportAttributeAccessIssue]
        proxy.hassette = harness.hassette  # pyright: ignore[reportAttributeAccessIssue]
        harness.hassette._state_proxy = proxy

        return harness, proxy

    async def test_harness_seed_state_writes_to_proxy(self, tmp_path: Path) -> None:
        """seed_state inserts a copy of the state dict into StateProxy.states."""
        harness, proxy = self.make_harness_with_proxy(tmp_path)

        state_dict: HassStateDict = {
            "entity_id": "light.kitchen",
            "state": "on",
            "attributes": {"brightness": 255},
            "last_updated": "1970-01-01T00:00:00+00:00",
            "last_changed": "1970-01-01T00:00:00+00:00",
            "context": TEST_CONTEXT,
        }

        await harness.seed_state("light.kitchen", state_dict)

        assert "light.kitchen" in proxy.states  # pyright: ignore[reportAttributeAccessIssue]
        stored = proxy.states["light.kitchen"]  # pyright: ignore[reportAttributeAccessIssue]
        assert stored == state_dict
        assert stored is not state_dict

    async def test_harness_seed_state_does_not_share_the_callers_dict(self, tmp_path: Path) -> None:
        """Editing a dict after seeding it changes nothing in the cache until it is seeded again."""
        harness, proxy = self.make_harness_with_proxy(tmp_path)
        state_dict: HassStateDict = {
            "entity_id": "light.kitchen",
            "state": "on",
            "attributes": {"brightness": 255},
            "context": TEST_CONTEXT,
        }

        await harness.seed_state("light.kitchen", state_dict)
        first = proxy.states["light.kitchen"]  # pyright: ignore[reportAttributeAccessIssue]
        state_dict["state"] = "off"
        state_dict["attributes"]["brightness"] = 10

        assert first["state"] == "on"
        assert first["attributes"]["brightness"] == 255

        await harness.seed_state("light.kitchen", state_dict)

        second = proxy.states["light.kitchen"]  # pyright: ignore[reportAttributeAccessIssue]
        assert second["state"] == "off"
        assert second["attributes"]["brightness"] == 10
        assert second is not first

    async def test_harness_seed_state_overwrites_existing(self, tmp_path: Path) -> None:
        """seed_state replaces any existing entry for the entity."""
        harness, proxy = self.make_harness_with_proxy(tmp_path)

        old_dict: HassStateDict = {
            "entity_id": "light.kitchen",
            "state": "off",
            "attributes": {},
            "context": TEST_CONTEXT,
        }
        new_dict: HassStateDict = {
            "entity_id": "light.kitchen",
            "state": "on",
            "attributes": {},
            "context": TEST_CONTEXT,
        }

        proxy.states["light.kitchen"] = old_dict  # pyright: ignore[reportAttributeAccessIssue]
        await harness.seed_state("light.kitchen", new_dict)

        assert proxy.states["light.kitchen"] == new_dict  # pyright: ignore[reportAttributeAccessIssue]

    async def test_harness_seed_state_acquires_lock(self, tmp_path: Path) -> None:
        """seed_state acquires the write lock before writing."""
        harness, proxy = self.make_harness_with_proxy(tmp_path)

        lock_acquired = False
        original_lock = proxy.lock  # pyright: ignore[reportAttributeAccessIssue]

        class _SpyLock:
            """Wrapper that records whether the lock was acquired."""

            async def acquire(self) -> None:
                nonlocal lock_acquired
                lock_acquired = True
                await original_lock.acquire()

            def release(self) -> None:
                original_lock.release()

        proxy.lock = _SpyLock()  # pyright: ignore[reportAttributeAccessIssue]

        state_dict = sensor_temp_state()
        await harness.seed_state("sensor.temp", state_dict)

        assert lock_acquired, "seed_state must acquire the write lock"

    async def test_harness_seed_state_timeout_on_locked_proxy(self, tmp_path: Path) -> None:
        """seed_state raises TimeoutError when lock cannot be acquired within timeout."""
        harness, proxy = self.make_harness_with_proxy(tmp_path)

        lock_held = asyncio.Event()
        release_gate = asyncio.Event()

        async def _hold_lock() -> None:
            async with proxy.lock:  # pyright: ignore[reportAttributeAccessIssue]
                lock_held.set()
                with contextlib.suppress(asyncio.CancelledError):
                    await release_gate.wait()

        task = asyncio.create_task(_hold_lock())
        await lock_held.wait()

        state_dict = sensor_temp_state()

        try:
            with (
                patch.object(Timeouts, "STATE_SEED_LOCK", 0.05),
                pytest.raises(TimeoutError, match="seed_state"),
            ):
                await harness.seed_state("sensor.temp", state_dict)
        finally:
            release_gate.set()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def test_harness_seed_state_does_not_call_mark_ready(self, tmp_path: Path) -> None:
        """seed_state must NOT call mark_ready() — lifecycle is separate from seeding."""
        harness, _proxy = self.make_harness_with_proxy(tmp_path)

        # mark_ready() is a module-level function (hassette.resources.lifecycle), not a
        # method — patch it at the call site (state_proxy.py) rather than reassigning an
        # instance attribute, since StateProxy calls the free function directly.
        with patch("hassette.core.state_proxy.mark_ready") as mock_mark_ready:
            state_dict = sensor_temp_state()
            await harness.seed_state("sensor.temp", state_dict)

            mock_mark_ready.assert_not_called()


class TestHermeticConfig:
    """make_hermetic_config(): per-call input isolation and one reusable hermetic subclass per config class."""

    def test_hermetic_config_produces_validated_instance(self) -> None:
        """make_hermetic_config returns a validated AppConfig instance for valid input."""

        class _Cfg(AppConfig):
            pass

        result = make_hermetic_config(_HermeticApp, _Cfg, {"instance_name": "test"})
        assert isinstance(result, _Cfg)
        assert result.instance_name == "test"

    def test_hermetic_config_raises_for_invalid(self) -> None:
        """make_hermetic_config raises AppConfigurationError when validation fails."""

        class _RequiredCfg(AppConfig):
            must_be_present: str

        with pytest.raises(AppConfigurationError) as exc_info:
            make_hermetic_config(_HermeticApp, _RequiredCfg, {"instance_name": "test"})

        assert exc_info.value.original_error is not None

    def test_hermetic_subclass_is_reused(self) -> None:
        """Repeated builds of one config class reuse a single hermetic subclass."""

        class _CacheCfg(AppConfig):
            pass

        make_hermetic_config(_HermeticApp, _CacheCfg, {"instance_name": "a"})
        first_subclass = get_hermetic_subclass(_CacheCfg)
        make_hermetic_config(_HermeticApp, _CacheCfg, {"instance_name": "b"})

        assert get_hermetic_subclass(_CacheCfg) is first_subclass
        assert len(_CacheCfg.__subclasses__()) == 1

    def test_hermetic_subclass_is_not_inherited_by_config_subclasses(self) -> None:
        """A config subclass gets its own hermetic subclass instead of reusing its parent's."""

        class _ParentCfg(AppConfig):
            pass

        class _ChildCfg(_ParentCfg):
            child_field: str = "child"

        parent_hermetic = get_hermetic_subclass(_ParentCfg)
        child = make_hermetic_config(_HermeticApp, _ChildCfg, {"instance_name": "c"})

        assert get_hermetic_subclass(_ChildCfg) is not parent_hermetic
        assert isinstance(child, _ChildCfg)
        assert child.child_field == "child"

    def test_test_config_reload_replays_its_own_values(self, tmp_path: Path) -> None:
        """Reloading a make_test_config config keeps its own values, even after another config was built."""
        config = make_test_config(data_dir=tmp_path, base_url="http://first.invalid:8123")
        make_test_config(data_dir=tmp_path, base_url="http://second.invalid:8123")

        config.reload()

        assert config.base_url == "http://first.invalid:8123"

    def test_hermetic_build_does_not_keep_config_class_alive(self) -> None:
        """A config class defined in a test is collected after use, so the subclass cache can't grow unbounded."""

        def build_and_drop() -> weakref.ref[type[AppConfig]]:
            class _TransientCfg(AppConfig):
                pass

            make_hermetic_config(_HermeticApp, _TransientCfg, {"instance_name": "t"})
            return weakref.ref(_TransientCfg)

        ref = build_and_drop()
        gc.collect()

        assert ref() is None

    def test_hermetic_config_different_dicts_per_call(self) -> None:
        """Repeated calls with different config dicts each produce the correct validated instance."""

        class _MultiCfg(AppConfig):
            instance_name: str = "default"

        r1 = make_hermetic_config(_HermeticApp, _MultiCfg, {"instance_name": "first"})
        r2 = make_hermetic_config(_HermeticApp, _MultiCfg, {"instance_name": "second"})

        assert r1.instance_name == "first"
        assert r2.instance_name == "second"

    def test_hermetic_config_inputs_stay_separate_across_threads(self) -> None:
        """A construction paused in one thread still validates its own input after another thread builds."""
        first_entered = threading.Event()
        second_done = threading.Event()
        first_thread_name = "first-builder"

        class _ThreadedCfg(AppConfig):
            marker: str = ""

            def __init__(self, **data: object) -> None:
                # Pause the first thread after its input is handed over but before validation reads it.
                if threading.current_thread().name == first_thread_name:
                    first_entered.set()
                    second_done.wait(timeout=5)
                super().__init__(**data)  # pyright: ignore[reportArgumentType]

        results: dict[str, str] = {}

        def build_first() -> None:
            cfg = make_hermetic_config(_HermeticApp, _ThreadedCfg, {"instance_name": "first", "marker": "first"})
            results["first"] = cfg.marker  # pyright: ignore[reportAttributeAccessIssue]

        thread = threading.Thread(target=build_first, name=first_thread_name)
        thread.start()
        try:
            assert first_entered.wait(timeout=5), "first construction never started"
            second = make_hermetic_config(_HermeticApp, _ThreadedCfg, {"instance_name": "second", "marker": "second"})
        finally:
            second_done.set()
            thread.join(timeout=5)

        assert second.marker == "second"  # pyright: ignore[reportAttributeAccessIssue]
        assert results == {"first": "first"}
