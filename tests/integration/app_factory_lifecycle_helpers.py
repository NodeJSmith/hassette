"""Shared fixtures and helpers for the AppFactory/AppLifecycleService integration modules.

Test modules import the fixtures they use by name, including the autouse ``clear_cache``.
"""

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.schemas.app_config_shape import configured_instance_names
from hassette.schemas.app_snapshots import AppInstanceInfo
from tests.support.app_manifests import make_test_app_manifest
from tests.support.app_staging_helpers import clear_app_modules
from tests.support.outcomes import AnyNameOutcomes

if TYPE_CHECKING:
    from hassette.app.app import App
    from hassette.app.app_config import AppConfig
    from hassette.testing import HassetteHarness


def get_app(registry: AppRegistry, key: str, instance_name: str | None = None) -> "App[AppConfig]":
    """The named running instance of ``key``, or its first running one."""
    app = registry.get(key, instance_name)
    assert app is not None, f"expected app {key!r}[{instance_name}] to be registered"
    return app


def get_failed_by_key(registry: AppRegistry, app_key: str) -> list[AppInstanceInfo]:
    """Get failed app instances for a specific app_key."""
    snapshot = registry.get_snapshot()
    return [info for info in snapshot.instances if info.error is not None and info.app_key == app_key]


@pytest.fixture
def app_registry() -> AppRegistry:
    """Create a fresh AppRegistry instance."""
    return AppRegistry()


@pytest.fixture
def app_factory(hassette_with_app_handler: "HassetteHarness", app_registry: AppRegistry) -> AppFactory:
    """Create an AppFactory with real Hassette instance."""
    return AppFactory(hassette_with_app_handler.hassette, app_registry)


@pytest.fixture
async def app_lifecycle(
    hassette_with_app_handler: "HassetteHarness", app_registry: AppRegistry
) -> AsyncIterator[AppLifecycleService]:
    """Create an AppLifecycleService with real Hassette instance."""
    lifecycle = AppLifecycleService(hassette_with_app_handler.hassette, parent=None, registry=app_registry)
    yield lifecycle
    await lifecycle.shutdown_all()


def create_app(
    app_factory: AppFactory, app_registry: AppRegistry, manifest: AppManifest
) -> dict[str, "App[AppConfig]"]:
    """Register ``manifest``, create its instances, and return the running ones."""
    app_registry.set_manifests({manifest.app_key: manifest})
    create_instances(app_factory, app_registry, manifest)
    return app_registry.get_live_apps(manifest.app_key)


def create_instances(app_factory: AppFactory, app_registry: AppRegistry, manifest: AppManifest) -> None:
    """Create ``manifest``'s instances and write each result to the registry, as the lifecycle does.

    A sync twin of ``AppStartStopMixin._record_created`` that writes straight to the registry and sends no
    events, so these factory tests need no running lifecycle. Keep the result-to-status mapping in step with it.
    """
    results = app_factory.create_instances(
        manifest.app_key, manifest, configured_instance_names(manifest.app_config), outcomes=AnyNameOutcomes()
    )
    for name, result in results.items():
        if isinstance(result, Exception):
            app_registry.set_status(manifest.app_key, name, ResourceStatus.FAILED, error=result)
        else:
            app_registry.set_status(manifest.app_key, name, ResourceStatus.NOT_STARTED, app=result)


def remove_app(app_registry: AppRegistry, app_key: str) -> None:
    """Drop every entry of ``app_key`` from the registry, keeping the class cache."""
    for name in app_registry.get_instances(app_key):
        app_registry.set_status(app_key, name, ResourceStatus.STOPPED)


async def bring_up_app(
    app_factory: AppFactory, app_lifecycle: AppLifecycleService, app_registry: AppRegistry, manifest: AppManifest
) -> dict[str, "App[AppConfig]"]:
    """Create ``manifest``'s instances and initialize them, returning the created instances."""
    instances = create_app(app_factory, app_registry, manifest)
    await app_lifecycle.initialize_instances(manifest.app_key, instances, manifest, outcomes=AnyNameOutcomes())
    return instances


@pytest.fixture
def failing_manifest() -> AppManifest:
    """Manifest for the app whose ``on_initialize()`` always raises."""
    return make_test_app_manifest("failing", "failing_init_app.py", "FailingInitApp")


@pytest.fixture
def multi_instance_manifest() -> AppManifest:
    """Single-instance manifest for ``MultiInstanceApp``."""
    return make_test_app_manifest("multi_instance", "multi_instance_app.py", "MultiInstanceApp")


@pytest.fixture
async def running_multi_instance(
    app_factory: AppFactory,
    app_lifecycle: AppLifecycleService,
    app_registry: AppRegistry,
    multi_instance_manifest: AppManifest,
) -> dict[str, "App[AppConfig]"]:
    """``MultiInstanceApp`` created and initialized; returns its instances."""
    return await bring_up_app(app_factory, app_lifecycle, app_registry, multi_instance_manifest)


@pytest.fixture
async def initialized_failing(
    app_factory: AppFactory,
    app_lifecycle: AppLifecycleService,
    app_registry: AppRegistry,
    failing_manifest: AppManifest,
) -> dict[str, "App[AppConfig]"]:
    """``FailingInitApp`` created and put through its (failing) initialization; returns its instances."""
    return await bring_up_app(app_factory, app_lifecycle, app_registry, failing_manifest)


@pytest.fixture(autouse=True)
def clear_cache():
    """Clear the class cache before each test."""
    clear_app_modules()
    yield
    clear_app_modules()
