"""AppLifecycleService construction, properties, the bootstrap pass, and what decides whether an instance runs.

What passes do to real app files is in ``tests/integration/test_app_pass.py``. Here: single instance
initialize/cleanup/shutdown steps are in ``test_app_lifecycle_service_{initialize,instances}.py``, start, stop and
reload requests in ``..._start_stop.py``, and config and registration reconciling in ``..._reconcile.py``.
"""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from hassette.bus import Bus
from hassette.config.models import FOUNDATION_SHUTDOWN_BUDGET_SECONDS
from hassette.core.app_lifecycle.change_reconciler import PassWork
from hassette.core.app_lifecycle.desired_state import Intent, IntentRecord
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.testing import EventCapture
from hassette.types.enums import BlockReason
from tests.support.app_registry_helpers import seed_running
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

from .conftest import assert_load_completed_count, make_mock_app_instance


class TestAppLifecycleServiceInit:
    def test_does_not_create_bus_child(self, lifecycle_service: AppLifecycleService) -> None:
        """The file-watcher subscription belongs to AppHandler.bus."""
        assert not any(isinstance(child, Bus) for child in lifecycle_service.children)


class TestAppLifecycleServiceProperties:
    def test_startup_timeout_from_config(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """Returns hassette.config.lifecycle.app_startup_timeout_seconds."""
        assert lifecycle_service.startup_timeout == mock_hassette.config.lifecycle.app_startup_timeout_seconds

    def test_entry_deadline_is_the_stop_stage_length(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """An instance stop's entry deadline is as long as process exit's stop stage."""
        lifecycle = mock_hassette.config.lifecycle
        expected = lifecycle.total_shutdown_timeout_seconds - FOUNDATION_SHUTDOWN_BUDGET_SECONDS
        assert lifecycle_service.entry_deadline_seconds == expected


class TestBootstrapPass:
    async def test_it_tells_the_dashboard_to_refetch_even_with_no_apps(
        self, real_registry_service: AppLifecycleService, mock_hassette: MagicMock, event_capture: EventCapture
    ) -> None:
        """A dashboard open before the first app is configured needs the same cue as one with apps."""
        event_capture.install(mock_hassette)

        await real_registry_service.run_pass(PassWork(), bootstrap=True)

        assert real_registry_service.has_bootstrapped()
        assert_load_completed_count(event_capture, 1)

    async def test_a_failure_ends_the_task_that_runs_passes(
        self, real_registry_service: AppLifecycleService, caplog: pytest.LogCaptureFixture
    ) -> None:
        """It propagates out of AppHandler.serve(), whose wrapper reports it, so an ERROR here would repeat that."""
        real_registry_service.run_pass = AsyncMock(side_effect=RuntimeError("crash"))

        with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="crash"):
            await asyncio.wait_for(real_registry_service.run_passes(), HANG_GUARD_TIMEOUT_SECONDS)

        assert caplog.records == []
        assert not real_registry_service.has_bootstrapped()


class TestShouldRun:
    @pytest.mark.parametrize(
        ("enabled", "autostart", "tracked", "intent", "blocked", "expected"),
        [
            (True, True, False, None, False, True),
            (True, False, False, None, False, False),
            (True, False, True, None, False, True),
            (False, True, True, None, False, False),
            (False, True, False, Intent.RUN, False, True),
            (True, True, True, Intent.STOPPED, False, False),
            (True, True, True, Intent.RUN, True, False),
        ],
        ids=[
            "autostart",
            "autostart_off",
            "autostart_off_but_already_running",
            "disabled",
            "disabled_but_started_by_hand",
            "stopped_by_hand",
            "outside_the_app_filter",
        ],
    )
    def test_config_then_hand_actions_then_the_app_filter(
        self,
        real_registry_service: AppLifecycleService,
        mock_manifest: MagicMock,
        enabled: bool,
        autostart: bool,
        tracked: bool,
        intent: Intent | None,
        blocked: bool,
        expected: bool,
    ) -> None:
        """Config decides, a start or stop made by hand beats config, and the ``--app`` filter beats both."""
        registry = real_registry_service.registry
        mock_manifest.enabled = enabled
        mock_manifest.autostart = autostart
        registry.set_manifests({"test_app": mock_manifest})
        if tracked:
            seed_running(registry, "test_app", make_mock_app_instance())
        if intent is not None:
            registry.intents.record("test_app", None, IntentRecord(intent, enabled, {}))
        if blocked:
            registry.block_app("test_app", BlockReason.ONLY_APP)

        assert real_registry_service.should_run("test_app", "test_instance") is expected

    def test_an_instance_outside_the_config_never_runs(
        self, real_registry_service: AppLifecycleService, mock_manifest: MagicMock
    ) -> None:
        real_registry_service.registry.set_manifests({"test_app": mock_manifest})

        assert real_registry_service.should_run("test_app", "gone") is False
        assert real_registry_service.should_run("no_such_app", "test_instance") is False
