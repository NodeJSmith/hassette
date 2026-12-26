"""AppLifecycleService fixtures and mock factories for tests/unit/core/."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from hassette_wire import AppStatus, ResourceStatus

from hassette.core.app_lifecycle.change_detector import ChangeSet
from hassette.core.app_lifecycle.handler import AppHandler
from hassette.core.app_lifecycle.registry import AppRegistry, StatusChange
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.resources.shutdown_outcome import ShutdownOutcome
from hassette.testing import EventCapture
from hassette.types import Topic
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS
from tests.support.mock_hassette import make_mock_hassette

# Shared fixture/factory config values — named so re-tuning is a single-site edit.
APP_STARTUP_TIMEOUT_SECONDS = 30


@pytest.fixture
def mock_hassette() -> AsyncMock:
    """Create a mock Hassette instance with config for AppLifecycleService tests."""
    hassette = make_mock_hassette(
        sealed=False,
        dev_mode=True,
        logging={"app_handler": "DEBUG"},
        lifecycle={"app_startup_timeout_seconds": APP_STARTUP_TIMEOUT_SECONDS},
    )
    hassette.send_event = AsyncMock()
    hassette.command_executor = MagicMock()
    hassette.command_executor.reconcile_registrations = AsyncMock()
    hassette.bus_service = MagicMock()
    hassette.bus_service.router = MagicMock()
    hassette.bus_service.router.get_listeners_by_owner = Mock(return_value=[])
    hassette.scheduler_service = MagicMock()
    hassette.session_id = 1
    hassette.try_session_id.return_value = 1
    return hassette


@pytest.fixture
def app_handler_mock_hassette() -> AsyncMock:
    """Create a mock Hassette instance for AppHandler construction/facade tests.

    Distinct from `mock_hassette` above (which is tuned for `AppLifecycleService` tests) --
    shared by test_app_handler_facade.py and test_app_handler_readiness.py, which both need
    an `AppHandler` built against a mock Hassette rather than a real `AppLifecycleService`.
    """
    hassette = make_mock_hassette(
        sealed=False,
        dev_mode=False,
        logging={"log_level": "DEBUG"},
        lifecycle={"app_startup_timeout_seconds": APP_STARTUP_TIMEOUT_SECONDS},
    )
    hassette.send_event = AsyncMock()
    hassette.bus_service.router = MagicMock()
    hassette.session_id = 1
    hassette.try_session_id.return_value = 1
    return hassette


@pytest.fixture
def app_handler(app_handler_mock_hassette: MagicMock) -> AppHandler:
    with (
        patch("hassette.core.app_lifecycle.service.AppFactory"),
        patch("hassette.core.app_lifecycle.service.AppChangeDetector"),
    ):
        handler = AppHandler(app_handler_mock_hassette)
    return handler


def assert_load_completed_count(event_capture: EventCapture, expected: int) -> None:
    """Assert how many APP_LOAD_COMPLETED broadcasts fired.

    That topic is the signal a connected dashboard refetches on, so most lifecycle tests care
    about its exact count -- zero (nothing worth telling anyone about) or one (exactly one
    broadcast, not a duplicate).
    """
    completed = event_capture.by_topic(Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED)
    assert len(completed) == expected, f"expected {expected} APP_LOAD_COMPLETED event(s), got {len(completed)}"


def app_state_payloads(event_capture: EventCapture, status: ResourceStatus) -> list[Any]:
    """Return the captured APP_STATE_CHANGED payloads whose ``status`` matches, in emission order."""
    return [
        payload
        for payload in event_capture.payloads(Topic.HASSETTE_EVENT_APP_STATE_CHANGED)
        if payload.status == status
    ]


async def assert_acquires_app_key_lock_once(
    lifecycle_service: AppLifecycleService,
    app_key: str,
    operation: Callable[[], Awaitable[Any]],
) -> None:
    """Run `operation` and assert it acquired `app_key`'s lock exactly once, then released it.

    Every public lifecycle entry point that touches one app_key must take that key's lock once
    for its whole sequence rather than delegating to another public, lock-acquiring method
    partway through. Doing the latter would hang forever on the non-reentrant `asyncio.Lock`,
    so the `wait_for` here is load-bearing: it turns that deadlock into a test failure instead
    of a stuck test run.

    Per-operation mock setup stays in the calling test -- only the lock assertion is shared.
    """
    lock = lifecycle_service._get_app_key_lock(app_key)
    lock.acquire = AsyncMock(wraps=lock.acquire)  # pyright: ignore[reportAttributeAccessIssue]

    await asyncio.wait_for(operation(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

    assert lock.acquire.call_count == 1
    assert not lock.locked()


def stub_detected_changes(lifecycle_service: AppLifecycleService, changes: ChangeSet) -> AsyncMock:
    """Make `detect_changes` report `changes`, and stub `apply_changes` so nothing is really applied.

    Tests of `handle_change_event`'s own decisions -- whether it applies, defers, or broadcasts --
    drive the detector's verdict directly rather than building configs for it to diff, and assert
    against the `apply_changes` stub this leaves behind, which is returned.
    """
    apply_changes = AsyncMock()
    lifecycle_service.change_detector.detect_changes = Mock(return_value=changes)  # pyright: ignore[reportAttributeAccessIssue]
    lifecycle_service.apply_changes = apply_changes  # pyright: ignore[reportAttributeAccessIssue]
    return apply_changes


def set_registry_apps(registry: MagicMock, apps: dict[str, dict[str, Any]]) -> None:
    """Configure a mock AppRegistry's app-lookup methods from an apps-shaped dict.

    Mirrors the real AppRegistry's `__contains__`, `app_keys()`, and
    `get_live_apps()` behavior so lifecycle-service code exercising those
    methods sees consistent state.
    """
    registry.__contains__ = Mock(side_effect=lambda key: key in apps)
    registry.app_keys = Mock(side_effect=lambda: list(apps.keys()))
    registry.get_live_apps = Mock(side_effect=lambda key: apps.get(key, {}).copy())
    registry.get = Mock(
        side_effect=lambda key, instance_name=None: (
            next(iter(apps.get(key, {}).values()), None)
            if instance_name is None
            else apps.get(key, {}).get(instance_name)
        )
    )


def fake_set_status(
    app_key: str,
    instance_name: str,
    to: ResourceStatus,
    *,
    error: Exception | None = None,
    **_kwargs: Any,
) -> StatusChange:
    """A mock registry's ``set_status``: every write is a change from NOT_STARTED, so each one emits.

    The revision and rollup are placeholders: these tests assert which writes were made, not their ordering.
    """
    return StatusChange(
        app_key=app_key,
        instance_name=instance_name,
        class_name="TestApp",
        previous=ResourceStatus.NOT_STARTED,
        status=to,
        status_revision=0,
        app_status=AppStatus.RUNNING,
        error=error if to is ResourceStatus.FAILED else None,
    )


def status_writes(registry: MagicMock) -> list[tuple[str, ResourceStatus]]:
    """The ``(instance_name, status)`` pairs written through a mock registry's ``set_status``, in order."""
    return [(c.args[1], c.args[2]) for c in registry.set_status.call_args_list]


def last_written_status(registry: MagicMock, app_key: str, instance_name: str) -> ResourceStatus:
    """A mock registry's ``get_status``: the last status written for the instance, NOT_STARTED before any write."""
    for c in reversed(registry.set_status.call_args_list):
        if c.args[0] == app_key and c.args[1] == instance_name:
            return c.args[2]
    return ResourceStatus.NOT_STARTED


def failure_writes(registry: MagicMock) -> list[Any]:
    """The ``set_status`` calls that wrote FAILED through a mock registry, in order."""
    return [c for c in registry.set_status.call_args_list if c.args[2] is ResourceStatus.FAILED]


@pytest.fixture
def mock_registry() -> MagicMock:
    """Create a mock AppRegistry instance."""
    registry = MagicMock()
    registry.set_status = Mock(side_effect=fake_set_status)
    registry.get_needs_restart = Mock(return_value=None)
    registry.get_instances = Mock(return_value={})
    registry.all_apps = Mock(return_value=[])
    registry.clear_all = Mock()
    registry.get_manifest = Mock(return_value=None)
    registry.refusal_reason = Mock(return_value=None)
    registry.get_status = Mock(side_effect=lambda app_key, name: last_written_status(registry, app_key, name))
    registry.is_debug_captured = Mock(return_value=False)
    registry.set_manifests = Mock()
    registry.set_only_apps = Mock()
    set_registry_apps(registry, {})
    registry.manifests = {}
    registry.enabled_manifests = {}
    registry.active_manifests = {}
    registry.autostart_manifests = {}
    registry.only_apps = frozenset()
    registry.get_snapshot = Mock()
    registry.stale_failed_names = Mock(return_value=[])
    registry.display_names = Mock(return_value=["test_instance"])
    registry.tracked_names = Mock(return_value=set())
    registry.block_app = Mock()
    registry.unblock_apps = Mock(return_value=set())
    registry.is_blocked = Mock(return_value=False)
    return registry


@pytest.fixture
def mock_factory() -> MagicMock:
    """Create a mock AppFactory.

    ``create_instances`` returns a new App under the default instance name, so it is treated as newly
    created — the "fresh start" default.  Tests verifying the pre-existing guard override this with a
    specific return value (e.g. ``Mock(return_value={"other": app})``).
    """
    factory = MagicMock()
    factory.create_instances = Mock(return_value={"test_instance": make_mock_app_instance()})
    return factory


@pytest.fixture
def mock_manifest() -> MagicMock:
    """Create a mock AppManifest instance."""
    manifest = MagicMock()
    manifest.class_name = "TestApp"
    manifest.app_key = "test_app"
    manifest.full_path = Path("/apps/test_app.py")
    manifest.display_name = "Test App"
    manifest.enabled = True
    manifest.app_config = {"instance_name": "test_instance"}
    return manifest


def make_mock_app_instance(*, instance_name: str = "test_instance", class_name: str = "MockApp") -> AsyncMock:
    """Create a mock App instance with bus/scheduler stubs."""
    app = AsyncMock()
    app.instance_name = instance_name
    app.app_config = MagicMock(instance_name=instance_name)
    app.app_key = "test_app"
    app.status = ResourceStatus.NOT_STARTED
    app.class_name = class_name
    app.initialize = AsyncMock()
    app.shutdown = AsyncMock(return_value=ShutdownOutcome())
    app._shutdown_deadline = None
    app._skip_own_shutdown_hooks = False
    app.shutdown_outcome = None
    app.debug_capture = False
    app.set_debug_capture = Mock()
    app.ready_event = asyncio.Event()
    app.logger = Mock()
    app.lifecycle_logger = Mock()
    app.bus = MagicMock()
    app.bus.get_listeners = Mock(return_value=[])
    app.bus.owner_id = f"{class_name}.{instance_name}"
    app.scheduler = MagicMock()
    app.scheduler.get_job_db_ids = Mock(return_value=[])
    app.integration._close = Mock()
    app.scheduler.remove_all_jobs = Mock()
    return app


@pytest.fixture
def mock_app_instance() -> AsyncMock:
    return make_mock_app_instance()


@pytest.fixture
def lifecycle_service(
    mock_hassette: MagicMock, mock_registry: MagicMock, mock_factory: MagicMock
) -> AppLifecycleService:
    """Create an AppLifecycleService with mocked dependencies."""
    with (
        patch("hassette.core.app_lifecycle.service.AppFactory", return_value=mock_factory),
        patch("hassette.core.app_lifecycle.service.AppChangeDetector"),
    ):
        service = AppLifecycleService(mock_hassette, parent=None, registry=mock_registry)
    service.factory = mock_factory
    return service


@pytest.fixture
def real_registry_service(mock_hassette: MagicMock, mock_factory: MagicMock) -> AppLifecycleService:
    """An AppLifecycleService over a real ``AppRegistry`` (``service.registry``), for tests of registry state."""
    with (
        patch("hassette.core.app_lifecycle.service.AppFactory", return_value=mock_factory),
        patch("hassette.core.app_lifecycle.service.AppChangeDetector"),
    ):
        service = AppLifecycleService(mock_hassette, parent=None, registry=AppRegistry())
    service.factory = mock_factory
    return service
