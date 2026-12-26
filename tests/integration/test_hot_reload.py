"""Integration tests for hot reload via the app handler pipeline.

These tests bypass the real FileWatcherService and instead emit
HassetteFileWatcherEvent directly, eliminating filesystem-watcher
timing flakiness while still exercising the full change-detection
and app-lifecycle pipeline.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.testing import HassetteHarness
from tests.support.harness import preserve_config
from tests.support.helpers import (
    create_app_manifest,
    emit_change_and_wait_for_app_status,
    write_app,
    write_app_toml,
    write_test_app_with_decorator,
)

if TYPE_CHECKING:
    from hassette.core.app_lifecycle.handler import AppHandler


@pytest.fixture
def hassette_and_handler(
    hassette_with_app_handler_custom_config: HassetteHarness,
) -> Iterator[tuple[HassetteHarness, "AppHandler"]]:
    """Extract HassetteHarness + AppHandler pair from the custom-config fixture.

    Wraps the session-scoped config in preserve_config so that reload() mutations
    from one test don't leak into the next test's starting state.
    """
    app_dir = hassette_with_app_handler_custom_config.config.apps.directory
    with preserve_config(hassette_with_app_handler_custom_config.config):
        yield hassette_with_app_handler_custom_config, hassette_with_app_handler_custom_config.app_handler
    for f in app_dir.iterdir():
        if f.is_file():
            f.unlink()
        elif f.is_dir() and f.name == "__pycache__":
            shutil.rmtree(f)


class HotReloadTestBase:
    """Shared setup for hot reload test classes: the harness, app handler, app dir, and TOML file."""

    harness: HassetteHarness
    app_handler: "AppHandler"
    app_dir: Path
    toml_file: Path

    @pytest.fixture(autouse=True)
    def setup(self, hassette_and_handler: tuple[HassetteHarness, "AppHandler"]):
        self.harness, self.app_handler = hassette_and_handler
        self.app_dir = self.harness.config.apps.directory
        self.toml_file = list(self.harness.config.toml_files)[0]


class TestBasicHotReload(HotReloadTestBase):
    """Basic hot reload functionality tests."""

    async def deploy_running_app(
        self, suffix: str, *, app_config: dict | None = None, config_fields: dict | None = None
    ) -> AppManifest:
        """Write one app's module and TOML entry, announce both, and wait until the app is RUNNING."""
        manifest = create_app_manifest(suffix=suffix, app_dir=self.app_dir, enabled=True, app_config=app_config)
        write_test_app_with_decorator(
            app_file=manifest.full_path, class_name=manifest.class_name, config_fields=config_fields
        )

        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[manifest])
        await emit_change_and_wait_for_app_status(
            self.harness.hassette, {self.toml_file, manifest.full_path}, manifest.app_key
        )
        return manifest

    async def test_hot_reload_starts_newly_enabled_app(self):
        """Enable a disabled app and verify it starts."""
        app1 = await self.deploy_running_app("enabled")

        snapshot = self.harness.app_handler.registry.get_snapshot()
        assert self.harness.app_handler.registry.get(app1.app_key) is not None, f"Registry snapshot: {snapshot}"

    async def test_hot_reload_stops_newly_disabled_app(self):
        """Disable an enabled app via config change and verify it stops."""
        app1 = await self.deploy_running_app("stoppable")

        app = self.app_handler.registry.get(app1.app_key)
        assert app is not None

        # Disable by removing from config
        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[])
        await emit_change_and_wait_for_app_status(
            self.harness.hassette, {self.toml_file}, app1.app_key, status=ResourceStatus.STOPPED
        )

        assert self.app_handler.registry.get(app1.app_key) is None

    async def test_hot_reload_reloads_app_with_config_change(self):
        """Change app config value and verify app is reloaded with new config."""
        app1 = await self.deploy_running_app(
            "cfgtest", app_config={"test_value": "initial"}, config_fields={"test_value": "str"}
        )

        inst = self.app_handler.registry.get(app1.app_key)
        assert inst is not None
        test_value = inst.app_config.model_dump()["test_value"]
        assert test_value == "initial", f"Expected 'initial', got {test_value}"

        # Change config value and wait for reload
        app1_updated = create_app_manifest(
            suffix="cfgtest", app_dir=self.app_dir, enabled=True, app_config={"test_value": "updated"}
        )

        write_app_toml(self.toml_file, app_dir=self.app_dir, apps=[app1_updated])
        await emit_change_and_wait_for_app_status(self.harness.hassette, {self.toml_file}, app1.app_key)

        inst = self.app_handler.registry.get(app1.app_key)
        assert inst is not None
        test_value = inst.app_config.model_dump()["test_value"]
        assert test_value == "updated", f"Expected 'updated', got {test_value}"

    async def test_hot_reload_reimports_app_when_file_changes(self):
        """Modify app Python file and verify app is reimported."""
        app1 = await self.deploy_running_app("reimport")

        inst = self.app_handler.registry.get(app1.app_key)
        assert inst is not None
        original_class = inst.__class__

        # Rewrite the Python file with different content
        write_test_app_with_decorator(
            app_file=app1.full_path, class_name=app1.class_name, config_fields={"marker": "str | None"}
        )

        await emit_change_and_wait_for_app_status(self.harness.hassette, {app1.full_path}, app1.app_key)

        inst = self.app_handler.registry.get(app1.app_key)
        assert inst is not None
        # The class should be a new object after reimport
        assert inst.__class__ is not original_class

    async def test_hot_reload_outlasts_event_handler_timeout(self, monkeypatch: pytest.MonkeyPatch):
        """A reload that runs longer than the event handler timeout still leaves the app running."""
        manifest = await self.deploy_running_app("slowstart")
        original = self.app_handler.registry.get(manifest.app_key)

        write_app(
            self.app_dir,
            manifest.full_path.name,
            f"""
            import asyncio

            from hassette import App, AppConfig


            class {manifest.class_name}(App[AppConfig]):
                async def on_initialize(self) -> None:
                    await asyncio.sleep(0.5)
            """,
        )
        monkeypatch.setattr(self.harness.config.lifecycle, "event_handler_timeout_seconds", 0.1)
        await emit_change_and_wait_for_app_status(self.harness.hassette, {manifest.full_path}, manifest.app_key)

        reloaded = self.app_handler.registry.get(manifest.app_key)
        assert reloaded is not None
        assert reloaded is not original


class TestOnlyAppsConfigFilter(HotReloadTestBase):
    """Tests for the `hassette run --app` filter (config.only_apps) through the reload pipeline."""

    async def test_only_apps_starts_named_apps_and_blocks_the_rest(self):
        """With two keys in the filter, both named apps run and the third is blocked."""
        kept_a = create_app_manifest(suffix="kepta", app_dir=self.app_dir)
        kept_b = create_app_manifest(suffix="keptb", app_dir=self.app_dir)
        excluded = create_app_manifest(suffix="excluded", app_dir=self.app_dir)
        for manifest in (kept_a, kept_b, excluded):
            write_test_app_with_decorator(app_file=manifest.full_path, class_name=manifest.class_name)

        # only_apps in the file is the file form of `hassette run --app <a> --app <b>`; unlike a
        # direct attribute set, it survives the config.reload() inside handle_change_event.
        write_app_toml(
            self.toml_file,
            app_dir=self.app_dir,
            apps=[kept_a, kept_b, excluded],
            only_apps=(kept_a.app_key, kept_b.app_key),
        )
        await emit_change_and_wait_for_app_status(
            self.harness.hassette,
            {self.toml_file, kept_a.full_path, kept_b.full_path, excluded.full_path},
            kept_a.app_key,
            kept_b.app_key,
        )

        assert self.app_handler.registry.get(kept_a.app_key) is not None
        assert self.app_handler.registry.get(kept_b.app_key) is not None
        assert self.app_handler.registry.get(excluded.app_key) is None
        assert self.app_handler.registry.only_apps == frozenset({kept_a.app_key, kept_b.app_key})

        snapshot = self.app_handler.registry.get_full_snapshot()
        statuses = {m.app_key: m.status for m in snapshot.manifests}
        assert statuses[excluded.app_key] == "blocked"
        assert snapshot.only_apps == tuple(sorted([kept_a.app_key, kept_b.app_key]))
