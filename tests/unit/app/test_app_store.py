"""Unit tests for App/AppSync store wiring (design/specs/013-resource-store-redesign).

Verifies:
- store_key defaults to `{app_key}/{instance_name}` and can be overridden via AppManifest.store_key
- different instance names produce different store directories/db paths
- the store closes after the app's children stop (not in cleanup()), bounded, with a close failure making the
  outcome FAILED; it is force-closed instead when a child's work may still be running
- the framework-owned _framework_before_hooks() step initializes the store for App and AppSync
- default_store_ttl resolution chain: class attribute -> HassetteConfig.default_store_ttl -> None
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

import hassette.app.app as app_module
from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.config.classes import AppManifest
from hassette.resources.base import Resource
from hassette.resources.shutdown_deadline import CLEANUP_SECONDS
from hassette.resources.shutdown_outcome import ShutdownOutcome, ShutdownResult
from hassette.store import AsyncStore
from tests.support.factories import make_bare_app, make_sync_executor
from tests.support.fixtures import TEST_SYNC_EXECUTOR_SHUTDOWN_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette


def _make_manifest(tmp_path: Path, *, app_key: str = "kitchen_lights", store_key: str = "") -> AppManifest:
    return AppManifest(
        app_key=app_key,
        filename=f"{app_key}.py",
        class_name="KitchenLights",
        app_dir=tmp_path,
        full_path=tmp_path / f"{app_key}.py",
        store_key=store_key,
        app_config={"instance_name": app_key},
    )


class TestStoreKey:
    def test_default_store_key_uses_app_key_and_instance_name(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_bare_app(hassette=hassette, instance_name="porch")

        assert app.store_key == "kitchen_lights/porch"

    def test_manifest_store_key_overrides_default(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        manifest = _make_manifest(tmp_path, store_key="custom")
        app = make_bare_app(hassette=hassette, app_manifest=manifest)

        assert app.store_key == "custom"

    def test_manifest_without_store_key_falls_back_to_default(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        manifest = _make_manifest(tmp_path, store_key="")
        app = make_bare_app(hassette=hassette, instance_name="porch", app_manifest=manifest)

        assert app.store_key == "kitchen_lights/porch"


class TestUnnamedConstruction:
    def test_unnamed_direct_construction_raises(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)

        with pytest.raises(ValueError, match="has no instance_name"):
            App(hassette, app_config=AppConfig(), app_key="kitchen_lights")

    def test_invalid_name_direct_construction_raises(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)

        with pytest.raises(ValueError, match="instance_name 'Porch'"):
            App(hassette, app_config=AppConfig(instance_name="Porch"), app_key="kitchen_lights")


class TestInstanceScopedStoreDirectories:
    def test_different_instance_names_get_different_store_directories(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app0 = make_bare_app(hassette=hassette, instance_name="porch")
        app1 = make_bare_app(hassette=hassette, instance_name="garage")

        assert isinstance(app0.store, AsyncStore)
        assert isinstance(app1.store, AsyncStore)
        assert app0.store.db_path != app1.store.db_path
        assert app0.store.db_path == tmp_path / "kitchen_lights" / "porch" / "store" / "store.db"
        assert app1.store.db_path == tmp_path / "kitchen_lights" / "garage" / "store" / "store.db"


class TestStoreClosesAfterChildren:
    @pytest.fixture
    def app(self, tmp_path: Path) -> App:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_bare_app(hassette=hassette)
        app.store.close = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]
        app.store.force_close = Mock()  # pyright: ignore[reportAttributeAccessIssue]
        return app

    async def test_cleanup_leaves_the_store_open(self, app: App) -> None:
        """cleanup() runs before the children stop, so it must not close a store their work may still use."""
        await app.cleanup()

        app.store.close.assert_not_awaited()  # pyright: ignore[reportAttributeAccessIssue]

    async def test_restart_safe_children_close_the_store_gracefully(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        children_outcome = ShutdownOutcome()
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(return_value=children_outcome))

        assert await app._shutdown_children() is children_outcome
        app.store.close.assert_awaited_once()  # pyright: ignore[reportAttributeAccessIssue]
        app.store.force_close.assert_not_called()  # pyright: ignore[reportAttributeAccessIssue]

    async def test_children_with_work_still_running_force_close_the_store(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        children_outcome = ShutdownOutcome(still_running=("job",))
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(return_value=children_outcome))

        assert await app._shutdown_children() is children_outcome
        app.store.force_close.assert_called_once_with()  # pyright: ignore[reportAttributeAccessIssue]
        app.store.close.assert_not_awaited()  # pyright: ignore[reportAttributeAccessIssue]

    async def test_a_raising_child_shutdown_force_closes_the_store(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(side_effect=asyncio.CancelledError))

        with pytest.raises(asyncio.CancelledError):
            await app._shutdown_children()
        app.store.force_close.assert_called_once_with()  # pyright: ignore[reportAttributeAccessIssue]

    async def test_a_store_close_failure_is_reported_and_fails_the_outcome(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(return_value=ShutdownOutcome()))
        close_error = RuntimeError("store close boom")
        app.store.close = AsyncMock(side_effect=close_error)  # pyright: ignore[reportAttributeAccessIssue]
        report = Mock()
        monkeypatch.setattr(app.hassette, "report_failure", report)

        outcome = await app._shutdown_children()

        assert outcome.result is ShutdownResult.FAILED
        assert outcome.is_restart_safe
        report.assert_called_once_with(app, close_error)

    async def test_a_slow_store_close_that_completes_is_not_a_failure(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The final close checkpoints the WAL, which can take over half a second on a stalled disk."""
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(return_value=ShutdownOutcome()))

        async def slow_close() -> None:
            await asyncio.sleep(CLEANUP_SECONDS + 0.1)

        app.store.close = slow_close  # pyright: ignore[reportAttributeAccessIssue]
        report = Mock()
        monkeypatch.setattr(app.hassette, "report_failure", report)

        outcome = await app._shutdown_children()

        assert outcome.result is ShutdownResult.DONE
        report.assert_not_called()

    async def test_a_store_close_overrunning_its_bound_fails_the_outcome(
        self, app: App, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Resource, "_shutdown_children", AsyncMock(return_value=ShutdownOutcome()))
        monkeypatch.setattr(app_module, "CLEANUP_SECONDS", 0.01)

        async def hangs() -> None:
            await asyncio.Event().wait()

        app.store.close = hangs  # pyright: ignore[reportAttributeAccessIssue]
        monkeypatch.setattr(app.hassette, "report_failure", Mock())

        outcome = await app._shutdown_children()

        assert outcome.result is ShutdownResult.FAILED
        assert outcome.reason is not None
        assert "store close timed out" in outcome.reason


class TestAppSyncStoreInitialization:
    async def test_framework_before_hooks_initializes_store(self, tmp_path: Path) -> None:
        """AppSync inherits App's framework-owned store initialization."""
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        svc = make_sync_executor()
        hassette.sync_executor = svc
        app = make_bare_app(cls=AppSync, hassette=hassette)
        assert isinstance(app.store, AsyncStore)
        app.store.initialize = AsyncMock(wraps=app.store.initialize)  # pyright: ignore[reportAttributeAccessIssue]

        try:
            await app._framework_before_hooks()
            app.store.initialize.assert_awaited_once()  # pyright: ignore[reportAttributeAccessIssue]
        finally:
            await app.store.close()
            svc.shutdown_pool(timeout=TEST_SYNC_EXECUTOR_SHUTDOWN_TIMEOUT_SECONDS)


class TestDefaultStoreTtlResolution:
    def test_class_attribute_ttl_is_used(self, tmp_path: Path) -> None:
        class TtlApp(App[AppConfig]):
            default_store_ttl = 60

        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_bare_app(cls=TtlApp, app_key="ttl_app", hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl == 60

    def test_global_config_ttl_is_fallback(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False, default_store_ttl=120)
        app = make_bare_app(hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl == 120

    def test_no_ttl_set_anywhere_is_none(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_bare_app(hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl is None
