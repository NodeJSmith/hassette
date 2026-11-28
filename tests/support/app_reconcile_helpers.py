"""Helpers that drive ``AppLifecycleService`` through its real candidate build and commit.

``reconcile_to_config()`` and ``commit_config()`` write the app config (and the ``--app`` filter) to the
harness config's real TOML file, then let ``_build_candidate``, ``_commit_candidate`` and ``HassetteConfig.adopt``
run unstubbed, so a test sees what the registry and the live config hold once they have.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle_service import AppLifecycleService
from tests.support.harness import preserve_config
from tests.support.helpers import write_app_toml

NO_CHANGED_PATHS: frozenset[Path] = frozenset()


def write_config_file(
    lifecycle: AppLifecycleService, apps: Iterable[AppManifest], *, only_apps: tuple[str, ...] = ()
) -> None:
    """Write ``apps`` and the ``--app`` filter to the live config's TOML file, which the next candidate reads."""
    config = lifecycle.hassette.config
    write_app_toml(next(iter(config.toml_files)), app_dir=config.apps.directory, apps=list(apps), only_apps=only_apps)


async def reconcile_to_config(
    lifecycle: AppLifecycleService,
    apps: Iterable[AppManifest],
    *,
    only_apps: tuple[str, ...] = (),
    changed_paths: frozenset[Path] = NO_CHANGED_PATHS,
) -> None:
    """Write the config to disk, then run one reconcile pass: detect, commit the config, apply the changes."""
    write_config_file(lifecycle, apps, only_apps=only_apps)
    await lifecycle.handle_change_event(changed_paths)


async def commit_config(
    lifecycle: AppLifecycleService, apps: Iterable[AppManifest], *, only_apps: tuple[str, ...] = ()
) -> None:
    """Write the config to disk, build a candidate from it and commit it, with no detection or app changes."""
    write_config_file(lifecycle, apps, only_apps=only_apps)
    await lifecycle._commit_candidate(lifecycle._build_candidate(raise_invalid=True))


@contextmanager
def preserve_config_file(lifecycle: AppLifecycleService) -> Iterator[None]:
    """Restore the live config and its TOML file after a test that rewrote them."""
    config = lifecycle.hassette.config
    toml_file = next(iter(config.toml_files))
    original = toml_file.read_text(encoding="utf-8")
    try:
        with preserve_config(config):
            yield
    finally:
        toml_file.write_text(original, encoding="utf-8")
