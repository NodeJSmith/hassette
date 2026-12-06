"""Integration tests for AppFactory and AppLifecycleService."""

import contextvars
import logging
import sys
import traceback
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_factory import AppFactory
from hassette.core.app_lifecycle_common import AppAdmissionMode
from hassette.core.app_lifecycle_service import AppLifecycleService
from hassette.core.app_registry import AppRegistry
from hassette.exceptions import AppPrecheckFailedError, InvalidInheritanceError
from hassette.resources import lifecycle as lifecycle_module
from hassette.schemas.app_snapshots import AppInstanceInfo
from hassette.utils import app_utils
from tests.support.app_manifests import make_test_app_manifest
from tests.support.app_staging_helpers import clear_app_modules
from tests.support.outcomes import AnyNameOutcomes

if TYPE_CHECKING:
    from hassette import HassetteConfig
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


def create_instances(
    app_factory: AppFactory, app_registry: AppRegistry, manifest: AppManifest, *, force_reload: bool = False
) -> None:
    """Create ``manifest``'s instances and write each result to the registry, as the lifecycle does.

    A sync twin of ``AppStartStopMixin._record_created`` that writes straight to the registry and sends no
    events, so these factory tests need no running lifecycle. Keep the result-to-status mapping in step with it.
    """
    results = app_factory.create_instances(
        manifest.app_key, manifest, force_reload=force_reload, outcomes=AnyNameOutcomes()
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


class TestAppFactoryIntegration:
    """Integration tests for AppFactory with real app classes."""

    def test_factory_loads_real_app_class(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Verify factory loads actual MyApp class from filesystem."""
        manifest = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        create_app(app_factory, app_registry, manifest)

        assert "my_app" in app_registry
        app_instance = get_app(app_registry, "my_app")
        assert app_instance.__class__.__name__ == "MyApp"

    def test_load_class_from_empty_context(self, app_factory: AppFactory):
        """A forced class load succeeds without the Hassette contextvars set (#2478).

        uvicorn runs each request in an empty ``contextvars.Context``, so a web-triggered reload
        reaches the loader with no ambient Hassette instance or config.
        """
        manifest = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        app_class = contextvars.Context().run(app_factory.load_class, "my_app", manifest, force_reload=True)

        assert app_class is not None
        assert app_class.__name__ == "MyApp"

    def test_factory_creates_real_app_instance(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Verify created instance is actual App subclass with working methods."""
        manifest = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        create_app(app_factory, app_registry, manifest)

        app_instance = get_app(app_registry, "my_app")
        # Verify it has expected App attributes
        assert hasattr(app_instance, "bus")
        assert hasattr(app_instance, "scheduler")
        assert hasattr(app_instance, "api")
        assert hasattr(app_instance, "app_config")

    def test_factory_validates_config_with_pydantic(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Config validation works with real AppConfig subclass."""
        manifest = make_test_app_manifest(
            "my_app",
            "my_app.py",
            "MyApp",
            app_config={"instance_name": "test_instance", "test_entity": "light.kitchen"},
        )

        create_app(app_factory, app_registry, manifest)

        app_instance = get_app(app_registry, "my_app")
        assert app_instance.app_config.model_dump()["test_entity"] == "light.kitchen"

    def test_factory_creates_multiple_instances(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Creates separate instances with different configs."""
        manifest = make_test_app_manifest(
            "multi_instance",
            "multi_instance_app.py",
            "MultiInstanceApp",
            app_config=[
                {"instance_name": "instance_0", "value": "first"},
                {"instance_name": "instance_1", "value": "second"},
            ],
        )

        create_app(app_factory, app_registry, manifest)

        assert len(app_registry.get_live_apps("multi_instance")) == 2
        assert app_registry.get("multi_instance", "instance_0") is not None
        assert app_registry.get("multi_instance", "instance_1") is not None

    def test_factory_instances_have_unique_configs(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Each instance has its own validated config."""
        manifest = make_test_app_manifest(
            "multi_instance",
            "multi_instance_app.py",
            "MultiInstanceApp",
            app_config=[
                {"instance_name": "instance_0", "value": "first"},
                {"instance_name": "instance_1", "value": "second"},
            ],
        )

        create_app(app_factory, app_registry, manifest)

        instance_0 = app_registry.get("multi_instance", "instance_0")
        instance_1 = app_registry.get("multi_instance", "instance_1")
        assert instance_0 is not None
        assert instance_1 is not None
        assert instance_0.app_config.model_dump()["value"] == "first"
        assert instance_1.app_config.model_dump()["value"] == "second"

    def test_factory_records_failure_for_invalid_module(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Records failure when module path is wrong."""
        manifest = make_test_app_manifest("invalid", "nonexistent_file.py", "SomeClass")

        create_app(app_factory, app_registry, manifest)

        assert "invalid" not in app_registry
        failed = get_failed_by_key(app_registry, "invalid")
        assert len(failed) == 1

    def test_factory_records_failure_for_missing_class(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Records failure when class doesn't exist in module."""
        manifest = make_test_app_manifest("invalid", "my_app.py", "NonExistentClass")

        create_app(app_factory, app_registry, manifest)

        assert "invalid" not in app_registry
        failed = get_failed_by_key(app_registry, "invalid")
        assert len(failed) == 1

    def test_factory_records_failure_for_invalid_config(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Pydantic validation failure with real config class."""
        # MyAppUserConfig has test_entity as str, not a complex object
        manifest = make_test_app_manifest(
            "my_app",
            "my_app.py",
            "MyApp",
            app_config={"instance_name": "test", "test_entity": {"invalid": "type"}},
        )

        create_app(app_factory, app_registry, manifest)

        # Should fail validation
        assert "my_app" not in app_registry or len(app_registry.get_live_apps("my_app")) == 0
        failed = get_failed_by_key(app_registry, "my_app")
        assert len(failed) == 1

    def test_factory_caches_loaded_class(self, app_factory: AppFactory, app_registry: AppRegistry):
        """Second call returns same class object."""
        manifest = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        create_app(app_factory, app_registry, manifest)
        first_instance = get_app(app_registry, "my_app")
        first_class = first_instance.__class__

        # Clear registry but keep class cache
        remove_app(app_registry, "my_app")

        create_instances(app_factory, app_registry, manifest)
        second_instance = get_app(app_registry, "my_app")
        second_class = second_instance.__class__

        assert first_class is second_class

    def test_factory_force_reload_recovers_previously_failed_class(
        self, app_factory: AppFactory, app_registry: AppRegistry
    ):
        """force_reload=True retries a cached load failure so a fixed app loads again.

        Regression for #1005: a manual reload of a previously-failed app must re-import
        from disk rather than re-raising the cached failure.
        """
        manifest = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        # Simulate a prior failed load (e.g. a syntax error the user has since fixed).
        app_utils.APP_MODULES[manifest.full_path] = app_utils.AppModuleRecord(
            name=None, module=None, import_failure=ImportError("boom")
        )
        try:
            # Without force_reload the cached failure blocks loading — no instance is created.
            create_app(app_factory, app_registry, manifest)
            assert "my_app" not in app_registry
            assert app_utils.cached_load_error(manifest.full_path, manifest.class_name) is not None

            # With force_reload the failure is retried and the app loads from disk.
            create_instances(app_factory, app_registry, manifest, force_reload=True)
            assert "my_app" in app_registry
            assert app_utils.cached_load_error(manifest.full_path, manifest.class_name) is None
        finally:
            app_utils.APP_MODULES.pop(manifest.full_path, None)


class TestAppLifecycleServiceIntegration:
    """Integration tests for AppLifecycleService with real app instances."""

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_lifecycle_initializes_real_app(self, app_registry: AppRegistry):
        """Calls real on_initialize() hook."""
        # Verify the app was initialized (status should be RUNNING after mark_ready)
        app_instance = get_app(app_registry, "multi_instance")
        assert app_instance.status == ResourceStatus.RUNNING

    async def test_lifecycle_marks_app_ready(
        self,
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        multi_instance_manifest: AppManifest,
    ):
        """App status transitions to RUNNING after init."""
        instances = create_app(app_factory, app_registry, multi_instance_manifest)

        # Before initialization
        app_instance = get_app(app_registry, "multi_instance")
        assert app_instance.status != ResourceStatus.RUNNING

        await app_lifecycle.initialize_instances(
            "multi_instance", instances, multi_instance_manifest, outcomes=AnyNameOutcomes()
        )

        # After initialization
        assert app_instance.status == ResourceStatus.RUNNING

    async def test_lifecycle_initializes_multiple_instances(
        self, app_factory: AppFactory, app_lifecycle: AppLifecycleService, app_registry: AppRegistry
    ):
        """All instances in dict get initialized."""
        manifest = make_test_app_manifest(
            "multi_instance",
            "multi_instance_app.py",
            "MultiInstanceApp",
            app_config=[
                {"instance_name": "instance_0", "value": "first"},
                {"instance_name": "instance_1", "value": "second"},
            ],
        )
        await bring_up_app(app_factory, app_lifecycle, app_registry, manifest)

        # Both instances should be running
        instance_0 = app_registry.get("multi_instance", "instance_0")
        instance_1 = app_registry.get("multi_instance", "instance_1")
        assert instance_0 is not None
        assert instance_1 is not None
        assert instance_0.status == ResourceStatus.RUNNING
        assert instance_1.status == ResourceStatus.RUNNING

    async def test_lifecycle_handles_init_exception(
        self, app_registry: AppRegistry, initialized_failing: dict[str, "App[AppConfig]"]
    ):
        """App raising in on_initialize() is caught (the fixture's initialization did not raise)."""
        # App should be marked as stopped
        app_instance = app_registry.get("failing", "failing")
        assert app_instance is None, "Failed app instance should be removed from registry after init failure"
        assert initialized_failing["failing"].status == ResourceStatus.STOPPED, (
            "Failed app instance should be marked as STOPPED after init failure"
        )

    @pytest.mark.usefixtures("initialized_failing")
    async def test_lifecycle_records_exception_failure(self, app_registry: AppRegistry):
        """Exception recorded in registry."""
        # Failure should be recorded
        failed = get_failed_by_key(app_registry, "failing")
        assert len(failed) == 1
        assert failed[0].error_message is not None
        assert "Intentional init failure" in failed[0].error_message

    async def test_lifecycle_logs_init_failure_exactly_once(
        self,
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        failing_manifest: AppManifest,
        caplog: pytest.LogCaptureFixture,
    ):
        """A single ``on_initialize()`` failure produces exactly one ERROR-level log record.

        Regression test for #1826: the same exception used to be logged as three stacked
        ERROR tracebacks -- ``run_hooks()``'s ``handle_failed()`` call, the initialization
        coordinator's exception reporter, and ``AppLifecycleService.initialize_instances()``'s
        own catch. The attempt now logs the one ERROR and raises an already-reported
        ``ResourceFailedError``; the outer layers hand it to the channel, which adds one WARNING and no ERROR.
        """
        instances = create_app(app_factory, app_registry, failing_manifest)

        # Each Resource's own logger, and each App's lifecycle logger, gets an explicit level set
        # (INFO by default) in _setup_logger(), which shadows the ancestor "hassette" logger's
        # level for isEnabledFor() checks -- caplog.at_level(logger="hassette") alone would not
        # unblock DEBUG records from these specific loggers. run_hooks() and the initialization
        # coordinator write through the lifecycle logger.
        for inst in instances.values():
            inst.logger.setLevel(logging.DEBUG)
            inst.lifecycle_logger.setLevel(logging.DEBUG)
        app_lifecycle.logger.setLevel(logging.DEBUG)

        with caplog.at_level(logging.DEBUG, logger="hassette"):
            await app_lifecycle.initialize_instances("failing", instances, failing_manifest, outcomes=AnyNameOutcomes())

        # Only count records from the loggers involved in this init failure. The module-scoped
        # harness autostarts the configured test apps (MyAppSync schedules a job ~1s after boot),
        # so unrelated framework errors can land inside this capture window.
        init_failure_loggers = {
            app_lifecycle.logger.name,
            *(inst.logger.name for inst in instances.values()),
            *(inst.lifecycle_logger.name for inst in instances.values()),
        }
        init_records = [record for record in caplog.records if record.name in init_failure_loggers]

        error_records = [record for record in init_records if record.levelno == logging.ERROR]
        assert len(error_records) == 1, (
            f"expected exactly one ERROR record for the init failure, got {len(error_records)}: "
            f"{[record.getMessage() for record in error_records]}"
        )
        surviving_record = error_records[0]
        assert "Intentional init failure" in surviving_record.getMessage()
        # The failure channel logs the traceback as structured exc_info; it must carry the failing
        # app's own file:line, not just framework frames.
        assert surviving_record.exc_info is not None
        formatted_traceback = "".join(traceback.format_exception(*surviving_record.exc_info))
        assert "failing_init_app.py" in formatted_traceback

    async def test_lifecycle_continues_after_failed_instance(
        self,
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        multi_instance_manifest: AppManifest,
        failing_manifest: AppManifest,
    ):
        """Other instances still initialize after one fails."""
        # Create failing app first
        app_registry.set_manifests({"failing": failing_manifest})
        create_instances(app_factory, app_registry, failing_manifest)

        # Create succeeding app
        app_registry.set_manifests({"failing": failing_manifest, "multi_instance": multi_instance_manifest})
        create_instances(app_factory, app_registry, multi_instance_manifest)

        # Initialize all together
        failing_instances = app_registry.get_live_apps("failing")
        success_instances = app_registry.get_live_apps("multi_instance")

        await app_lifecycle.initialize_instances(
            "failing", failing_instances, failing_manifest, outcomes=AnyNameOutcomes()
        )
        await app_lifecycle.initialize_instances(
            "multi_instance", success_instances, multi_instance_manifest, outcomes=AnyNameOutcomes()
        )

        # Failing app should be stopped
        assert failing_instances["failing"].status == ResourceStatus.STOPPED
        assert app_registry.get("failing", "failing") is None, (
            "Failed app instance should be removed from registry after init failure"
        )
        # Success app should be running
        success_instance = get_app(app_registry, "multi_instance")
        assert success_instance.status == ResourceStatus.RUNNING

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_lifecycle_shuts_down_real_app(self, app_lifecycle: AppLifecycleService, app_registry: AppRegistry):
        """Calls real shutdown() and cleanup() methods."""
        app_instance = get_app(app_registry, "multi_instance")
        assert app_instance.status == ResourceStatus.RUNNING

        # Shutdown should not raise
        await app_lifecycle.shutdown_instance(app_instance, outcomes=AnyNameOutcomes())

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_lifecycle_shutdown_all_clears_registry(
        self, app_lifecycle: AppLifecycleService, app_registry: AppRegistry
    ):
        """After shutdown_all, registry is empty."""
        assert len(app_registry.all_apps()) > 0

        await app_lifecycle.shutdown_all()

        assert len(app_registry.all_apps()) == 0


def collect_reports(
    hassette_harness: "HassetteHarness", monkeypatch: pytest.MonkeyPatch, inst: "App[AppConfig]"
) -> list[BaseException]:
    """Route ``inst``'s failure-sink entries into the returned list; the shared harness's other apps are ignored."""
    reports: list[BaseException] = []

    def sink(owner: object, exc: BaseException) -> None:
        if owner is inst:
            reports.append(exc)

    monkeypatch.setattr(hassette_harness.hassette, "failure_sink", sink)
    return reports


def reported_errors(
    caplog: pytest.LogCaptureFixture, lifecycle: AppLifecycleService, inst: "App[AppConfig]"
) -> list[logging.LogRecord]:
    """``inst``'s and the lifecycle service's ERROR records."""
    loggers = {lifecycle.logger.name, inst.logger.name, inst.lifecycle_logger.name}
    return [r for r in caplog.records if r.name in loggers and r.levelno >= logging.ERROR]


class TestAppLayerReportsOnceThroughTheRealChannel:
    """The app-layer failure paths each report exactly once through the real failure channel (spec 171 D5, D7)."""

    async def test_the_startup_timeout_is_reported_once_with_its_note(
        self,
        hassette_with_app_handler: "HassetteHarness",
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ):
        """The deadline firing on the real shielded ``initialize()`` is this site's one report; the cancelled
        attempt adds nothing.
        """
        monkeypatch.setattr(AppLifecycleService, "startup_timeout", property(lambda _self: 0.2))
        manifest = make_test_app_manifest("gated_timeout", "gated_init_app.py", "GatedInitApp")
        instances = create_app(app_factory, app_registry, manifest)
        inst = instances["gated_timeout"]
        # GatedInitApp blocks in on_initialize until its module-level GATE is set, which is what makes the
        # startup deadline fire. The factory loads the module under its own name, so reset that copy: a GATE
        # left set by an earlier test would let on_initialize finish before the deadline.
        sys.modules[type(inst).__module__].reset()
        reports = collect_reports(hassette_with_app_handler, monkeypatch, inst)

        with caplog.at_level(logging.DEBUG, logger="hassette"):
            await app_lifecycle.initialize_instances(manifest.app_key, instances, manifest, outcomes=AnyNameOutcomes())

        errors = reported_errors(caplog, app_lifecycle, inst)
        assert len(errors) == 1, [r.getMessage() for r in errors]
        assert len(reports) == 1, reports
        assert isinstance(reports[0], TimeoutError)
        assert "app 'gated_timeout' (GatedInitApp) timed out while starting" in getattr(reports[0], "__notes__", [])
        assert inst.status == ResourceStatus.STOPPED

    @pytest.mark.parametrize(
        "error", [RuntimeError("init boom"), TimeoutError("hook timed out")], ids=["raise", "own-timeout"]
    )
    async def test_an_init_hook_failure_is_reported_once_and_the_app_layer_adds_a_warning(
        self,
        hassette_with_app_handler: "HassetteHarness",
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        failing_manifest: AppManifest,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        error: Exception,
    ):
        """The attempt reports the hook's failure; the app layer hands the ``ResourceFailedError`` it receives to
        the channel, which logs one WARNING. A hook's own ``TimeoutError`` is not the startup deadline.
        """
        instances = create_app(app_factory, app_registry, failing_manifest)
        inst = instances["failing"]

        async def fail() -> None:
            raise error

        monkeypatch.setattr(inst, "on_initialize", fail)
        reports = collect_reports(hassette_with_app_handler, monkeypatch, inst)

        with caplog.at_level(logging.DEBUG, logger="hassette"):
            await app_lifecycle.initialize_instances(
                failing_manifest.app_key, instances, failing_manifest, outcomes=AnyNameOutcomes()
            )

        errors = reported_errors(caplog, app_lifecycle, inst)
        assert len(errors) == 1, [r.getMessage() for r in errors]
        assert reports == [error]
        warnings = [
            r
            for r in caplog.records
            if r.name == inst.lifecycle_logger.name
            and r.levelno == logging.WARNING
            and "failed to initialize" in r.getMessage()
        ]
        assert [r.getMessage() for r in warnings] == [
            f"{inst.unique_name} failed: {inst.unique_name} failed to initialize ({type(error).__name__})"
        ]

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_a_shutdown_hook_failure_through_shutdown_instance_is_reported_once(
        self,
        hassette_with_app_handler: "HassetteHarness",
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ):
        inst = get_app(app_registry, "multi_instance")
        reports = collect_reports(hassette_with_app_handler, monkeypatch, inst)

        async def raise_on_shutdown() -> None:
            raise RuntimeError("app shutdown boom")

        monkeypatch.setattr(inst, "on_shutdown", raise_on_shutdown)

        with caplog.at_level(logging.DEBUG, logger="hassette"):
            await app_lifecycle.shutdown_instance(inst, outcomes=AnyNameOutcomes())

        errors = reported_errors(caplog, app_lifecycle, inst)
        assert len(errors) == 1, [r.getMessage() for r in errors]
        assert "app shutdown boom" in errors[0].getMessage()
        assert errors[0].exc_info is not None
        # The stop's outcome summary repeats an already-reported failure, so it is a WARNING, not a second ERROR.
        summaries = [
            r for r in caplog.records if r.name == app_lifecycle.logger.name and "Stop of app" in r.getMessage()
        ]
        assert [r.levelno for r in summaries] == [logging.WARNING]
        assert [str(exc) for exc in reports] == ["app shutdown boom"]

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_a_raising_shutdown_coordinator_is_reported_once_and_the_app_layer_adds_a_warning(
        self,
        hassette_with_app_handler: "HassetteHarness",
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ):
        """The coordinator reports its own failure and ``shutdown()`` raises ``ResourceFailedError``;
        ``shutdown_instance()`` hands that to the channel, which logs one WARNING.
        """
        inst = get_app(app_registry, "multi_instance")
        reports = collect_reports(hassette_with_app_handler, monkeypatch, inst)
        error = RuntimeError("coordinator boom")
        real_request_shutdown = lifecycle_module.request_shutdown

        def request_shutdown(resource: object, reason: str) -> None:
            if resource is inst:
                raise error
            real_request_shutdown(resource, reason)  # pyright: ignore[reportArgumentType]

        monkeypatch.setattr(lifecycle_module, "request_shutdown", request_shutdown)

        try:
            with caplog.at_level(logging.DEBUG, logger="hassette"):
                await app_lifecycle.shutdown_instance(inst, outcomes=AnyNameOutcomes())
        finally:
            # The coordinator failed before the shutdown body ran, so nothing closed the app's store.
            await inst.store.close()

        errors = [r for r in reported_errors(caplog, app_lifecycle, inst) if "coordinator boom" in r.getMessage()]
        assert len(errors) == 1, [r.getMessage() for r in errors]
        assert reports == [error]
        warnings = [
            r
            for r in caplog.records
            if r.name == inst.lifecycle_logger.name
            and r.levelno == logging.WARNING
            and "failed to shutdown" in r.getMessage()
        ]
        assert [r.getMessage() for r in warnings] == [
            f"{inst.unique_name} failed: {inst.unique_name} failed to shutdown (RuntimeError)"
        ]


class TestFailedInitShutdown:
    """A failed init goes through shutdown: framework cleanup runs, the app's own shutdown hooks don't."""

    async def test_failed_init_leaves_no_listeners_or_jobs_and_skips_on_shutdown(
        self,
        hassette_with_app_handler: "HassetteHarness",
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
    ):
        manifest = make_test_app_manifest(
            "registers_then_fails", "registers_then_fails_app.py", "RegistersThenFailsApp"
        )
        instances = await bring_up_app(app_factory, app_lifecycle, app_registry, manifest)
        inst = instances["registers_then_fails"]
        hassette = hassette_with_app_handler.hassette

        assert hassette.bus_service.get_listeners_by_owner(inst.bus.owner_id) == []
        jobs = await hassette.scheduler_service.get_all_jobs()
        assert [job for job in jobs if job.owner_id == inst.scheduler.owner_id] == []
        assert getattr(inst, "shutdown_called", None) is False, "an app whose init failed must not run on_shutdown"

        info = app_registry.resolve_instance_info("registers_then_fails", "registers_then_fails")
        assert info is not None
        assert info.status == ResourceStatus.FAILED
        assert info.needs_restart is None, "a failed init whose work ended stays reloadable"


class TestFullIntegrationFlow:
    """Full integration flow tests for Factory → Lifecycle pipeline."""

    async def test_full_flow_create_and_initialize(
        self,
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        multi_instance_manifest: AppManifest,
    ):
        """Factory creates, lifecycle initializes, app runs."""
        # Create
        instances = create_app(app_factory, app_registry, multi_instance_manifest)
        assert "multi_instance" in app_registry

        # Initialize
        await app_lifecycle.initialize_instances(
            "multi_instance", instances, multi_instance_manifest, outcomes=AnyNameOutcomes()
        )

        # Verify running
        app = get_app(app_registry, "multi_instance")
        assert app.status == ResourceStatus.RUNNING

    async def test_full_flow_with_registry_state(
        self,
        app_factory: AppFactory,
        app_lifecycle: AppLifecycleService,
        app_registry: AppRegistry,
        multi_instance_manifest: AppManifest,
    ):
        """Verify registry state at each step."""
        # Before creation
        assert app_registry.get("multi_instance", "multi_instance") is None

        # After creation
        instances = create_app(app_factory, app_registry, multi_instance_manifest)
        app = get_app(app_registry, "multi_instance")
        assert app.status == ResourceStatus.NOT_STARTED

        # After initialization
        await app_lifecycle.initialize_instances(
            "multi_instance", instances, multi_instance_manifest, outcomes=AnyNameOutcomes()
        )
        assert app.status == ResourceStatus.RUNNING

        # After shutdown — asserted here (not deferred to fixture teardown), so the
        # explicit call stays; the fixture's own shutdown_all() afterward is a harmless no-op.
        await app_lifecycle.shutdown_all()
        assert app_registry.get("multi_instance", "multi_instance") is None

    async def test_full_flow_multiple_apps(
        self, app_factory: AppFactory, app_lifecycle: AppLifecycleService, app_registry: AppRegistry
    ):
        """Multiple app types created and initialized together."""
        manifest1 = make_test_app_manifest(
            "multi1",
            "multi_instance_app.py",
            "MultiInstanceApp",
            app_config={"instance_name": "multi1_inst", "value": "v1"},
        )
        manifest2 = make_test_app_manifest("my_app", "my_app.py", "MyApp")

        app_registry.set_manifests({"multi1": manifest1, "my_app": manifest2})

        # Create both
        create_instances(app_factory, app_registry, manifest1)
        create_instances(app_factory, app_registry, manifest2)

        assert "multi1" in app_registry
        assert "my_app" in app_registry

        # Initialize both
        instances1 = app_registry.get_live_apps("multi1")
        instances2 = app_registry.get_live_apps("my_app")
        await app_lifecycle.initialize_instances("multi1", instances1, manifest1, outcomes=AnyNameOutcomes())
        await app_lifecycle.initialize_instances("my_app", instances2, manifest2, outcomes=AnyNameOutcomes())

        # Both should be running
        multi1_instance = app_registry.get("multi1", "multi1_inst")
        my_app_instance = app_registry.get("my_app", "my_app")
        assert multi1_instance is not None
        assert my_app_instance is not None
        assert multi1_instance.status == ResourceStatus.RUNNING
        assert my_app_instance.status == ResourceStatus.RUNNING

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_snapshot_shows_running_apps(self, app_registry: AppRegistry):
        """Running apps appear in snapshot.instances (running_count)."""
        snapshot = app_registry.get_snapshot()
        assert snapshot.running_count == 1
        assert any(i.app_key == "multi_instance" and i.error is None for i in snapshot.instances)

    @pytest.mark.usefixtures("initialized_failing")
    async def test_snapshot_shows_failed_apps(self, app_registry: AppRegistry):
        """Failed apps appear in snapshot.instances (failed_count)."""
        snapshot = app_registry.get_snapshot()
        assert snapshot.failed_count == 1
        assert any(i.app_key == "failing" and i.error is not None for i in snapshot.instances)


class TestAppRestartPreservesChildren:
    """Verify that an App's children survive a shutdown + re-initialize cycle."""

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_restart_round_trip(self, app_lifecycle: AppLifecycleService, app_registry: AppRegistry):
        """Shutdown propagates to children, re-initialize restores them all to ready."""
        app_instance = get_app(app_registry, "multi_instance")
        assert app_instance.status == ResourceStatus.RUNNING

        # All four children should be ready after init
        assert app_instance.bus.is_ready(), "Bus should be ready after initialize"
        assert app_instance.scheduler.is_ready(), "Scheduler should be ready after initialize"
        assert app_instance.api.is_ready(), "Api should be ready after initialize"
        assert app_instance.states.is_ready(), "StateManager should be ready after initialize"

        # Shutdown
        await app_lifecycle.shutdown_instance(app_instance, outcomes=AnyNameOutcomes())

        assert app_instance.status == ResourceStatus.STOPPED
        assert not app_instance.bus.is_ready(), "Bus should not be ready after shutdown"
        assert not app_instance.scheduler.is_ready(), "Scheduler should not be ready after shutdown"
        assert not app_instance.api.is_ready(), "Api should not be ready after shutdown"
        assert not app_instance.states.is_ready(), "StateManager should not be ready after shutdown"

        # Re-initialize
        await app_instance.initialize()

        assert app_instance.status == ResourceStatus.RUNNING, "App should be RUNNING after re-initialize"
        assert app_instance.bus.is_ready(), "Bus should be ready after re-initialize"
        assert app_instance.scheduler.is_ready(), "Scheduler should be ready after re-initialize"
        assert app_instance.api.is_ready(), "Api should be ready after re-initialize"
        assert app_instance.states.is_ready(), "StateManager should be ready after re-initialize"

        # Clean up
        await app_instance.shutdown()


class TestInvalidInheritanceBlocksLoad:
    """An InvalidInheritanceError from validate_init_method fails the class load instead of being swallowed."""

    def test_precheck_fails_for_invalid_inheritance(self, test_config: "HassetteConfig"):
        """run_apps_pre_check reports the app as failed and blocks startup."""
        manifest = make_test_app_manifest("invalid_inheritance", "invalid_inheritance_app.py", "InvalidInheritanceApp")
        apps = test_config.apps.model_copy(update={"manifests": {"invalid_inheritance": manifest}})
        config = test_config.model_copy(update={"apps": apps})

        with pytest.raises(AppPrecheckFailedError):
            app_utils.run_apps_pre_check(config)

        assert isinstance(app_utils.cached_load_error(manifest.full_path, manifest.class_name), InvalidInheritanceError)

    async def test_start_app_records_failure_for_invalid_inheritance(
        self, app_lifecycle: AppLifecycleService, app_registry: AppRegistry
    ):
        """start_app creates no instance and records the inheritance error as the app's failure."""
        manifest = make_test_app_manifest("invalid_inheritance", "invalid_inheritance_app.py", "InvalidInheritanceApp")
        app_registry.set_manifests({"invalid_inheritance": manifest})

        await app_lifecycle.start_app("invalid_inheritance", admission_mode=AppAdmissionMode.WAIT_FOR_RELEASE)

        assert "invalid_inheritance" not in app_registry
        failed = get_failed_by_key(app_registry, "invalid_inheritance")
        assert len(failed) == 1
        assert isinstance(failed[0].error, InvalidInheritanceError)
