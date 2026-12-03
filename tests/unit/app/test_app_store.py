"""Unit tests for App/AppSync store wiring (design/specs/013-resource-store-redesign).

Verifies:
- store_key defaults to `{app_key}/{instance_name}` and can be overridden via AppManifest.store_key
- different instance names produce different store directories/db paths
- App.cleanup() closes the store, and propagates a close() exception rather than swallowing it
- the framework-owned _framework_before_hooks() step initializes the store for App and AppSync
- default_store_ttl resolution chain: class attribute -> HassetteConfig.default_store_ttl -> None
"""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from hassette.app.app import App, AppSync
from hassette.app.app_config import AppConfig
from hassette.config.classes import AppManifest
from hassette.store import AsyncStore
from tests.support.factories import make_app, make_sync_executor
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
        app = make_app(hassette=hassette, instance_name="porch")

        assert app.store_key == "kitchen_lights/porch"

    def test_manifest_store_key_overrides_default(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        manifest = _make_manifest(tmp_path, store_key="custom")
        app = make_app(hassette=hassette, app_manifest=manifest)

        assert app.store_key == "custom"

    def test_manifest_without_store_key_falls_back_to_default(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        manifest = _make_manifest(tmp_path, store_key="")
        app = make_app(hassette=hassette, instance_name="porch", app_manifest=manifest)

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
        app0 = make_app(hassette=hassette, instance_name="porch")
        app1 = make_app(hassette=hassette, instance_name="garage")

        assert isinstance(app0.store, AsyncStore)
        assert isinstance(app1.store, AsyncStore)
        assert app0.store.db_path != app1.store.db_path
        assert app0.store.db_path == tmp_path / "kitchen_lights" / "porch" / "store" / "store.db"
        assert app1.store.db_path == tmp_path / "kitchen_lights" / "garage" / "store" / "store.db"


class TestCleanupClosesStore:
    async def test_cleanup_closes_store(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_app(hassette=hassette)
        app.store.close = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]

        await app.cleanup()

        app.store.close.assert_awaited_once()  # pyright: ignore[reportAttributeAccessIssue]

    async def test_cleanup_propagates_store_close_exception(self, tmp_path: Path) -> None:
        """cleanup() must not swallow a store close failure -- the shutdown coordinator's
        catch-all (_run_post_hook_shutdown_stage()) needs it to record a FAILED outcome rather
        than a clean teardown for a store that never confirmed it closed.
        """
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_app(hassette=hassette)
        app.store.close = AsyncMock(side_effect=RuntimeError("store close boom"))  # pyright: ignore[reportAttributeAccessIssue]

        with pytest.raises(RuntimeError, match="store close boom"):
            await app.cleanup()


class TestAppSyncStoreInitialization:
    async def test_framework_before_hooks_initializes_store(self, tmp_path: Path) -> None:
        """AppSync inherits App's framework-owned store initialization."""
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        svc = make_sync_executor()
        hassette.sync_executor = svc
        app = make_app(cls=AppSync, hassette=hassette)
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
        app = make_app(cls=TtlApp, app_key="ttl_app", hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl == 60

    def test_global_config_ttl_is_fallback(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False, default_store_ttl=120)
        app = make_app(hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl == 120

    def test_no_ttl_set_anywhere_is_none(self, tmp_path: Path) -> None:
        hassette = make_mock_hassette(data_dir=tmp_path, sealed=False)
        app = make_app(hassette=hassette)

        assert isinstance(app.store, AsyncStore)
        assert app.store.default_ttl is None
