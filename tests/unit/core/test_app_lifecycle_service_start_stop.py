"""Unit tests for AppLifecycleService — start, stop and reload requests, and the stop and create steps.

Part of the AppLifecycleService unit-test family (``test_app_lifecycle_service*.py``);
shared fixtures live in ``_fixtures_app_lifecycle.py`` via ``conftest.py``.
"""

import asyncio
import typing
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import structlog
from hassette_wire import ResourceStatus

from hassette.clock import Clock
from hassette.core.app_lifecycle.change_reconciler import PassWork
from hassette.core.app_lifecycle.common import (
    ALREADY_RUNNING_REASON,
    CLEARED_FAILURE_REASON,
    NOT_IN_CONFIG_REASON,
    STOP_FAILED_PREFIX,
)
from hassette.core.app_lifecycle.registry import AppRegistry
from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.exceptions import AppActionsClosedError, AppBlockedError, AppBootstrapNotReleasedError, AppRemovedError
from hassette.resources.shutdown_outcome import ShutdownOutcome
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.schemas.app_snapshots import NeedsRestartInfo
from hassette.testing import EventCapture, wait_for
from hassette.types import Topic
from hassette.types.enums import BlockReason
from tests.support.app_registry_helpers import seed_failed, seed_running
from tests.support.outcomes import AnyNameOutcomes
from tests.unit.core._fixtures_app_lifecycle import make_mock_app_instance

from .conftest import app_state_payloads

ANY_INPUTS: typing.Any = defaultdict(Mock)
"""For steps that store each instance's inputs without reading them."""


@pytest.fixture
def configured_service(serving_service: AppLifecycleService, mock_manifest: MagicMock) -> AppLifecycleService:
    """``serving_service`` with ``test_app`` configured as instances ``a`` and ``b``, started only by hand."""
    mock_manifest.app_config = [{"instance_name": "a"}, {"instance_name": "b"}]
    mock_manifest.autostart = False
    serving_service.registry.set_manifests({"test_app": mock_manifest})
    return serving_service


class TestAdmission:
    @pytest.mark.parametrize("action", ["start_app", "reload_app"])
    async def test_an_unreleased_bootstrap_rejects_at_once(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock, mock_hassette: MagicMock, action: str
    ) -> None:
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False

        with pytest.raises(AppBootstrapNotReleasedError):
            await getattr(configured_service, action)("test_app")

        mock_factory.create_instances.assert_not_called()

    async def test_a_stop_before_the_release_is_accepted(
        self, configured_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False

        outcomes = await configured_service.stop_instance("test_app", "a")

        assert [(o.instance_name, o.result) for o in outcomes] == [("a", OutcomeResult.SUCCEEDED)]

    @pytest.mark.parametrize("action", ["start_app", "reload_app"])
    async def test_an_app_without_a_manifest_is_rejected(
        self, serving_service: AppLifecycleService, action: str
    ) -> None:
        with pytest.raises(AppRemovedError):
            await getattr(serving_service, action)("unknown_app")

    async def test_actions_after_shutdown_are_rejected(self, real_registry_service: AppLifecycleService) -> None:
        real_registry_service.queue.close()

        with pytest.raises(AppActionsClosedError):
            await real_registry_service.stop_app("test_app")


class TestStart:
    async def test_a_first_start_registers_without_a_not_started_event(
        self, real_registry_service: AppLifecycleService, mock_hassette: MagicMock, event_capture: EventCapture
    ) -> None:
        """A first registration is not a status change, so no NOT_STARTED event goes out."""
        event_capture.install(mock_hassette)
        app = make_mock_app_instance(instance_name="a")

        registered = await real_registry_service._record_created(
            "test_app", {"a": app}, inputs=ANY_INPUTS, outcomes=AnyNameOutcomes()
        )

        assert registered == {"a"}
        assert real_registry_service.registry.get("test_app", "a") is app
        assert app_state_payloads(event_capture, ResourceStatus.NOT_STARTED) == []

    async def test_a_retry_over_a_failed_instance_emits_not_started(
        self, real_registry_service: AppLifecycleService, mock_hassette: MagicMock, event_capture: EventCapture
    ) -> None:
        """Registering over a FAILED entry changes its status, so NOT_STARTED is sent."""
        event_capture.install(mock_hassette)
        seed_failed(real_registry_service.registry, "test_app", "a")

        await real_registry_service._record_created(
            "test_app", {"a": make_mock_app_instance(instance_name="a")}, inputs=ANY_INPUTS, outcomes=AnyNameOutcomes()
        )

        assert [p.instance_name for p in app_state_payloads(event_capture, ResourceStatus.NOT_STARTED)] == ["a"]

    async def test_debug_capture_changed_during_an_earlier_send_reaches_a_later_instance(
        self, real_registry_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """Capture turned on for ``b`` while ``a``'s NOT_STARTED is sent is applied to ``b`` before it registers."""
        registry = real_registry_service.registry
        seed_failed(registry, "test_app", "a")
        seed_failed(registry, "test_app", "b")
        a = make_mock_app_instance(instance_name="a")
        b = make_mock_app_instance(instance_name="b")
        a.debug_capture = b.debug_capture = False

        async def send_while_capture_turns_on_for_b(event: typing.Any) -> None:
            if event.payload.data.instance_name == "a":
                registry.set_debug_capture("test_app", ["b"], True)

        mock_hassette.send_event = AsyncMock(side_effect=send_while_capture_turns_on_for_b)

        await real_registry_service._record_created(
            "test_app", {"a": a, "b": b}, inputs=ANY_INPUTS, outcomes=AnyNameOutcomes()
        )

        a.set_debug_capture.assert_not_called()
        b.set_debug_capture.assert_called_once_with(True)

    async def test_emits_state_event_for_pre_instantiation_failure(
        self,
        serving_service: AppLifecycleService,
        mock_manifest: MagicMock,
        mock_factory: MagicMock,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """create_instances() returns failures that occur before an App object exists (invalid
        instance_name, config validation, class load error), and the start writes each as FAILED
        through the one write path, so it reaches WS subscribers as an ordinary transition (spec 154 D1).
        """
        event_capture.install(mock_hassette)
        serving_service.registry.set_manifests({"test_app": mock_manifest})
        mock_factory.create_instances = Mock(return_value={"test_instance": ValueError("bad config")})

        await serving_service.start_app("test_app")

        failed_payloads = app_state_payloads(event_capture, ResourceStatus.FAILED)
        assert len(failed_payloads) == 1
        payload = failed_payloads[0]
        assert payload.app_key == "test_app"
        assert payload.instance_name == "test_instance"
        assert payload.previous_status is ResourceStatus.NOT_STARTED
        assert payload.exception == "bad config"

    async def test_registrations_are_reconciled_after_initialize(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock, mock_hassette: MagicMock
    ) -> None:
        order: list[str] = []
        app = make_mock_app_instance(instance_name="a")
        app.initialize = AsyncMock(side_effect=lambda: order.append("initialize"))
        mock_factory.create_instances = Mock(return_value={"a": app})
        mock_hassette.command_executor.reconcile_registrations = AsyncMock(
            side_effect=lambda *_args, **_kwargs: order.append("reconcile")
        )

        await configured_service.start_instance("test_app", "a")

        assert order == ["initialize", "reconcile"]

    async def test_an_unexpected_factory_error_fails_every_target(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock
    ) -> None:
        mock_factory.create_instances = Mock(side_effect=RuntimeError("factory blew up"))

        outcomes = await configured_service.start_app("test_app")

        assert [(o.instance_name, o.result, o.reason) for o in outcomes] == [
            ("a", OutcomeResult.FAILED, "factory blew up"),
            ("b", OutcomeResult.FAILED, "factory blew up"),
        ]

    async def test_a_running_instance_is_not_initialized_again(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock
    ) -> None:
        """A second ``on_initialize`` would duplicate the instance's listeners, jobs and tasks (#1688)."""
        running = register_mock_instance(configured_service.registry, "test_app", "a")

        outcomes = await configured_service.start_app("test_app")

        assert mock_factory.create_instances.call_args.args[2] == ["b"]
        running.initialize.assert_not_awaited()
        assert [(o.instance_name, o.reason) for o in outcomes] == [("a", ALREADY_RUNNING_REASON), ("b", None)]

    async def test_a_name_outside_the_config_is_a_failed_outcome(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock
    ) -> None:
        outcomes = await configured_service.start_instance("test_app", "nonexistent")

        mock_factory.create_instances.assert_not_called()
        assert [(o.instance_name, o.reason) for o in outcomes] == [("nonexistent", NOT_IN_CONFIG_REASON)]

    async def test_starting_one_instance_leaves_its_sibling_alone(
        self, configured_service: AppLifecycleService
    ) -> None:
        await configured_service.start_instance("test_app", "b")

        assert configured_service.registry.tracked_names("test_app") == {"b"}


class TestReload:
    async def test_a_blocked_app_is_stopped_but_not_started_again(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock
    ) -> None:
        registry = configured_service.registry
        register_mock_instance(registry, "test_app", "a")
        registry.block_app("test_app", BlockReason.ONLY_APP)

        with pytest.raises(AppBlockedError) as excinfo:
            await configured_service.reload_app("test_app")

        mock_factory.create_instances.assert_not_called()
        assert registry.tracked_names("test_app") == set()
        assert [(o.instance_name, o.result) for o in excinfo.value.outcomes] == [("a", OutcomeResult.SUCCEEDED)]

    async def test_a_stop_error_stays_in_the_reason_of_the_instance_that_started(
        self, configured_service: AppLifecycleService
    ) -> None:
        register_mock_instance(configured_service.registry, "test_app", "a")
        configured_service.shutdown_instances = AsyncMock(side_effect=RuntimeError("stop blew up"))

        (outcome,) = await configured_service.reload_instance("test_app", "a")

        assert outcome.result is OutcomeResult.SUCCEEDED
        assert outcome.reason == f"{STOP_FAILED_PREFIX}stop blew up"


class TestNeedsRestart:
    @pytest.mark.parametrize("action", ["start_instance", "reload_instance", "stop_instance"])
    async def test_an_action_on_a_flagged_instance_is_refused_in_its_outcome_only(
        self,
        configured_service: AppLifecycleService,
        mock_factory: MagicMock,
        action: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The response carries the refusal, so it isn't logged too, and the instance keeps its original error."""
        registry = configured_service.registry
        seed_failed(registry, "test_app", "a", RuntimeError("zombie failed"), needs_restart="work still running")

        outcomes = await getattr(configured_service, action)("test_app", "a")

        mock_factory.create_instances.assert_not_called()
        assert [(o.result, o.needs_restart, o.reason) for o in outcomes] == [
            (OutcomeResult.REFUSED, True, registry.refusal_reason("test_app", "a"))
        ]
        assert registry.get_instances("test_app")["a"].error_message == "zombie failed"
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    async def test_a_name_flagged_while_it_was_created_is_not_initialized(
        self, configured_service: AppLifecycleService, mock_factory: MagicMock
    ) -> None:
        """Process exit flags names without waiting for the pass. The registry would refuse the new ``App``, which
        would then run with nothing able to stop it.
        """
        registry = configured_service.registry
        new_app = make_mock_app_instance(instance_name="a")

        def flag_then_create(*_args: object, **_kwargs: object) -> dict[str, AsyncMock]:
            seed_failed(registry, "test_app", "a", RuntimeError("hung"), needs_restart="work still running")
            return {"a": new_app}

        mock_factory.create_instances = Mock(side_effect=flag_then_create)

        (outcome,) = await configured_service.start_instance("test_app", "a")

        new_app.initialize.assert_not_awaited()
        assert registry.get("test_app", "a") is None
        assert (outcome.result, outcome.reason) == (
            OutcomeResult.REFUSED,
            registry.refusal_reason("test_app", "a"),
        )

    async def test_a_changed_config_logs_the_refusal_once(
        self, configured_service: AppLifecycleService, mock_manifest: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        """No response carries it, so it is logged: once per change, not on every pass after it."""
        registry = configured_service.registry
        await configured_service.start_instance("test_app", "a")
        registry.set_status(
            "test_app",
            "a",
            ResourceStatus.FAILED,
            error=RuntimeError("hung"),
            needs_restart=NeedsRestartInfo(reason="work still running", pending_tasks=(), flagged_at=Clock().now()),
        )

        def refusals() -> int:
            return len([r for r in caplog.records if r.levelname == "ERROR" and "Not starting a" in r.message])

        await configured_service.run_pass(PassWork())
        assert refusals() == 0, "nothing changed yet"

        mock_manifest.app_config = [{"instance_name": "a", "speed": 2}, {"instance_name": "b"}]
        await configured_service.run_pass(PassWork())
        await configured_service.run_pass(PassWork())

        assert refusals() == 1


def register_mock_instance(registry: AppRegistry, app_key: str, name: str) -> AsyncMock:
    """Register a mock app instance under ``(app_key, name)`` in a real registry and return it."""
    inst = make_mock_app_instance(instance_name=name)
    inst.app_key = app_key
    inst.status = ResourceStatus.RUNNING
    seed_running(registry, app_key, inst)
    return inst


class TestStopApp:
    async def test_shuts_down_and_unregisters(self, serving_service: AppLifecycleService) -> None:
        """Shuts down the app's instances and leaves nothing registered."""
        registry = serving_service.registry
        inst = register_mock_instance(registry, "test_app", "test_app.0")

        await serving_service.stop_app("test_app")

        inst.shutdown.assert_awaited_once()
        assert registry.tracked_names("test_app") == set()

    async def test_instance_stays_registered_until_its_teardown_finishes(
        self, serving_service: AppLifecycleService
    ) -> None:
        """While ``on_shutdown`` runs, readers see the instance itself, not a STOPPED placeholder."""
        registry = serving_service.registry
        inst = register_mock_instance(registry, "test_app", "test_app.0")
        seen_during_teardown: list[object] = []

        async def teardown() -> ShutdownOutcome:
            seen_during_teardown.append(registry.get("test_app", "test_app.0"))
            return ShutdownOutcome()

        inst.shutdown = AsyncMock(side_effect=teardown)

        await serving_service.stop_app("test_app")

        assert seen_during_teardown == [inst]
        assert registry.get("test_app", "test_app.0") is None

    async def test_warns_if_not_found(
        self, serving_service: AppLifecycleService, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An app key with nothing tracked is "not found" and has no outcomes."""
        assert await serving_service.stop_app("missing_app") == ()

        assert "Cannot stop app missing_app, not found" in caplog.text

    async def test_a_failure_with_nothing_running_is_cleared(self, serving_service: AppLifecycleService) -> None:
        registry = serving_service.registry
        seed_failed(registry, "failed_only_app", "failed_only_app.0", ValueError("bad config"))

        outcomes = await serving_service.stop_app("failed_only_app")

        assert [(o.result, o.reason) for o in outcomes] == [(OutcomeResult.SUCCEEDED, CLEARED_FAILURE_REASON)]
        assert registry.tracked_names("failed_only_app") == set()

    async def test_emits_stopped_event_for_discarded_failed_entries(
        self,
        serving_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """A discarded failed entry gets a STOPPED event, so the WS status cache doesn't stay on FAILED
        forever, even for a mixed-status app whose running instances emit their own events.
        """
        event_capture.install(mock_hassette)
        registry = serving_service.registry
        register_mock_instance(registry, "mixed_app", "mixed_app.0")
        seed_failed(registry, "mixed_app", "mixed_app.1", ValueError("bad config"))

        await serving_service.stop_app("mixed_app")

        stopped_payloads = [
            p for p in app_state_payloads(event_capture, ResourceStatus.STOPPED) if p.instance_name == "mixed_app.1"
        ]
        assert len(stopped_payloads) == 1
        assert stopped_payloads[0].app_key == "mixed_app"
        assert stopped_payloads[0].previous_status == ResourceStatus.FAILED

    async def test_flagged_instance_keeps_its_entry_and_sends_no_event(
        self,
        serving_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """A stop leaves a flagged instance's FAILED entry in place (only clear_all removes it) and refuses it."""
        event_capture.install(mock_hassette)
        registry = serving_service.registry
        seed_failed(registry, "test_app", "test_app.0", TimeoutError("stop timed out"), needs_restart="work running")

        outcomes = await serving_service.stop_app("test_app")

        assert event_capture.payloads(Topic.HASSETTE_EVENT_APP_STATE_CHANGED) == []
        assert [o.result for o in outcomes if o.instance_name == "test_app.0"] == [OutcomeResult.REFUSED]
        info = registry.resolve_instance_info("test_app", "test_app.0")
        assert info is not None
        assert info.status == ResourceStatus.FAILED
        assert info.needs_restart is not None


class TestExitReachesInFlightStops:
    async def test_shutdown_all_reaches_a_runtime_stop_still_in_flight(
        self, serving_service: AppLifecycleService
    ) -> None:
        """A runtime stop keeps its instance registered until the teardown ends, so process exit reaches it
        instead of leaving it unrecorded. Joining that attempt (one body run for both callers) is the
        coordinator's job and is pinned by the resource lifecycle tests; the mock here counts calls only.
        """
        registry = serving_service.registry
        inst = register_mock_instance(registry, "test_app", "test_app.0")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_teardown() -> ShutdownOutcome:
            entered.set()
            await release.wait()
            return ShutdownOutcome()

        inst.shutdown = AsyncMock(side_effect=slow_teardown)
        runtime_stop = asyncio.create_task(serving_service.stop_app("test_app"))
        await asyncio.wait_for(entered.wait(), timeout=5)

        exit_stop = asyncio.create_task(serving_service.shutdown_all())
        await wait_for(lambda: inst.shutdown.await_count == 2, desc="exit joined the in-flight stop")
        release.set()
        await asyncio.wait_for(asyncio.gather(runtime_stop, exit_stop), timeout=5)

        assert registry.tracked_names("test_app") == set()


class TestShutdownInstanceLogContext:
    async def test_binds_real_app_key_during_shutdown(self, lifecycle_service: AppLifecycleService) -> None:
        """Log records emitted while an instance shuts down carry its real app_key, not None."""
        inst = make_mock_app_instance(instance_name="inst_0")
        inst.app_key = "my_app"
        bound: dict[str, object] = {}

        async def capture_context() -> ShutdownOutcome:
            bound.update(structlog.contextvars.get_contextvars())
            return ShutdownOutcome()

        inst.shutdown = AsyncMock(side_effect=capture_context)

        await lifecycle_service.shutdown_instance(inst, outcomes=AnyNameOutcomes())

        assert bound["app_key"] == "my_app"
        assert bound["instance_name"] == "inst_0"
        assert "app_key" not in structlog.contextvars.get_contextvars()
