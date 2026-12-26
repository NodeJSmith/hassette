"""App-layer lifecycle failures reach the real failure channel exactly once (specs 171, 172)."""

import logging
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from hassette_wire import ResourceStatus

from hassette.config.classes import AppManifest
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.resources import lifecycle as lifecycle_module
from tests.integration.app_factory_lifecycle_helpers import (
    clear_cache,  # noqa: F401  # pyright: ignore[reportUnusedImport] -- autouse fixture, applied by importing it
    create_app,
    get_app,
)
from tests.support.app_manifests import make_test_app_manifest
from tests.support.outcomes import AnyNameOutcomes

if TYPE_CHECKING:
    from hassette.app.app import App
    from hassette.app.app_config import AppConfig
    from hassette.core.core import Hassette
    from hassette.testing import HassetteHarness


@dataclass(frozen=True)
class ReportChannel:
    """The real failure channel as one test sees it: sink entries per instance, and the captured log records."""

    hassette: "Hassette"
    lifecycle: AppLifecycleService
    caplog: pytest.LogCaptureFixture
    monkeypatch: pytest.MonkeyPatch

    def collect(self, inst: "App[AppConfig]") -> list[BaseException]:
        """Route ``inst``'s failure-sink entries into the returned list; the shared harness's other apps are
        ignored.
        """
        reports: list[BaseException] = []

        def sink(owner: object, exc: BaseException) -> None:
            if owner is inst:
                reports.append(exc)

        self.monkeypatch.setattr(self.hassette, "failure_sink", sink)
        return reports

    def the_one_error(self, inst: "App[AppConfig]", text: str = "") -> logging.LogRecord:
        """The single ERROR record containing ``text`` from ``inst``'s or the lifecycle service's loggers."""
        loggers = {self.lifecycle.logger.name, inst.logger.name, inst.lifecycle_logger.name}
        errors = [
            r
            for r in self.caplog.records
            if r.name in loggers and r.levelno >= logging.ERROR and text in r.getMessage()
        ]
        assert len(errors) == 1, [r.getMessage() for r in errors]
        return errors[0]

    def assert_one_warning(self, inst: "App[AppConfig]", operation: str, original: type[BaseException]) -> None:
        """The channel logged exactly one WARNING for ``inst``'s already-reported ``ResourceFailedError``."""
        warnings = [
            r.getMessage()
            for r in self.caplog.records
            if r.name == inst.lifecycle_logger.name
            and r.levelno == logging.WARNING
            and f"failed to {operation}" in r.getMessage()
        ]
        name = inst.unique_name
        assert warnings == [f"{name} failed: {name} failed to {operation} ({original.__name__})"]


@pytest.fixture
def channel(
    hassette_with_app_handler: "HassetteHarness",
    app_lifecycle: AppLifecycleService,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> ReportChannel:
    """The failure channel, with ``caplog`` capturing every ``hassette`` record from DEBUG up."""
    caplog.set_level(logging.DEBUG, logger="hassette")
    return ReportChannel(hassette_with_app_handler.hassette, app_lifecycle, caplog, monkeypatch)


class TestAppLayerReportsOnceThroughTheRealChannel:
    """The app-layer failure paths each report exactly once through the real failure channel."""

    async def test_the_startup_timeout_is_reported_once_with_its_note(
        self,
        app_factory: AppFactory,
        app_registry: AppRegistry,
        channel: ReportChannel,
        monkeypatch: pytest.MonkeyPatch,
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
        reports = channel.collect(inst)

        await channel.lifecycle.initialize_instances(manifest.app_key, instances, manifest, outcomes=AnyNameOutcomes())

        channel.the_one_error(inst)
        [report] = reports
        assert isinstance(report, TimeoutError)
        assert "app 'gated_timeout' (GatedInitApp) timed out while starting" in getattr(report, "__notes__", [])
        assert inst.status == ResourceStatus.STOPPED

    @pytest.mark.parametrize(
        "error", [RuntimeError("init boom"), TimeoutError("hook timed out")], ids=["raise", "own-timeout"]
    )
    async def test_an_init_hook_failure_is_reported_once_and_the_app_layer_adds_a_warning(
        self,
        app_factory: AppFactory,
        app_registry: AppRegistry,
        failing_manifest: AppManifest,
        channel: ReportChannel,
        monkeypatch: pytest.MonkeyPatch,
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
        reports = channel.collect(inst)

        await channel.lifecycle.initialize_instances(
            failing_manifest.app_key, instances, failing_manifest, outcomes=AnyNameOutcomes()
        )

        channel.the_one_error(inst)
        assert reports == [error]
        channel.assert_one_warning(inst, "initialize", type(error))

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_a_shutdown_hook_failure_through_shutdown_instance_is_reported_once(
        self,
        app_registry: AppRegistry,
        channel: ReportChannel,
        monkeypatch: pytest.MonkeyPatch,
    ):
        inst = get_app(app_registry, "multi_instance")
        reports = channel.collect(inst)

        async def raise_on_shutdown() -> None:
            raise RuntimeError("app shutdown boom")

        monkeypatch.setattr(inst, "on_shutdown", raise_on_shutdown)

        await channel.lifecycle.shutdown_instance(inst, outcomes=AnyNameOutcomes())

        error = channel.the_one_error(inst)
        assert "app shutdown boom" in error.getMessage()
        assert error.exc_info is not None
        # The stop's outcome summary repeats an already-reported failure, so it is a WARNING, not a second ERROR.
        summaries = [
            r
            for r in channel.caplog.records
            if r.name == channel.lifecycle.logger.name and "Stop of app" in r.getMessage()
        ]
        assert [r.levelno for r in summaries] == [logging.WARNING]
        assert [str(exc) for exc in reports] == ["app shutdown boom"]

    @pytest.mark.usefixtures("running_multi_instance")
    async def test_a_raising_shutdown_coordinator_is_reported_once_and_the_app_layer_adds_a_warning(
        self,
        app_registry: AppRegistry,
        channel: ReportChannel,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """The coordinator reports its own failure and ``shutdown()`` raises ``ResourceFailedError``;
        ``shutdown_instance()`` hands that to the channel, which logs one WARNING.
        """
        inst = get_app(app_registry, "multi_instance")
        reports = channel.collect(inst)
        error = RuntimeError("coordinator boom")
        real_request_shutdown = lifecycle_module.request_shutdown

        def request_shutdown(resource: object, reason: str) -> None:
            if resource is inst:
                raise error
            real_request_shutdown(resource, reason)  # pyright: ignore[reportArgumentType]

        monkeypatch.setattr(lifecycle_module, "request_shutdown", request_shutdown)

        try:
            await channel.lifecycle.shutdown_instance(inst, outcomes=AnyNameOutcomes())
        finally:
            # The coordinator failed before the shutdown body ran, so nothing closed the app's store.
            await inst.store.close()

        channel.the_one_error(inst, "coordinator boom")
        assert reports == [error]
        channel.assert_one_warning(inst, "shutdown", RuntimeError)
