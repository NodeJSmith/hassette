"""Unit tests for AppLifecycleService — the per-instance create path (``_create_instance_unlocked``).

Part of the AppLifecycleService unit-test family (``test_app_lifecycle_service*.py``);
shared fixtures live in ``_fixtures_app_lifecycle.py`` via ``conftest.py``.
"""

from unittest.mock import ANY, AsyncMock, MagicMock, Mock

import pytest
from hassette_wire import ResourceStatus

from hassette.core.app_lifecycle_service import AppLifecycleService
from hassette.exceptions import AppBlockedError
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.testing import EventCapture
from hassette.types.enums import BlockReason
from tests.support.app_registry_helpers import seed_failed
from tests.support.outcomes import AnyNameOutcomes

from .conftest import app_state_payloads, failure_writes, make_mock_app_instance


class TestCreateInstanceUnlockedSynchronousFailure:
    # dup-ignore-start: pytest test function signature
    async def test_returns_early_without_initializing_when_create_single_instance_fails_synchronously(
        self,
        real_registry_service: AppLifecycleService,
        mock_factory: MagicMock,
        mock_manifest: MagicMock,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        # dup-ignore-end
        """create_single_instance() can return a failure (e.g. a config validation error at
        instance-creation time, not a class-load error) without raising. _create_instance_unlocked
        must write it as FAILED, which sends its event, and return early rather than proceeding to
        initialize_instances().
        """
        event_capture.install(mock_hassette)
        mock_manifest.app_config = [{"instance_name": "a"}]
        mock_factory.load_class = Mock(return_value=MagicMock())
        mock_factory.create_single_instance = Mock(return_value=ValueError("bad config"))

        real_registry_service.initialize_instances = AsyncMock()

        await real_registry_service._create_instance_unlocked(
            "test_app", "a", mock_manifest, outcomes=AnyNameOutcomes()
        )

        mock_factory.create_single_instance.assert_called_once()
        real_registry_service.initialize_instances.assert_not_called()

        failed_payloads = app_state_payloads(event_capture, ResourceStatus.FAILED)
        assert [p.exception for p in failed_payloads] == ["bad config"]
        assert [p.previous_status for p in failed_payloads] == [ResourceStatus.NOT_STARTED]


class TestCreateInstanceUnlockedPostRegistrationFailure:
    # dup-ignore-start: pytest test function signature
    async def test_initialized_phantom_is_shut_down_with_its_own_hooks(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
        mock_factory: MagicMock,
        mock_manifest: MagicMock,
    ) -> None:
        # dup-ignore-end
        """An app that initialized before something after it raised (reconciliation) gets its
        ``on_shutdown``: the phantom is shut down with the cause, without the hook skip.
        """
        mock_manifest.app_config = [{"instance_name": "a"}]
        mock_factory.load_class = Mock(return_value=MagicMock())

        mock_inst = make_mock_app_instance()
        mock_registry.get = Mock(return_value=mock_inst)

        failure = RuntimeError("reconcile failed")
        lifecycle_service.initialize_instances = AsyncMock(side_effect=failure)
        lifecycle_service.shutdown_instance = AsyncMock()

        with pytest.raises(RuntimeError, match="reconcile failed"):
            await lifecycle_service._create_instance_unlocked(
                "test_app", "a", mock_manifest, outcomes=AnyNameOutcomes()
            )

        lifecycle_service.shutdown_instance.assert_awaited_once_with(mock_inst, cause=failure, outcomes=ANY)
        assert mock_inst._skip_own_shutdown_hooks is False

    # dup-ignore-start: pytest test function signature (see .claude/rules/tests-unit-core.md)
    async def test_phantom_already_gone_records_the_real_failure(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
        mock_factory: MagicMock,
        mock_manifest: MagicMock,
    ) -> None:
        # dup-ignore-end
        """When nothing is registered under the name any more, there is nothing to shut down; the
        caught exception is recorded as the failure, in the FAILED entry and the request outcome,
        so the instance doesn't silently look stopped and the real reason reaches the UI and CLI.
        """
        mock_manifest.app_config = [{"instance_name": "a"}]
        mock_factory.load_class = Mock(return_value=MagicMock())

        mock_registry.get = Mock(return_value=None)
        failure = RuntimeError("reconcile failed")
        lifecycle_service.initialize_instances = AsyncMock(side_effect=failure)
        lifecycle_service.shutdown_instance = AsyncMock()
        outcomes = AnyNameOutcomes()

        with pytest.raises(RuntimeError, match="reconcile failed"):
            await lifecycle_service._create_instance_unlocked("test_app", "a", mock_manifest, outcomes=outcomes)

        lifecycle_service.shutdown_instance.assert_not_called()
        writes = failure_writes(mock_registry)
        assert [w.args[:2] for w in writes] == [("test_app", "a")]
        assert writes[0].kwargs["error"] is failure
        assert [(o.result, o.reason) for o in outcomes.snapshot()] == [(OutcomeResult.FAILED, "reconcile failed")]


class TestCreateInstanceUnlockedNeedsRestartGate:
    async def test_flagged_instance_is_refused_before_the_class_is_loaded(
        self,
        real_registry_service: AppLifecycleService,
        mock_factory: MagicMock,
        mock_manifest: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A start or reload over a flagged instance records a refusal and returns without raising or logging. The
        module isn't re-imported, and no class-load failure is recorded over the flag.
        """
        registry = real_registry_service.registry
        seed_failed(registry, "test_app", "zombie", RuntimeError("zombie failed"), needs_restart="work still running")
        outcomes = AnyNameOutcomes()

        await real_registry_service._create_instance_unlocked(
            "test_app", "zombie", mock_manifest, force_reload=True, outcomes=outcomes
        )

        mock_factory.load_class.assert_not_called()
        mock_factory.create_single_instance.assert_not_called()
        assert registry.get_needs_restart("test_app", "zombie") is not None
        assert registry.get_instances("test_app")["zombie"].error_message == "zombie failed"
        assert [(o.result, o.reason) for o in outcomes.snapshot()] == [
            (OutcomeResult.REFUSED, registry.refusal_reason("test_app", "zombie"))
        ]
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    async def test_blocked_check_still_runs_before_the_flag_check(
        self,
        real_registry_service: AppLifecycleService,
        mock_manifest: MagicMock,
    ) -> None:
        """A blocked app still raises AppBlockedError even when the instance is also flagged."""
        registry = real_registry_service.registry
        seed_failed(registry, "test_app", "zombie", needs_restart="work still running")
        registry.block_app("test_app", BlockReason.ONLY_APP)

        with pytest.raises(AppBlockedError):
            await real_registry_service._create_instance_unlocked(
                "test_app", "zombie", mock_manifest, outcomes=AnyNameOutcomes()
            )

    async def test_start_instance_over_a_flagged_instance_does_not_raise_or_log_twice(
        self,
        real_registry_service: AppLifecycleService,
        mock_manifest: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The public path returns the refusal without raising or logging: the HTTP response carries it."""
        registry = real_registry_service.registry
        registry.set_manifests({"test_app": mock_manifest})
        real_registry_service._instance_in_config = Mock(return_value=True)  # pyright: ignore[reportAttributeAccessIssue]
        seed_failed(registry, "test_app", "zombie", needs_restart="work still running")

        outcomes = await real_registry_service.start_instance("test_app", "zombie")

        assert [(o.result, o.needs_restart, o.reason) for o in outcomes] == [
            (OutcomeResult.REFUSED, True, registry.refusal_reason("test_app", "zombie"))
        ]
        assert not [r for r in caplog.records if r.levelname == "ERROR"]


class TestCreateInstanceUnlockedRefusedRegistration:
    async def test_name_flagged_after_the_refusal_check_is_not_initialized(
        self,
        real_registry_service: AppLifecycleService,
        mock_factory: MagicMock,
        mock_manifest: MagicMock,
    ) -> None:
        """Process exit can flag a name without the app-key lock after the first refusal check. The registry
        would refuse the registration write, so the new App must be neither registered nor initialized: it would
        run unregistered, with nothing able to stop it. The name is recorded as refused.
        """
        registry = real_registry_service.registry
        new_app = make_mock_app_instance(instance_name="zombie")

        def flag_then_create(*_args: object, **_kwargs: object) -> MagicMock:
            seed_failed(registry, "test_app", "zombie", RuntimeError("hung"), needs_restart="work still running")
            return new_app

        mock_factory.load_class = Mock(return_value=MagicMock())
        mock_factory.create_single_instance = Mock(side_effect=flag_then_create)
        real_registry_service.initialize_instances = AsyncMock()  # pyright: ignore[reportAttributeAccessIssue]
        outcomes = AnyNameOutcomes()

        await real_registry_service._create_instance_unlocked("test_app", "zombie", mock_manifest, outcomes=outcomes)

        real_registry_service.initialize_instances.assert_not_called()
        assert registry.get("test_app", "zombie") is None
        assert registry.get_needs_restart("test_app", "zombie") is not None
        assert [(o.result, o.reason) for o in outcomes.snapshot()] == [
            (OutcomeResult.REFUSED, registry.refusal_reason("test_app", "zombie"))
        ]
