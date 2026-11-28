"""Unit tests filling coverage gaps in AppLifecycleService.

Complements test_app_lifecycle_service.py (init/properties/bootstrap-admission/apply-changes
gating), test_app_lifecycle_service_initialize.py and test_app_lifecycle_service_instances.py
(initialize/cleanup/shutdown instance operations), and the operation-family files:
test_app_lifecycle_service_start_stop.py
(whole-app start/stop), test_app_lifecycle_service_per_instance_ops.py (per-instance ops and
locking), test_app_lifecycle_service_reload.py (change application and reload), and
test_app_lifecycle_service_reconcile.py (resolve_only_apps/refresh_config/reconcile). This
file targets the remaining branches:
specific factory exceptions, stop/reload failure paths, start_apps error aggregation,
handle_change_event's unblock-and-no-op branches, resolve_only_apps's error/prod/multi-only
paths, and reconcile_app_registrations' degraded-mode fallbacks.
"""

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from hassette.core.app_change_detector import ChangeSet
from hassette.core.app_lifecycle_common import AppAdmissionMode, ManualReload, PendingReconciliation, ReloadAllPlan
from hassette.core.app_lifecycle_reconcile import restarts_in_reload_all
from hassette.core.app_lifecycle_service import AppLifecycleService
from hassette.exceptions import (
    ConfigError,
    InvalidInheritanceError,
    ReloadBusyError,
    ReloadConfigInvalidError,
    UndefinedUserConfigError,
)
from hassette.schemas.app_outcomes import ReconcileResult
from hassette.testing import EventCapture, wait_for
from hassette.types import Topic
from tests.support.factories import make_change_set

from .conftest import assert_load_completed_count, set_registry_apps, stub_detected_changes


class ChangeEventLockRace:
    """Deterministic scaffold for the "must serialize on ``_reconcile_lock``" tests.

    Each of those tests gates one collaborator while the lock is held, then proves a concurrent
    ``handle_change_event()`` queues on the lock instead of running alongside it. Only the gated
    collaborator and the lock-holding caller differ between them, so the events, the call counter,
    and the lock assertions live here.

    ``gate``, ``first_entered``, and ``call_count`` are this scaffold's own bookkeeping — drive the
    race through the methods below rather than touching them from a test body.
    """

    # Generous upper bound on a race that resolves in microseconds: every await below is already
    # gated on a deterministic signal, so this only bounds a hang, it never paces the test.
    WAIT_TIMEOUT_SECONDS = 1.0

    def __init__(self, lifecycle_service: AppLifecycleService) -> None:
        self.lifecycle_service = lifecycle_service
        self.gate = asyncio.Event()
        self.first_entered = asyncio.Event()
        self.call_count = 0

    async def gated_call(self) -> None:
        """Body for whichever collaborator the test gates — the first caller parks on the gate."""
        self.call_count += 1
        if self.call_count == 1:
            self.first_entered.set()
            await self.gate.wait()

    async def start_first(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Start the lock-holding caller and wait until it is parked inside the gated collaborator."""
        task = asyncio.create_task(coro)
        await asyncio.wait_for(self.first_entered.wait(), timeout=self.WAIT_TIMEOUT_SECONDS)
        return task

    async def run_concurrent_call_and_assert_serialized(self, first_task: asyncio.Task[Any]) -> None:
        """Run a second, concurrent handle_change_event() and prove the lock serialized it.

        Drives the rest of the race, not just its assertions: starts the second caller, checks it is
        parked on the lock, then opens the gate and waits for both callers to finish.
        """
        second_task = asyncio.create_task(self.lifecycle_service.handle_change_event(frozenset()))
        # Deterministically wait until the second call has actually queued on the lock
        # (asyncio.Lock.acquire() appends a waiter future synchronously, before its own await)
        # rather than assuming a single scheduler tick is enough — see regression-test-patterns.md's
        # "Startup races" pattern.
        await wait_for(
            lambda: bool(self.lifecycle_service._reconcile_lock._waiters),
            desc="second call queued on the lock",
        )

        # The second call must be blocked acquiring the lock, not yet inside the gated collaborator.
        assert self.lifecycle_service._reconcile_lock.locked()
        assert self.call_count == 1
        assert not second_task.done()

        self.gate.set()
        await asyncio.wait_for(first_task, timeout=self.WAIT_TIMEOUT_SECONDS)
        await asyncio.wait_for(second_task, timeout=self.WAIT_TIMEOUT_SECONDS)

        assert self.call_count == 2


class TestBootstrapAppsSuccessLogging:
    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    async def test_emits_load_completed_when_apps_running(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """The successful-initialization branch (running_count > 0) still emits APP_LOAD_COMPLETED."""
        event_capture.install(mock_hassette)
        mock_registry.manifests = {"app_a": MagicMock()}
        mock_registry.active_manifests = {}
        mock_registry.get_snapshot = Mock(return_value=MagicMock(running_count=1, failed_count=0))

        await lifecycle_service.bootstrap_apps(admission_mode=AppAdmissionMode.WAIT_FOR_RELEASE)

        assert_load_completed_count(event_capture, 1)
        # dup-ignore-end


class TestStartAppSpecificFactoryErrors:
    @pytest.mark.parametrize(
        "error",
        [
            UndefinedUserConfigError("no user_config_class"),
            InvalidInheritanceError("bad base class"),
        ],
        ids=["undefined_user_config", "invalid_inheritance"],
    )
    async def test_factory_error_skips_start(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
        mock_manifest: MagicMock,
        mock_factory: MagicMock,
        error: Exception,
    ) -> None:
        """A config or inheritance error from factory.create_instances is caught; nothing starts."""
        mock_registry.get_manifest = Mock(return_value=mock_manifest)
        mock_factory.create_instances.side_effect = error

        await lifecycle_service.start_app("test_app")

        mock_registry.get_live_apps.assert_not_called()


class TestStopAppFailure:
    async def test_registry_lookup_failure_does_not_raise(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        """An exception from the registry lookup is caught and logged, not propagated."""
        mock_registry.get_live_apps = Mock(side_effect=RuntimeError("registry corrupted"))
        lifecycle_service.shutdown_instances = AsyncMock()

        await lifecycle_service.stop_app("test_app")

        lifecycle_service.shutdown_instances.assert_not_called()


class TestReloadAppFailure:
    async def test_stop_failure_prevents_start_and_does_not_raise(self, lifecycle_service: AppLifecycleService) -> None:
        """If the unlocked stop body raises, reload_app catches it and never starts the app.

        reload_app calls _stop_app_unlocked/_start_app_unlocked directly (not the public
        stop_app/start_app) so it can hold the app-key lock across both — see TestReloadAppLocking.
        """
        lifecycle_service._stop_app_unlocked = AsyncMock(side_effect=RuntimeError("stop blew up"))
        lifecycle_service._start_app_unlocked = AsyncMock()

        await lifecycle_service.reload_app("test_app")

        lifecycle_service._start_app_unlocked.assert_not_called()


class TestStartAppsErrorAggregation:
    async def test_one_app_failing_does_not_block_others(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
    ) -> None:
        """gather(..., return_exceptions=True) lets other app starts proceed after one raises."""
        manifest_a = MagicMock()
        manifest_b = MagicMock()
        mock_registry.autostart_manifests = {"app_a": manifest_a, "app_b": manifest_b}
        mock_registry.get_manifest = Mock(side_effect=lambda k: {"app_a": manifest_a, "app_b": manifest_b}.get(k))

        started: list[str] = []

        async def fake_start_app(app_key: str, *, admission_mode: AppAdmissionMode) -> None:
            assert admission_mode is AppAdmissionMode.REJECT_IF_UNRELEASED
            if app_key == "app_a":
                raise RuntimeError("app_a exploded")
            started.append(app_key)

        lifecycle_service.start_app = fake_start_app  # pyright: ignore[reportAttributeAccessIssue]

        # Should not raise despite app_a's failure.
        await lifecycle_service.start_apps()

        assert started == ["app_b"]


class TestHandleChangeEventBranches:
    @pytest.mark.parametrize(
        ("changes", "is_released", "expected_broadcasts"),
        [
            (make_change_set(), True, 0),
            (make_change_set(metadata_apps={"app_a"}), True, 1),
            (make_change_set(metadata_apps={"app_a"}), False, 1),
        ],
        ids=["no_changes", "metadata_only_after_release", "metadata_only_before_release"],
    )
    async def test_change_with_no_lifecycle_action_skips_apply_and_broadcasts_iff_anything_changed(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
        changes: ChangeSet,
        is_released: bool,
        expected_broadcasts: int,
    ) -> None:
        """With no lifecycle action to take, apply_changes is always skipped -- but the
        APP_LOAD_COMPLETED broadcast still fires whenever *anything* changed.

        A metadata-only manifest change (e.g. display_name) never sets `has_changes`, so gating
        the broadcast on it instead of `has_any_change` would silently drop the signal a connected
        dashboard refetches on. That broadcast must also fire before bootstrap release opens:
        WebApiService can already be serving manifests by then (RuntimeQueryService.depends_on
        excludes AppHandler), and release may not open for a long time -- or at all, while Home
        Assistant is unreachable -- so deferring to the bootstrap-completion broadcast would leave
        that dashboard stale indefinitely.
        """
        event_capture.install(mock_hassette)
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = is_released
        apply_changes = stub_detected_changes(lifecycle_service, changes)

        await lifecycle_service.handle_change_event(frozenset())

        apply_changes.assert_not_called()
        assert_load_completed_count(event_capture, expected_broadcasts)

    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    async def test_unblocked_apps_are_folded_into_new_apps(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """Apps unblocked by reconcile_blocked_apps (and not already running/changing) are started."""
        event_capture.install(mock_hassette)
        lifecycle_service.change_detector.detect_changes = Mock(  # pyright: ignore[reportAttributeAccessIssue]
            return_value=make_change_set()
        )
        lifecycle_service.reconcile_blocked_apps = Mock(return_value={"unblocked_app"})
        mock_registry.enabled_manifests = {"unblocked_app": Mock()}
        set_registry_apps(mock_registry, {})

        applied: list[ChangeSet] = []

        async def capture_apply(
            changes: ChangeSet, _original_config: dict, _current_config: dict, **_kwargs: Any
        ) -> ReconcileResult:
            applied.append(changes)
            return ReconcileResult()

        lifecycle_service.apply_changes = capture_apply  # pyright: ignore[reportAttributeAccessIssue]

        await lifecycle_service.handle_change_event(frozenset())

        assert len(applied) == 1
        assert applied[0].new_apps == frozenset({"unblocked_app"})

        assert_load_completed_count(event_capture, 1)
        # dup-ignore-end

    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    def test_fold_unblocked_apps_preserves_metadata_apps(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
    ) -> None:
        """_fold_unblocked_apps_into_changes rebuilds a new ChangeSet when apps are unblocked --
        metadata_apps must survive that rebuild, not silently reset to empty.
        """
        lifecycle_service.reconcile_blocked_apps = Mock(return_value={"unblocked_app"})
        mock_registry.enabled_manifests = {"unblocked_app": Mock()}
        set_registry_apps(mock_registry, {})
        changes = make_change_set(metadata_apps={"other_app"})

        folded = lifecycle_service._fold_unblocked_apps_into_changes(changes)

        assert folded.new_apps == frozenset({"unblocked_app"})
        assert folded.metadata_apps == frozenset({"other_app"})
        # dup-ignore-end

    def test_fold_unblocked_apps_skips_disabled_and_orphaned_apps(
        self,
        lifecycle_service: AppLifecycleService,
        mock_registry: MagicMock,
    ) -> None:
        """An app the --app filter blocked, then disabled in config, comes back "unblocked" but
        must not be started -- nor may an unblocked key the ChangeSet is stopping as an orphan.
        """
        # The real reconcile_blocked_apps runs: the --app filter is gone, so every key blocked
        # before comes back unblocked, including disabled_app, which is no longer an enabled manifest.
        mock_registry.only_apps = set()
        mock_registry.unblock_apps = Mock(return_value={"disabled_app", "orphaned_app", "enabled_app"})
        mock_registry.enabled_manifests = {"orphaned_app": Mock(), "enabled_app": Mock()}
        set_registry_apps(mock_registry, {})
        # disabled_app is in no ChangeSet bucket, so only the enabled-manifest check excludes it;
        # orphaned_app is still enabled, so only the orphan check excludes it.
        changes = make_change_set(orphans={"orphaned_app"})

        folded = lifecycle_service._fold_unblocked_apps_into_changes(changes)

        assert folded.new_apps == frozenset({"enabled_app"})
        assert folded.orphans == frozenset({"orphaned_app"})

    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    async def test_pre_release_changes_are_deferred_and_coalesced(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        event_capture.install(mock_hassette)
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False
        apply_changes = stub_detected_changes(lifecycle_service, make_change_set(new_apps={"my_app"}))

        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/first.py")}))
        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/second.py")}))

        apply_changes.assert_not_called()
        pending = lifecycle_service._pending_reconciliation
        assert pending is not None
        assert pending.original_apps_config is not None
        assert pending.current_apps_config is not None
        assert pending.changed_paths == frozenset({Path("/tmp/first.py"), Path("/tmp/second.py")})
        assert event_capture.by_topic(Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED) == []
        # dup-ignore-end

    async def test_stale_pre_release_diff_is_merged_into_post_release_change(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
    ) -> None:
        """A pre-release reconciliation still queued when release opens must be folded into
        the next post-release diff's baseline and paths (not dropped, not left to be replayed
        later as a stale standalone diff), and the queue must be cleared afterward.
        """
        # Queue a pre-release change while still unreleased.
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False
        stub_detected_changes(lifecycle_service, make_change_set(new_apps={"pre_release_app"}))

        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/pre.py")}))

        pending = lifecycle_service._pending_reconciliation
        assert pending is not None
        pending_original_snapshot = pending.original_apps_config
        assert pending_original_snapshot is not None

        # Release opens; a newer post-release change arrives with its own fresh baseline.
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = True

        captured_calls: list[tuple[dict | None, dict | None, frozenset[Path] | None]] = []

        def capture_detect_changes(original, current, changed_paths, **_kwargs):
            captured_calls.append((original, current, changed_paths))
            return make_change_set(new_apps={"post_release_app"})

        lifecycle_service.change_detector.detect_changes = capture_detect_changes  # pyright: ignore[reportAttributeAccessIssue]
        lifecycle_service.apply_changes = AsyncMock(side_effect=run_adopt_hook)

        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/post.py")}))

        # The merge must use the pre-release baseline (not the fresh baseline from this call) and
        # union the changed paths, proving the queued snapshot was folded into this diff rather than
        # dropped or replayed later on its own.
        assert captured_calls[0][0] is pending_original_snapshot
        assert captured_calls[0][2] == frozenset({Path("/tmp/pre.py"), Path("/tmp/post.py")})

        # The queue is cleared so bootstrap's later replay can't re-apply this stale snapshot.
        assert lifecycle_service._pending_reconciliation is None
        lifecycle_service.apply_changes.assert_awaited_once()

    async def test_a_queued_pre_release_path_reaches_the_reload_all_rule(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """A helper edited before release and still queued can make the first post-release event a reload-all."""
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False
        stub_detected_changes(lifecycle_service, make_change_set(new_apps={"pre_release_app"}))
        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/pre_helper.py")}))
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = True
        stub_detected_changes(lifecycle_service, make_change_set(new_apps={"post_release_app"}))
        plan_reload_all = AsyncMock(return_value=None)
        lifecycle_service._plan_reload_all = plan_reload_all  # pyright: ignore[reportAttributeAccessIssue]

        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/post.py")}))

        assert plan_reload_all.await_args is not None
        changed_paths = plan_reload_all.await_args.args[1]
        assert changed_paths == frozenset({Path("/tmp/pre_helper.py"), Path("/tmp/post.py")})

    async def test_a_refused_manual_reload_leaves_the_queued_reconciliation(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """A manual reload-all refusing after it read the queue commits nothing, so bootstrap's replay still runs."""
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = False
        stub_detected_changes(lifecycle_service, make_change_set(new_apps={"pre_release_app"}))
        await lifecycle_service.handle_change_event(changed_file_paths=frozenset({Path("/tmp/pre.py")}))
        pending = lifecycle_service._pending_reconciliation
        assert pending is not None
        mock_hassette.app_bootstrap_coordinator.is_released.return_value = True
        stub_detected_changes(lifecycle_service, make_change_set(reload_apps={"app_a"}))
        lifecycle_service.apply_changes = AsyncMock(side_effect=ReloadBusyError("busy"))

        with pytest.raises(ReloadBusyError):
            await lifecycle_service.reconcile_from_disk(ManualReload(wait=False))

        assert lifecycle_service._pending_reconciliation is pending

    async def test_concurrent_invocations_are_serialized_by_the_reconcile_lock(
        self, lifecycle_service: AppLifecycleService
    ) -> None:
        """Two overlapping handle_change_event() calls — as the bus's ``parallel`` dispatch
        mode produces when two file-watcher events fire close together (BusService._dispatch
        spawns one task per handler invocation rather than awaiting handlers sequentially) —
        must not run concurrently. Without serialization, the second call could commit its config
        (and replace self.registry.manifests) before the first call finishes reading it, tearing
        the "what was the world like before this change" snapshot.
        """
        race = ChangeEventLockRace(lifecycle_service)
        empty = make_change_set()

        # Wrapped rather than assigned directly (unlike the resolve_only_apps case below) only
        # because _commit_candidate takes the candidate; the gating behavior is identical.
        async def gated_commit(_candidate: object) -> None:
            await race.gated_call()

        lifecycle_service._build_candidate = Mock(return_value=None)  # pyright: ignore[reportAttributeAccessIssue]
        lifecycle_service._commit_candidate = gated_commit  # pyright: ignore[reportAttributeAccessIssue]
        lifecycle_service.resolve_only_apps = AsyncMock()
        lifecycle_service.change_detector.detect_changes = Mock(return_value=empty)  # pyright: ignore[reportAttributeAccessIssue]

        first_task = await race.start_first(lifecycle_service.handle_change_event(frozenset()))

        await race.run_concurrent_call_and_assert_serialized(first_task)


class TestReplayPreReleaseReconciliationBranches:
    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    async def test_metadata_only_replay_broadcasts_without_applying(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """A deferred reconciliation that replays as metadata-only (e.g. a display_name edit
        queued before release opened) must still broadcast once replayed -- mirrors
        handle_change_event()'s metadata-only branch, since this is its sibling per the shared
        _fold_unblocked_apps_into_changes() docstring.
        """
        event_capture.install(mock_hassette)
        lifecycle_service._pending_reconciliation = PendingReconciliation(
            original_apps_config={}, current_apps_config={}, changed_paths=frozenset()
        )
        lifecycle_service.resolve_only_apps = AsyncMock()
        apply_changes = stub_detected_changes(lifecycle_service, make_change_set(metadata_apps={"app_a"}))

        await lifecycle_service._replay_pre_release_reconciliation_if_needed()

        apply_changes.assert_not_called()
        assert_load_completed_count(event_capture, 1)
        # dup-ignore-end

    # dup-ignore-start: pytest test function signature — Python has no way to share a function
    # signature between separate test functions (see .claude/rules/tests-unit-core.md).
    async def test_no_change_replay_does_not_broadcast(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        event_capture: EventCapture,
    ) -> None:
        """A deferred reconciliation that replays as a genuine no-op must not broadcast."""
        event_capture.install(mock_hassette)
        lifecycle_service._pending_reconciliation = PendingReconciliation(
            original_apps_config={}, current_apps_config={}, changed_paths=frozenset()
        )
        lifecycle_service.resolve_only_apps = AsyncMock()
        apply_changes = stub_detected_changes(lifecycle_service, make_change_set())

        await lifecycle_service._replay_pre_release_reconciliation_if_needed()

        apply_changes.assert_not_called()
        assert event_capture.by_topic(Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED) == []
        # dup-ignore-end


class TestReplayPreReleaseReconciliationSerialization:
    async def test_replay_and_handle_change_event_do_not_race(self, lifecycle_service: AppLifecycleService) -> None:
        """_replay_pre_release_reconciliation_if_needed() (called from bootstrap_apps()) reads and
        clears the same _pending_reconciliation state as handle_change_event(); both must serialize on
        _reconcile_lock. Without that, a file-watcher event arriving while bootstrap is replaying
        could race the take/clear of that state.
        """
        race = ChangeEventLockRace(lifecycle_service)
        empty = make_change_set()

        lifecycle_service._pending_reconciliation = PendingReconciliation(
            original_apps_config={},
            current_apps_config={},
            changed_paths=frozenset(),
        )

        lifecycle_service.resolve_only_apps = race.gated_call  # pyright: ignore[reportAttributeAccessIssue]

        # Like the real _commit_candidate(), re-apply the --app filter, so handle_change_event()
        # reaches the gated collaborator too.
        async def stub_commit(_candidate: object) -> None:
            await lifecycle_service.resolve_only_apps()

        lifecycle_service._build_candidate = Mock(return_value=None)  # pyright: ignore[reportAttributeAccessIssue]
        lifecycle_service._commit_candidate = stub_commit  # pyright: ignore[reportAttributeAccessIssue]
        lifecycle_service.change_detector.detect_changes = Mock(return_value=empty)  # pyright: ignore[reportAttributeAccessIssue]

        first_task = await race.start_first(lifecycle_service._replay_pre_release_reconciliation_if_needed())

        # The lock-holding take() already ran before the gated await, so the pending state is already
        # cleared even though the replay hasn't finished — proving the take happens inside the lock.
        assert lifecycle_service._pending_reconciliation is None

        await race.run_concurrent_call_and_assert_serialized(first_task)


class TestTakePreReleaseReconciliation:
    def test_returns_all_none_when_nothing_is_queued(self, lifecycle_service: AppLifecycleService) -> None:
        """With no pending reconciliation, take() returns (None, None, frozenset()) rather than raising --
        the caller-side null check this enables is what lets callers treat a fresh queue and an
        emptied one identically.
        """
        assert lifecycle_service._pending_reconciliation is None

        result = lifecycle_service._take_pre_release_reconciliation()

        assert result == (None, None, frozenset())


class TestBuildCandidateFailure:
    async def test_a_watcher_build_failure_is_logged_and_yields_none(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """An invalid config on disk doesn't raise for the watcher: there is no caller to tell, so it's logged."""
        object.__setattr__(mock_hassette.config, "build_reload_candidate", Mock(side_effect=RuntimeError("disk error")))

        assert lifecycle_service._build_candidate(raise_invalid=False) is None

    async def test_a_manual_build_failure_raises_config_invalid(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """A manual reload-all refuses on an invalid config, naming the error."""
        object.__setattr__(
            mock_hassette.config, "build_reload_candidate", Mock(side_effect=ConfigError("bad toml at line 3"))
        )

        with pytest.raises(ReloadConfigInvalidError, match="bad toml at line 3"):
            lifecycle_service._build_candidate(raise_invalid=True)


async def reconcile_one_instance(
    lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, instance: AsyncMock
) -> Any:
    """Reconcile registrations for a single app instance and return the recorded executor call.

    Every test below asserts on one positional or keyword argument of the resulting
    `command_executor.reconcile_registrations` call, so returning `call_args` directly keeps each
    test to its own arrangement plus its own assertion.
    """
    await lifecycle_service.reconcile_app_registrations("test_app", {"test_instance": instance})
    return mock_hassette.command_executor.reconcile_registrations.call_args


class TestReconcileAppRegistrationsDegradedPaths:
    @pytest.mark.parametrize(
        "break_read",
        [
            pytest.param(
                lambda _hassette, inst: setattr(inst.bus, "get_listeners", Mock(side_effect=RuntimeError("bus"))),
                id="bus_listeners",
            ),
            pytest.param(
                lambda hassette, _inst: setattr(
                    hassette.bus_service.router, "get_listeners_by_owner", Mock(side_effect=RuntimeError("router"))
                ),
                id="router_listeners",
            ),
            pytest.param(
                lambda _hassette, inst: setattr(
                    inst.scheduler, "get_job_db_ids", Mock(side_effect=RuntimeError("scheduler"))
                ),
                id="scheduler_jobs",
            ),
        ],
    )
    async def test_failed_live_id_read_skips_reconcile(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_app_instance: AsyncMock,
        break_read: Callable[[MagicMock, AsyncMock], None],
    ) -> None:
        """A failed live-ID read skips the reconcile instead of retiring rows from a partial set."""
        mock_app_instance.bus.get_listeners = Mock(return_value=[MagicMock(db_id=1)])
        mock_hassette.bus_service.router.get_listeners_by_owner = Mock(return_value=[])
        mock_app_instance.scheduler.get_job_db_ids = Mock(return_value=[7])
        break_read(mock_hassette, mock_app_instance)

        await lifecycle_service.reconcile_app_registrations("test_app", {"test_instance": mock_app_instance})
        mock_hassette.command_executor.reconcile_registrations.assert_not_called()

    # dup-ignore-start: reconcile_app_registrations ID-collection tests, each arranging one
    # collaborator to fail (or succeed) and asserting a different slice of the resulting
    # executor call; the shared arrange/act/assert shape is already down to three lines and
    # parametrizing it would need a setup callable per row to say less than the bodies do.
    async def test_router_safety_guard_unions_listener_ids(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, mock_app_instance: AsyncMock
    ) -> None:
        """Router-known listener IDs are unioned in; a router listener with no db_id is excluded."""
        mock_app_instance.bus.get_listeners = Mock(return_value=[MagicMock(db_id=1)])
        mock_hassette.bus_service.router.get_listeners_by_owner = Mock(
            return_value=[MagicMock(db_id=2), MagicMock(db_id=None)]
        )

        call_kwargs = await reconcile_one_instance(lifecycle_service, mock_hassette, mock_app_instance)
        # Bus-collected (1) unioned with router-collected (2); the None-db_id router listener excluded.
        assert set(call_kwargs.args[1]) == {1, 2}
        # dup-ignore-end

    # dup-ignore-start: reconcile_app_registrations ID-collection tests, each arranging one
    # collaborator to fail (or succeed) and asserting a different slice of the resulting
    # executor call; the shared arrange/act/assert shape is already down to three lines and
    # parametrizing it would need a setup callable per row to say less than the bodies do.
    async def test_collects_live_listener_and_job_ids(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, mock_app_instance: AsyncMock
    ) -> None:
        """Listener IDs with a db_id are collected; None db_ids are excluded. Job IDs pass through."""
        listener_with_id = MagicMock(db_id=42)
        listener_without_id = MagicMock(db_id=None)
        mock_app_instance.bus.get_listeners = Mock(return_value=[listener_with_id, listener_without_id])
        mock_app_instance.scheduler.get_job_db_ids = Mock(return_value=[7, 8])

        call_kwargs = await reconcile_one_instance(lifecycle_service, mock_hassette, mock_app_instance)
        assert set(call_kwargs.args[1]) == {42}
        assert call_kwargs.args[2] == [7, 8]
        # dup-ignore-end


async def run_adopt_hook(changes: ChangeSet, *_args: Any, adopt: Any = None, **_kwargs: Any) -> ReconcileResult:
    """An ``apply_changes`` stand-in that only runs the commit hook, as the real one does once it holds the locks."""
    if adopt is not None:
        await adopt(changes)
    return ReconcileResult()


class TestReloadAllRestartDecision:
    """``_decide_restart`` for a reload-all's keys, decided under each key's lock (spec 162 D1)."""

    def test_a_still_tracked_restart_key_restarts_as_a_full_reimport(
        self, lifecycle_service: AppLifecycleService
    ) -> None:
        restart = lifecycle_service._decide_restart("app_a", make_change_set(), {}, {}, full_reimport=True)

        assert restart is not None
        assert restart.force_reload

    def test_a_key_stopped_while_the_reload_waited_stays_stopped(self, lifecycle_service: AppLifecycleService) -> None:
        """Nothing is left to restart a key stopped while the reload waited, once ``absorb`` took its config reload."""
        lifecycle_service.should_auto_reconcile = Mock(return_value=True)  # pyright: ignore[reportAttributeAccessIssue]

        assert lifecycle_service._decide_restart("app_a", make_change_set(), {}, {}, full_reimport=False) is None

    def test_a_stopped_key_whose_file_changed_follows_the_watcher_rule(
        self, lifecycle_service: AppLifecycleService
    ) -> None:
        changes = make_change_set(file_changed_apps={"app_a"})
        lifecycle_service.should_auto_reconcile = Mock(return_value=True)  # pyright: ignore[reportAttributeAccessIssue]

        restart = lifecycle_service._decide_restart("app_a", changes, {}, {}, full_reimport=False)

        assert restart is not None
        assert restart.force_reload


class TestReloadAllAbsorb:
    """``ReloadAllPlan.absorb``: what a reload-all takes out of the change set it runs with."""

    PLAN = ReloadAllPlan(restart_keys=frozenset({"app_a"}), evict_roots=frozenset())

    def test_config_only_reimports_are_dropped_and_own_file_changes_kept(self) -> None:
        changes = make_change_set(file_changed_apps={"app_f"}, reimport_field_apps={"app_a", "app_b"})

        absorbed = self.PLAN.absorb(changes)

        assert absorbed.file_changed_apps == frozenset({"app_f"})
        assert not absorbed.reimport_field_apps

    def test_a_restart_keys_config_reload_is_dropped_and_another_keys_kept(self) -> None:
        changes = make_change_set(reload_apps={"app_a", "app_b"}, new_apps={"app_n"}, orphans={"app_o"})

        absorbed = self.PLAN.absorb(changes)

        assert absorbed.reload_apps == frozenset({"app_b"})
        assert absorbed.new_apps == frozenset({"app_n"})
        assert absorbed.orphans == frozenset({"app_o"})


class TestRestartsInReloadAll:
    """``restarts_in_reload_all``: the one rule for whether a key restarts in a reload-all (spec 162 D1)."""

    @staticmethod
    def decide(
        *,
        enabled: bool = True,
        tracked: bool = True,
        file_changed: bool = False,
        excluded: frozenset[str] | None = None,
        only_apps: frozenset[str] | None = None,
    ) -> bool:
        return restarts_in_reload_all(
            "app_a",
            MagicMock(enabled=enabled),
            tracked=tracked,
            file_changed=file_changed,
            excluded=excluded or frozenset(),
            only_apps=only_apps or frozenset(),
        )

    def test_a_tracked_key_restarts(self) -> None:
        assert self.decide()

    def test_an_untracked_key_does_not(self) -> None:
        assert not self.decide(tracked=False)

    def test_an_untracked_key_whose_own_file_changed_does(self) -> None:
        assert self.decide(tracked=False, file_changed=True)

    def test_a_disabled_key_does_not_even_when_tracked_or_edited(self) -> None:
        assert not self.decide(enabled=False)
        assert not self.decide(enabled=False, tracked=False, file_changed=True)

    def test_a_key_the_app_filter_blocks_does_not_even_when_tracked_or_edited(self) -> None:
        assert not self.decide(only_apps=frozenset({"app_b"}))
        assert not self.decide(only_apps=frozenset({"app_b"}), tracked=False, file_changed=True)

    def test_a_key_named_in_the_filter_restarts(self) -> None:
        assert self.decide(only_apps=frozenset({"app_a"}))

    def test_a_new_or_orphaned_key_does_not_even_when_tracked_or_edited(self) -> None:
        assert not self.decide(excluded=frozenset({"app_a"}))
        assert not self.decide(excluded=frozenset({"app_a"}), tracked=False, file_changed=True)


class TestReloadAllRestartKeys:
    """``_reload_all_restart_keys``: the keys a reload-all plans to restart (spec 162 D1)."""

    def config(self, *keys: str) -> dict[str, Any]:
        return {key: MagicMock(enabled=True) for key in keys}

    def test_tracked_keys_restart_and_untracked_ones_dont(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        mock_registry.tracked_app_keys = Mock(return_value=["app_a"])

        keys = lifecycle_service._reload_all_restart_keys(self.config("app_a", "app_b"), make_change_set(), frozenset())

        assert keys == frozenset({"app_a"})

    def test_an_untracked_key_restarts_only_when_its_own_file_changed(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        mock_registry.tracked_app_keys = Mock(return_value=[])
        changes = make_change_set(file_changed_apps={"app_a"}, reimport_field_apps={"app_b"})

        keys = lifecycle_service._reload_all_restart_keys(self.config("app_a", "app_b"), changes, frozenset())

        assert keys == frozenset({"app_a"})

    def test_a_key_the_app_filter_blocks_is_not_restarted(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        mock_registry.tracked_app_keys = Mock(return_value=["app_a", "app_b"])

        keys = lifecycle_service._reload_all_restart_keys(
            self.config("app_a", "app_b"), make_change_set(), frozenset({"app_a"})
        )

        assert keys == frozenset({"app_a"})

    def test_new_and_orphaned_keys_are_left_to_their_buckets(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        mock_registry.tracked_app_keys = Mock(return_value=["app_a", "app_b"])

        keys = lifecycle_service._reload_all_restart_keys(
            self.config("app_a", "app_b"), make_change_set(new_apps={"app_b"}), frozenset()
        )

        assert keys == frozenset({"app_a"})

    async def test_a_key_with_an_action_in_flight_is_restarted(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        """A start under way when the reload-all plans finishes first, then restarts onto the new code."""
        mock_registry.tracked_app_keys = Mock(return_value=[])
        lock = lifecycle_service._get_app_key_lock("app_b")
        await lock.acquire()
        try:
            keys = lifecycle_service._reload_all_restart_keys(
                self.config("app_a", "app_b"), make_change_set(), frozenset()
            )
        finally:
            lock.release()

        assert keys == frozenset({"app_b"})
