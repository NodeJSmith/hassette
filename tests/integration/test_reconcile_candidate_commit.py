"""Lifecycle reconciliation through the real candidate build, commit and ``HassetteConfig.adopt``.

Each test writes the config to the harness's real TOML file (``tests/support/app_reconcile_helpers.py``), so the
registry and the live config end up as the real commit leaves them, not as a stub says.
"""

import os
import shutil
from collections.abc import Iterator
from unittest.mock import patch

import pytest

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle_service import AppLifecycleService
from hassette.testing import HassetteHarness, wait_for
from tests.support.app_reconcile_helpers import commit_config, preserve_config_file, reconcile_to_config
from tests.support.helpers import create_app_manifest, write_app

APP_SOURCE = """
from hassette import App


class {class_name}(App):
    pass
"""


@pytest.fixture
def lifecycle(hassette_with_app_handler_custom_config: HassetteHarness) -> Iterator[AppLifecycleService]:
    """The harness's lifecycle service, with its config and TOML restored and its app dir emptied afterwards."""
    harness = hassette_with_app_handler_custom_config
    app_dir = harness.config.apps.directory
    service = harness.app_handler.lifecycle
    with preserve_config_file(service):
        yield service
    for path in app_dir.iterdir():
        if path.is_file():
            path.unlink()
        elif path.is_dir() and path.name == "__pycache__":
            shutil.rmtree(path)


def deploy_files(lifecycle: AppLifecycleService, *suffixes: str, enabled: bool = True) -> list[AppManifest]:
    """Manifests for ``suffixes``, with their app modules written under the config's app dir."""
    app_dir = lifecycle.hassette.config.apps.directory
    manifests = [create_app_manifest(suffix=suffix, app_dir=app_dir, enabled=enabled) for suffix in suffixes]
    for manifest in manifests:
        write_app(app_dir, manifest.filename, APP_SOURCE.format(class_name=manifest.class_name))
    return manifests


class TestCommitCandidate:
    async def test_the_registry_and_config_hold_the_new_manifest_not_the_old_one(
        self, lifecycle: AppLifecycleService
    ) -> None:
        """Committing a candidate swaps its manifests into the live config and the registry, replacing the old ones."""
        (old,) = deploy_files(lifecycle, "commit", enabled=False)
        await commit_config(lifecycle, [old])
        assert lifecycle.registry.manifests[old.app_key].app_config == old.app_config, "Precondition: old committed"

        new = old.model_copy(update={"app_config": [{"instance_name": old.app_key, "marker": "new"}]})
        await commit_config(lifecycle, [new])

        committed = lifecycle.registry.manifests[old.app_key]
        assert committed.app_config == new.app_config
        assert committed.app_config != old.app_config
        assert lifecycle.hassette.config.apps.manifests[old.app_key].app_config == new.app_config


class TestOnlyAppRegistryAgreement:
    """Pin: registry.only_apps must equal the value passed to detect_changes."""

    async def test_detect_changes_and_the_registry_both_get_the_candidate_configs_only_apps(
        self, lifecycle: AppLifecycleService
    ) -> None:
        """detect_changes filters by the --app filter of the config being reconciled to, and the commit installs it."""
        pinned, other = deploy_files(lifecycle, "pinned", "other")
        detector = lifecycle.change_detector
        assert lifecycle.registry.only_apps == frozenset(), "Precondition: no filter is installed"

        with patch.object(detector, "detect_changes", wraps=detector.detect_changes) as detect:
            await reconcile_to_config(lifecycle, [pinned, other], only_apps=(pinned.app_key,))

        detect.assert_called_once()
        assert detect.call_args.kwargs["only_apps"] == frozenset({pinned.app_key})
        assert lifecycle.registry.only_apps == frozenset({pinned.app_key})
        await wait_for(lambda: lifecycle.registry.get(pinned.app_key) is not None, desc="the pinned app starts")
        assert lifecycle.registry.get(other.app_key) is None, "The --app filter blocks the other app"


class TestQueuedPreReleasePaths:
    async def test_a_queued_pre_release_path_reaches_the_reload_all_rule(self, lifecycle: AppLifecycleService) -> None:
        """A pre-release helper edit, queued with a real manifest change, reaches the first post-release reload-all."""
        app_dir = lifecycle.hassette.config.apps.directory
        pre_helper = write_app(app_dir, f"pre_helper_{os.urandom(4).hex()}.py", "VALUE = 1\n")
        post_helper = write_app(app_dir, f"post_helper_{os.urandom(4).hex()}.py", "VALUE = 1\n")
        (added,) = deploy_files(lifecycle, "queuedadd")
        coordinator = lifecycle.bootstrap_coordinator

        with patch.object(coordinator, "is_released", return_value=False):
            await reconcile_to_config(lifecycle, [added], changed_paths=frozenset({pre_helper}))

        pending = lifecycle._pending_reconciliation
        assert pending is not None, "the real detector reported the added app, so the change queued"
        assert pending.changed_paths == frozenset({pre_helper})
        assert added.app_key not in pending.original_apps_config

        with patch.object(lifecycle, "_plan_reload_all", wraps=lifecycle._plan_reload_all) as plan:
            await lifecycle.handle_change_event(frozenset({post_helper}))

        plan.assert_awaited_once()
        assert plan.await_args is not None
        assert plan.await_args.args[1] == frozenset({pre_helper, post_helper})
        assert lifecycle._pending_reconciliation is None
        await wait_for(lambda: lifecycle.registry.get(added.app_key) is not None, desc="the queued app starts")
