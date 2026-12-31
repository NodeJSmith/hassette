"""Unit tests for AppRegistry.overlay_runtime_state()."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hassette_wire import AppStatus, ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.registry import AppRegistry, listed_apps, overlay_runtime_state
from hassette.types.enums import BlockReason
from tests.support.app_registry_helpers import seed_failed, seed_running
from tests.support.helpers import create_app_manifest
from tests.support.web_manifest_helpers import make_manifest_db_row


@pytest.fixture
def registry() -> AppRegistry:
    return AppRegistry()


@pytest.fixture
def mock_app() -> MagicMock:
    app = MagicMock()
    app.app_config.instance_name = "test_instance"
    app.class_name = "TestApp"
    app.status = ResourceStatus.RUNNING
    return app


class TestOverlayRuntimeState:
    def test_db_only_app_defaults_to_stopped(self, registry: AppRegistry) -> None:
        """A DB row with no matching registry entry is a removed/historical app."""
        rows = [make_manifest_db_row("orphan_app")]

        results = overlay_runtime_state(rows, registry)

        assert len(results) == 1
        info = results[0]
        assert info.status is AppStatus.STOPPED
        assert info.instance_count == 0
        assert info.instances == ()
        assert info.in_current_config is False
        # Static metadata always comes from the DB row.
        assert info.class_name == "MyApp"
        assert info.display_name == "My App"
        assert info.filename == "my_app.py"
        assert info.enabled is True
        assert info.autostart is True

    def test_description_comes_from_db_row(self, registry: AppRegistry, mock_app: MagicMock, tmp_path: Path) -> None:
        """Both a configured app and a removed one serve the description their DB row holds."""
        manifest = configure_running_app(registry, mock_app, tmp_path, "live")
        manifest.description = "Stale in-memory text"

        rows = [
            make_manifest_db_row(manifest.app_key, description="Persisted text"),
            make_manifest_db_row("removed_app", description="Removed app text"),
        ]
        by_key = {info.app_key: info for info in overlay_runtime_state(rows, registry)}

        assert by_key[manifest.app_key].description == "Persisted text"
        assert by_key["removed_app"].description == "Removed app text"

    def test_configured_running_app_shows_running_status(
        self, registry: AppRegistry, mock_app: MagicMock, tmp_path: Path
    ) -> None:
        manifest = configure_running_app(registry, mock_app, tmp_path, "running")

        rows = [make_manifest_db_row(manifest.app_key)]
        results = overlay_runtime_state(rows, registry)

        info = results[0]
        assert info.status is AppStatus.RUNNING
        assert info.instance_count == 1
        assert info.in_current_config is True
        # Metadata still comes from the DB row, not the in-memory manifest.
        assert info.class_name == "MyApp"
        assert info.display_name == "My App"

    def test_mixed_in_config_and_db_only_apps(self, registry: AppRegistry, mock_app: MagicMock, tmp_path: Path) -> None:
        manifest = configure_running_app(registry, mock_app, tmp_path, "live")

        rows = [make_manifest_db_row(manifest.app_key), make_manifest_db_row("removed_app")]
        results = overlay_runtime_state(rows, registry)

        assert len(results) == 2
        by_key = {info.app_key: info for info in results}
        assert by_key[manifest.app_key].status is AppStatus.RUNNING
        assert by_key[manifest.app_key].in_current_config is True
        assert by_key["removed_app"].status is AppStatus.STOPPED
        assert by_key["removed_app"].in_current_config is False
        assert by_key["removed_app"].instance_count == 0

    @pytest.mark.parametrize(
        ("running", "failed", "blocked", "enabled", "expected_status", "expected_block_reason"),
        [
            (False, False, False, True, AppStatus.STOPPED, None),
            (False, True, False, True, AppStatus.FAILED, None),
            (True, True, False, True, AppStatus.DEGRADED, None),
            (True, True, True, True, AppStatus.BLOCKED, BlockReason.ONLY_APP.value),
            (True, True, True, False, AppStatus.BLOCKED, BlockReason.ONLY_APP.value),
            (False, False, True, False, AppStatus.DISABLED, BlockReason.ONLY_APP.value),
        ],
        ids=[
            "nothing_tracked_is_stopped",
            "failed_beats_stopped",
            "running_plus_failed_is_degraded",
            "blocked_beats_running_and_failed",
            "disabled_does_not_hide_what_is_tracked",
            "disabled_beats_blocked_when_nothing_is_tracked",
        ],
    )
    def test_status_priority_ladder(
        self,
        registry: AppRegistry,
        mock_app: MagicMock,
        tmp_path: Path,
        running: bool,
        failed: bool,
        blocked: bool,
        enabled: bool,
        expected_status: AppStatus,
        expected_block_reason: str | None,
    ) -> None:
        """Derived status follows a strict precedence: disabled > blocked > degraded > failed > stopped.

        Disabled applies only while nothing is tracked. `blocked` stays visible in `block_reason` even when
        `disabled` outranks it for `status`.
        """
        manifest = create_app_manifest(expected_status, tmp_path, enabled=enabled)
        registry.set_manifests({manifest.app_key: manifest})
        if running:
            mock_app.instance_name = manifest.app_key
            seed_running(registry, manifest.app_key, mock_app)
        if failed:
            # A FAILED write replaces the entry under the matching name, so the failure has to land on a
            # different name than the running instance to produce the running/failed mix "degraded" requires.
            seed_failed(registry, manifest.app_key, "failed_instance", ValueError("boom"))
        if blocked:
            registry.block_app(manifest.app_key, BlockReason.ONLY_APP)

        results = overlay_runtime_state([make_manifest_db_row(manifest.app_key)], registry)

        assert results[0].status is expected_status
        assert results[0].block_reason == expected_block_reason

    def test_enabled_agrees_with_status_when_db_row_is_stale(
        self, registry: AppRegistry, mock_app: MagicMock, tmp_path: Path
    ) -> None:
        """`enabled` must come from the same source as `status` — a stale DB row (from before
        a hot-reload landed) must not produce a response where `status == "disabled"` but
        `enabled is True`, a combination `build_manifest_info()` itself can never construct.
        """
        manifest = create_app_manifest("staledisabled", tmp_path, enabled=False)
        registry.set_manifests({manifest.app_key: manifest})

        # DB row still reflects the pre-reload state: enabled.
        stale_row = make_manifest_db_row(manifest.app_key, enabled=1)
        results = overlay_runtime_state([stale_row], registry)

        assert results[0].status is AppStatus.DISABLED
        assert results[0].enabled is False

    def test_enabled_comes_from_db_row_for_db_only_app(self, registry: AppRegistry) -> None:
        """No in-memory manifest exists for a removed app, so `enabled` has no fresher source
        than the DB row — it should reflect the DB row's value, not default to `True`.
        """
        row = make_manifest_db_row("removed_app", enabled=0)

        results = overlay_runtime_state([row], registry)

        assert results[0].in_current_config is False
        assert results[0].enabled is False


class TestListedApps:
    def test_drops_an_app_known_only_from_its_db_row(
        self, registry: AppRegistry, mock_app: MagicMock, tmp_path: Path
    ) -> None:
        """A removed app's row outlives it until its history ages out; lists must not show it as stopped."""
        manifest = configure_running_app(registry, mock_app, tmp_path, "live")
        rows = [make_manifest_db_row(manifest.app_key), make_manifest_db_row("removed_app")]

        listed = listed_apps(overlay_runtime_state(rows, registry))

        assert [info.app_key for info in listed] == [manifest.app_key]

    def test_keeps_a_configured_app_that_has_not_started(self, registry: AppRegistry, tmp_path: Path) -> None:
        manifest = create_app_manifest("pending", tmp_path, enabled=False)
        registry.set_manifests({manifest.app_key: manifest})

        listed = listed_apps(overlay_runtime_state([make_manifest_db_row(manifest.app_key)], registry))

        assert [info.app_key for info in listed] == [manifest.app_key]

    def test_keeps_a_removed_app_whose_instance_is_still_flagged(self, registry: AppRegistry) -> None:
        """A flagged instance may still have work running, so its app stays listed until a restart."""
        seed_failed(registry, "gone_app", "gone_app", needs_restart="hung", pending_tasks=("t1",))

        listed = listed_apps(overlay_runtime_state([make_manifest_db_row("gone_app")], registry))

        assert [info.app_key for info in listed] == ["gone_app"]
        assert listed[0].in_current_config is False


def configure_running_app(registry: AppRegistry, mock_app: MagicMock, tmp_path: Path, suffix: str) -> AppManifest:
    """Put one app in ``registry``'s current config with ``mock_app`` running as its single instance."""
    manifest = create_app_manifest(suffix, tmp_path)
    registry.set_manifests({manifest.app_key: manifest})
    mock_app.instance_name = manifest.app_key
    seed_running(registry, manifest.app_key, mock_app)
    return manifest
