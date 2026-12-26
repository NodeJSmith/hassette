"""Unit tests for AppRegistry full-snapshot, blocking, autostart, and manifest-info derivation.

Covers `get_full_snapshot()` and the manifest-backed views around it. The core registration
tests and the lighter `get_snapshot()` counts live in `test_app_registry.py`.
"""

from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
from hassette_wire import AppStatus, ResourceStatus
from whenever import ZonedDateTime

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.schemas.app_snapshots import (
    AppFullSnapshot,
    AppInstanceInfo,
    AppManifestInfo,
    AppStatusSnapshot,
    NeedsRestartInfo,
)
from hassette.types.enums import BlockReason
from tests.support.app_registry_helpers import seed_failed, seed_running
from tests.support.web_manifest_helpers import make_manifest

from .conftest import make_app_instance, make_manifest_obj


class TestBlockedApps:
    """Tests for blocked apps tracking."""

    @pytest.fixture
    def registry(self) -> AppRegistry:
        return AppRegistry()

    def test_block_app(self, registry: AppRegistry) -> None:
        """Block an app and verify it is tracked."""
        registry.block_app("my_app", BlockReason.ONLY_APP)

        assert "my_app" in registry._blocked_apps
        assert registry._blocked_apps["my_app"] == BlockReason.ONLY_APP

    def test_unblock_apps(self, registry: AppRegistry) -> None:
        """Block two apps with ONLY_APP, unblock, verify both returned and dict is empty."""
        registry.block_app("app1", BlockReason.ONLY_APP)
        registry.block_app("app2", BlockReason.ONLY_APP)

        unblocked = registry.unblock_apps(BlockReason.ONLY_APP)

        assert unblocked == {"app1", "app2"}
        assert len(registry._blocked_apps) == 0

    def test_unblock_apps_returns_empty_when_none_blocked(self, registry: AppRegistry) -> None:
        """Unblocking with no blocked apps returns empty set."""
        unblocked = registry.unblock_apps(BlockReason.ONLY_APP)

        assert unblocked == set()

    def test_clear_all_clears_blocked(self, registry: AppRegistry) -> None:
        """Verify clear_all also clears _blocked_apps."""
        mock_app = MagicMock(instance_name="app1")
        seed_running(registry, "app1", mock_app)
        seed_failed(registry, "app2", "app2", Exception("error"))
        registry.block_app("app3", BlockReason.ONLY_APP)

        registry.clear_all()

        assert len(registry.app_keys()) == 0
        assert registry.get_snapshot().failed_count == 0
        assert len(registry._blocked_apps) == 0

    def test_is_blocked_true_for_blocked_app(self, registry: AppRegistry) -> None:
        """is_blocked() reports True for an app blocked by any reason."""
        registry.block_app("my_app", BlockReason.ONLY_APP)

        assert registry.is_blocked("my_app") is True

    def test_is_blocked_false_for_unblocked_or_unknown_app(self, registry: AppRegistry) -> None:
        """is_blocked() reports False both for an unblocked known app and an unknown one."""
        registry.block_app("other_app", BlockReason.ONLY_APP)

        assert registry.is_blocked("my_app") is False

    def test_is_blocked_false_after_unblock(self, registry: AppRegistry) -> None:
        """is_blocked() reflects unblock_apps() — the authoritative check AppLifecycleService
        relies on must never lag the registry's own blocked-set state.
        """
        registry.block_app("my_app", BlockReason.ONLY_APP)
        registry.unblock_apps(BlockReason.ONLY_APP)

        assert registry.is_blocked("my_app") is False


class TestAppRegistryGetFullSnapshot:
    """Unit tests for get_full_snapshot() status derivation."""

    def make_registry(self) -> AppRegistry:
        return AppRegistry()

    def test_empty_manifests(self) -> None:
        reg = self.make_registry()
        snap = reg.get_full_snapshot()
        assert snap.total == 0
        assert snap.manifests == ()

    def test_counts_derive_from_manifests_and_instances(self) -> None:
        """A snapshot built from its source data alone reports matching counts."""
        flagged = AppInstanceInfo(
            app_key="a",
            instance_name="a",
            class_name="A",
            status=ResourceStatus.FAILED,
            needs_restart=NeedsRestartInfo(reason="stuck", flagged_at=ZonedDateTime(2026, 1, 1, tz="UTC")),
        )
        running = AppInstanceInfo(app_key="a", instance_name="b", class_name="A", status=ResourceStatus.RUNNING)
        manifest = make_manifest("a", status=AppStatus.DEGRADED, instances=[flagged, running])
        snap = AppFullSnapshot(manifests=(manifest,))

        assert manifest.instance_count == 2
        assert manifest.needs_restart_count == 1
        assert snap.total == 1
        assert snap.status_counts == {**dict.fromkeys(AppStatus, 0), AppStatus.DEGRADED: 1}

    def test_status_counts_is_read_only(self) -> None:
        snap = AppFullSnapshot()

        with pytest.raises(TypeError):
            snap.status_counts[AppStatus.RUNNING] = 1  # pyright: ignore[reportIndexIssue]

    def test_sequence_fields_are_copied_to_tuples(self) -> None:
        """A list passed in by an untyped caller is copied, so mutating it doesn't reach the snapshot."""
        instance = AppInstanceInfo(app_key="a", instance_name="a", class_name="A", status=ResourceStatus.RUNNING)
        instances: list[AppInstanceInfo] = []
        only_apps: list[str] = []
        manifests: list[AppManifestInfo] = []
        status_snap = AppStatusSnapshot(instances=instances, only_apps=only_apps)  # pyright: ignore[reportArgumentType]
        manifest = AppManifestInfo(
            app_key="a",
            class_name="A",
            display_name="A",
            filename="a.py",
            enabled=True,
            status=AppStatus.RUNNING,
            status_revision=0,
            instances=instances,  # pyright: ignore[reportArgumentType]
        )
        full_snap = AppFullSnapshot(manifests=manifests, only_apps=only_apps)  # pyright: ignore[reportArgumentType]

        instances.append(instance)
        only_apps.append("a")
        manifests.append(manifest)

        assert status_snap.instances == ()
        assert status_snap.only_apps == ()
        assert manifest.instances == ()
        assert full_snap.manifests == ()
        assert full_snap.only_apps == ()

    def test_full_snapshot_is_hashable(self) -> None:
        assert hash(AppFullSnapshot()) == hash(AppFullSnapshot())

    def test_running_app(self) -> None:
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app")})
        seed_running(reg, "my_app", make_app_instance("my_app"))
        snap = reg.get_full_snapshot()
        assert snap.total == 1
        assert snap.status_counts[AppStatus.RUNNING] == 1
        assert snap.manifests[0].status is AppStatus.RUNNING
        assert snap.manifests[0].instance_count == 1

    def test_stopped_app(self) -> None:
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app")})
        # No instances registered — status is "stopped"
        snap = reg.get_full_snapshot()
        assert snap.status_counts[AppStatus.STOPPED] == 1
        assert snap.manifests[0].status is AppStatus.STOPPED

    def test_failed_app(self) -> None:
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app")})
        seed_failed(reg, "my_app", "my_app", RuntimeError("init error"))
        snap = reg.get_full_snapshot()
        assert snap.status_counts[AppStatus.FAILED] == 1
        assert snap.manifests[0].status is AppStatus.FAILED
        assert snap.manifests[0].error_message == "init error"

    def test_disabled_app(self) -> None:
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app", enabled=False)})
        snap = reg.get_full_snapshot()
        assert snap.status_counts[AppStatus.DISABLED] == 1
        assert snap.manifests[0].status is AppStatus.DISABLED

    def test_blocked_app(self) -> None:
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app")})
        reg.block_app("my_app", BlockReason.ONLY_APP)
        snap = reg.get_full_snapshot()
        assert snap.status_counts[AppStatus.BLOCKED] == 1
        assert snap.manifests[0].status is AppStatus.BLOCKED
        assert snap.manifests[0].block_reason == "only_app"

    def test_mixed_states(self) -> None:
        reg = self.make_registry()
        reg.set_manifests(
            {
                "running_app": make_manifest_obj("running_app"),
                "stopped_app": make_manifest_obj("stopped_app"),
                "failed_app": make_manifest_obj("failed_app"),
                "disabled_app": make_manifest_obj("disabled_app", enabled=False),
                "blocked_app": make_manifest_obj("blocked_app"),
            }
        )
        seed_running(reg, "running_app", make_app_instance("running_app"))
        seed_failed(reg, "failed_app", "failed_app", ValueError("bad config"))
        reg.block_app("blocked_app", BlockReason.ONLY_APP)

        snap = reg.get_full_snapshot()
        assert snap.total == 5
        assert snap.status_counts[AppStatus.RUNNING] == 1
        assert snap.status_counts[AppStatus.STOPPED] == 1
        assert snap.status_counts[AppStatus.FAILED] == 1
        assert snap.status_counts[AppStatus.DISABLED] == 1
        assert snap.status_counts[AppStatus.BLOCKED] == 1

        statuses = {m.app_key: m.status for m in snap.manifests}
        assert statuses["running_app"] is AppStatus.RUNNING
        assert statuses["stopped_app"] is AppStatus.STOPPED
        assert statuses["failed_app"] is AppStatus.FAILED
        assert statuses["disabled_app"] is AppStatus.DISABLED
        assert statuses["blocked_app"] is AppStatus.BLOCKED

    def test_get_full_snapshot_running_failed_stopped_counts_and_manifest_info(self) -> None:
        """Characterization pin: manifests + running + failed instances produce correct
        running/failed/stopped counts on ``AppFullSnapshot`` and correct per-manifest
        ``AppManifestInfo`` fields (status, instance_count, error_message).
        """
        reg = self.make_registry()
        reg.set_manifests(
            {
                "running_app": make_manifest_obj("running_app"),
                "failed_app": make_manifest_obj("failed_app"),
                "stopped_app": make_manifest_obj("stopped_app"),
            }
        )
        seed_running(reg, "running_app", make_app_instance("running_app"))
        error = RuntimeError("startup failed")
        seed_failed(reg, "failed_app", "failed_app", error)

        snap = reg.get_full_snapshot()

        assert snap.total == 3
        assert snap.status_counts[AppStatus.RUNNING] == 1
        assert snap.status_counts[AppStatus.FAILED] == 1
        assert snap.status_counts[AppStatus.STOPPED] == 1
        assert snap.status_counts[AppStatus.DISABLED] == 0
        assert snap.status_counts[AppStatus.BLOCKED] == 0

        by_key = {m.app_key: m for m in snap.manifests}

        running_info = by_key["running_app"]
        assert running_info.status is AppStatus.RUNNING
        assert running_info.instance_count == 1
        assert running_info.instances[0].status == ResourceStatus.RUNNING

        failed_info = by_key["failed_app"]
        assert failed_info.status is AppStatus.FAILED
        assert failed_info.instance_count == 1
        assert failed_info.error_message == "startup failed"
        assert failed_info.instances[0].status == ResourceStatus.FAILED

        stopped_info = by_key["stopped_app"]
        assert stopped_info.status is AppStatus.STOPPED
        # A configured-but-never-started instance is a synthetic STOPPED placeholder, not
        # omitted — instance_count reflects the configured count, not the tracked count.
        assert stopped_info.instance_count == 1
        assert stopped_info.instances[0].status == ResourceStatus.STOPPED

    def test_disabled_takes_priority_over_running(self) -> None:
        """Even if an app has running instances, disabled=False should win."""
        reg = self.make_registry()
        reg.set_manifests({"my_app": make_manifest_obj("my_app", enabled=False)})
        seed_running(reg, "my_app", make_app_instance("my_app"))
        snap = reg.get_full_snapshot()
        # Disabled takes priority
        assert snap.manifests[0].status is AppStatus.DISABLED

    def test_snapshot_includes_autostart_field(self) -> None:
        """get_full_snapshot() sets autostart on each AppManifestInfo from the manifest."""
        reg = self.make_registry()
        reg.set_manifests(
            {
                "auto_app": make_manifest_obj("auto_app", autostart=True),
                "manual_app": make_manifest_obj("manual_app", autostart=False),
            }
        )
        snap = reg.get_full_snapshot()
        by_key = {m.app_key: m for m in snap.manifests}
        assert by_key["auto_app"].autostart is True
        assert by_key["manual_app"].autostart is False

    def test_autostart_false_enabled_app_has_status_stopped(self) -> None:
        """An enabled+autostart=false manifest with no instances derives status 'stopped', not 'disabled'."""
        reg = self.make_registry()
        reg.set_manifests({"manual_app": make_manifest_obj("manual_app", enabled=True, autostart=False)})
        snap = reg.get_full_snapshot()
        assert snap.manifests[0].status is AppStatus.STOPPED
        assert snap.manifests[0].autostart is False
        assert snap.status_counts[AppStatus.STOPPED] == 1
        assert snap.status_counts[AppStatus.DISABLED] == 0


class TestAppRegistryAutostart:
    """Tests for autostart_manifests property."""

    @pytest.fixture
    def registry(self) -> AppRegistry:
        return AppRegistry()

    def make_manifest(  # factory-local: returns SimpleNamespace for registry tests
        self, enabled: bool = True, autostart: bool = True
    ) -> AppManifest:
        return cast("AppManifest", SimpleNamespace(enabled=enabled, autostart=autostart))

    def test_autostart_manifests_includes_autostart_true(self, registry: AppRegistry) -> None:
        """autostart_manifests includes enabled+autostart=true manifests."""
        registry.set_manifests(
            {
                "auto_app": self.make_manifest(enabled=True, autostart=True),
            }
        )
        result = registry.autostart_manifests
        assert "auto_app" in result

    def test_autostart_manifests_excludes_autostart_false(self, registry: AppRegistry) -> None:
        """autostart_manifests excludes manifests where autostart=false."""
        registry.set_manifests(
            {
                "auto_app": self.make_manifest(enabled=True, autostart=True),
                "manual_app": self.make_manifest(enabled=True, autostart=False),
            }
        )
        result = registry.autostart_manifests
        assert "auto_app" in result
        assert "manual_app" not in result

    def test_autostart_manifests_excludes_disabled(self, registry: AppRegistry) -> None:
        """autostart_manifests also excludes disabled apps (via active_manifests)."""
        registry.set_manifests(
            {
                "disabled_app": self.make_manifest(enabled=False, autostart=True),
            }
        )
        result = registry.autostart_manifests
        assert "disabled_app" not in result

    def test_active_manifests_still_includes_autostart_false(self, registry: AppRegistry) -> None:
        """active_manifests is unchanged — it still includes autostart=false enabled apps."""
        registry.set_manifests(
            {
                "manual_app": self.make_manifest(enabled=True, autostart=False),
            }
        )
        assert "manual_app" in registry.active_manifests

    def test_enabled_manifests_still_includes_autostart_false(self, registry: AppRegistry) -> None:
        """enabled_manifests is unchanged — it still includes autostart=false enabled apps."""
        registry.set_manifests(
            {
                "manual_app": self.make_manifest(enabled=True, autostart=False),
            }
        )
        assert "manual_app" in registry.enabled_manifests


class TestBuildManifestInfoStatusDerivation:
    """Characterization pins for ``build_manifest_info()``'s status derivation.

    Covers the 6-value priority chain (disabled > blocked > degraded > running > failed >
    stopped), including the ``degraded`` value derived when an app_key has at least one
    running and at least one failed instance.
    """

    @pytest.fixture
    def registry(self) -> AppRegistry:
        return AppRegistry()

    def test_disabled(self, registry: AppRegistry) -> None:
        manifest = make_manifest_obj("my_app", enabled=False)
        info = registry.build_manifest_info("my_app", manifest)
        assert info.status is AppStatus.DISABLED

    def test_blocked(self, registry: AppRegistry) -> None:
        manifest = make_manifest_obj("my_app")
        registry.block_app("my_app", BlockReason.ONLY_APP)
        info = registry.build_manifest_info("my_app", manifest)
        assert info.status is AppStatus.BLOCKED
        assert info.block_reason == "only_app"

    def test_running(self, registry: AppRegistry) -> None:
        manifest = make_manifest_obj("my_app")
        seed_running(registry, "my_app", make_app_instance("my_app"))
        info = registry.build_manifest_info("my_app", manifest)
        assert info.status is AppStatus.RUNNING
        assert info.instance_count == 1

    def test_failed(self, registry: AppRegistry) -> None:
        manifest = make_manifest_obj("my_app")
        seed_failed(registry, "my_app", "my_app", ValueError("bad config"))
        info = registry.build_manifest_info("my_app", manifest)
        assert info.status is AppStatus.FAILED
        assert info.error_message == "bad config"

    def test_stopped(self, registry: AppRegistry) -> None:
        """No instances registered and no failures recorded — status is 'stopped', but the
        configured instance still appears as a STOPPED placeholder (not omitted).
        """
        manifest = make_manifest_obj("my_app")
        info = registry.build_manifest_info("my_app", manifest)
        assert info.status is AppStatus.STOPPED
        assert info.instance_count == 1
        assert info.instances[0].status == ResourceStatus.STOPPED

    def test_stopped_instance_kept_addressable_in_multi_instance_app(self, registry: AppRegistry) -> None:
        """One instance of a 2-instance app is stopped (never started or independently
        stopped) — it still appears in ``instances`` as a STOPPED placeholder, keeping
        ``instance_count`` stable at the configured count and the instance resolvable by
        name/index, instead of vanishing once it's no longer tracked in the registry.
        """
        manifest = make_manifest_obj("my_app", app_config=[{"instance_name": "office"}, {"instance_name": "kitchen"}])
        seed_running(registry, "my_app", make_app_instance("my_app", "office"))
        # "kitchen" is configured but never started/tracked.

        info = registry.build_manifest_info("my_app", manifest)

        assert info.instance_count == 2
        assert info.status is AppStatus.RUNNING
        assert [inst.status for inst in info.instances] == [ResourceStatus.RUNNING, ResourceStatus.STOPPED]
        assert info.instances[1].instance_name == "kitchen"

    def test_orphaned_running_instance_beyond_configured_range_is_not_dropped(self, registry: AppRegistry) -> None:
        """A running instance whose name is outside the current config (config shrunk
        while it's running) is still included — the configured names and the tracked
        entries are unioned, never just the configured names, so a live orphan is
        never silently dropped from view.
        """
        manifest = make_manifest_obj("my_app", app_config=[{"instance_name": "only"}])
        seed_running(registry, "my_app", make_app_instance("my_app", "only"))
        seed_running(registry, "my_app", make_app_instance("my_app", "orphan"))  # orphaned, not configured

        info = registry.build_manifest_info("my_app", manifest)

        assert info.instance_count == 2
        assert [inst.instance_name for inst in info.instances] == ["only", "orphan"]

    def test_orphaned_instance_is_marked_not_in_current_config(self, registry: AppRegistry) -> None:
        """A tracked name the config lacks reports ``in_current_config=False`` so the UI
        can withhold start/reload, which the API rejects for an unconfigured instance; configured
        instances (tracked or synthetic placeholder) stay ``True``.
        """
        manifest = make_manifest_obj("my_app", app_config=[{"instance_name": "a"}, {"instance_name": "b"}])
        seed_running(registry, "my_app", make_app_instance("my_app", "a"))
        seed_running(registry, "my_app", make_app_instance("my_app", "orphan_a"))  # running orphan
        seed_failed(registry, "my_app", "orphan_b", ValueError("boom"))  # failed orphan

        info = registry.build_manifest_info("my_app", manifest)

        by_name = {inst.instance_name: inst.in_current_config for inst in info.instances}
        assert by_name == {"a": True, "b": True, "orphan_a": False, "orphan_b": False}

    def test_orphan_classification_matches_across_snapshot_paths(self, registry: AppRegistry) -> None:
        """``get_snapshot()`` and ``resolve_instance_infos()`` classify tracked orphans the same way
        ``build_manifest_info()`` does, so status-change events never disagree with a fetch.
        """
        manifest = make_manifest_obj("my_app", app_config=[{"instance_name": "a"}, {"instance_name": "b"}])
        registry.set_manifests({"my_app": manifest})
        seed_running(registry, "my_app", make_app_instance("my_app", "a"))
        seed_running(registry, "my_app", make_app_instance("my_app", "orphan_a"))
        seed_failed(registry, "my_app", "b", ValueError("in range"))
        seed_failed(registry, "my_app", "orphan_b", ValueError("orphan"))

        snapshot = {inst.instance_name: inst.in_current_config for inst in registry.get_snapshot().instances}
        assert snapshot == {"a": True, "b": True, "orphan_a": False, "orphan_b": False}

        resolved = registry.resolve_instance_infos("my_app")
        assert {name: info.in_current_config for name, info in resolved.items()} == snapshot

    def test_degraded_when_running_and_failed_coexist(self, registry: AppRegistry) -> None:
        """3 instances registered, index 0 fails — status is 'degraded'."""
        manifest = make_manifest_obj("my_app")
        seed_running(registry, "my_app", make_app_instance("my_app"))
        seed_running(registry, "my_app", make_app_instance("my_app", "my_app_1"))
        seed_running(registry, "my_app", make_app_instance("my_app", "my_app_2"))

        seed_failed(registry, "my_app", "my_app", ValueError("bad config"))

        info = registry.build_manifest_info("my_app", manifest)

        assert info.status is AppStatus.DEGRADED
        assert info.instance_count == 3

    def test_all_failed_is_failed_not_degraded(self, registry: AppRegistry) -> None:
        """All instances failed (none running) — status is 'failed', not 'degraded'."""
        manifest = make_manifest_obj("my_app")
        seed_failed(registry, "my_app", "my_app", ValueError("bad config"))
        seed_failed(registry, "my_app", "my_app_1", ValueError("also bad"))

        info = registry.build_manifest_info("my_app", manifest)

        assert info.status is AppStatus.FAILED

    @pytest.mark.parametrize(
        ("app_config", "failed_name", "expected_names"),
        [
            ([{"instance_name": "custom_instance"}], "custom_instance", ["custom_instance"]),
            ([{"instance_name": "first"}, {"instance_name": "second"}], "second", ["first", "second"]),
            ([{"instance_name": "first"}], "unconfigured", ["first", "unconfigured"]),
        ],
        ids=["configured_name", "second_instance", "unconfigured_after_configured"],
    )
    def test_failed_instance_reports_its_name_in_display_order(
        self, registry: AppRegistry, app_config: list[dict], failed_name: str, expected_names: list[str]
    ) -> None:
        """A failed entry reports the name it is tracked under, in display order: configured names in
        config order, then names the config lacks.
        """
        manifest = make_manifest_obj("my_app", app_config=app_config)
        seed_failed(registry, "my_app", failed_name, ValueError("boom"))

        info = registry.build_manifest_info("my_app", manifest)

        assert [inst.instance_name for inst in info.instances] == expected_names

    def test_failed_instance_name_falls_back_when_no_manifest(self, registry: AppRegistry) -> None:
        """When no manifest is tracked for the app_key, the entry keeps its name and gets the ``Unknown`` class."""
        seed_failed(registry, "orphan_app", "orphan_app", ValueError("boom"))

        snapshot = registry.get_snapshot()

        assert snapshot.instances[0].instance_name == "orphan_app"
        assert snapshot.instances[0].class_name == "Unknown"
