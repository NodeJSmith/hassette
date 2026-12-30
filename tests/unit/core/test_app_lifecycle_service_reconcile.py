"""Unit tests for AppLifecycleService — reconciliation, config, and manifest persistence.

Part of the AppLifecycleService unit-test family (``test_app_lifecycle_service*.py``);
shared fixtures live in ``_fixtures_app_lifecycle.py`` via ``conftest.py``.
"""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from hassette.core.app_lifecycle.service import AppLifecycleService
from hassette.exceptions import ReloadConfigInvalidError
from hassette.types import Topic
from hassette.types.enums import BlockReason
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from hassette.config.classes import AppManifest


class TestReconcileBlockedApps:
    def test_blocks_non_only_apps(self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock) -> None:
        """Blocks all apps except the ones in the exclusive-app filter."""
        mock_registry.only_apps = frozenset({"app_a"})
        mock_registry.enabled_manifests = {"app_a": MagicMock(), "app_b": MagicMock(), "app_c": MagicMock()}
        mock_registry.unblock_apps = Mock(return_value=set())

        lifecycle_service.reconcile_blocked_apps()

        block_calls = mock_registry.block_app.call_args_list
        blocked_keys = {call[0][0] for call in block_calls}
        assert blocked_keys == {"app_b", "app_c"}
        for call in block_calls:
            assert call[0][1] == BlockReason.ONLY_APP

    def test_keeps_every_app_in_a_multi_key_filter(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        """`--app a --app b` blocks only the apps outside the filter."""
        mock_registry.only_apps = frozenset({"app_a", "app_b"})
        mock_registry.enabled_manifests = {"app_a": MagicMock(), "app_b": MagicMock(), "app_c": MagicMock()}
        mock_registry.unblock_apps = Mock(return_value=set())

        lifecycle_service.reconcile_blocked_apps()

        blocked_keys = {call[0][0] for call in mock_registry.block_app.call_args_list}
        assert blocked_keys == {"app_c"}

    def test_unblocks_when_only_apps_cleared(
        self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock
    ) -> None:
        """Unblocks previously blocked apps when the exclusive-app filter is empty."""
        mock_registry.only_apps = frozenset()
        mock_registry.enabled_manifests = {"app_a": MagicMock(), "app_b": MagicMock()}
        mock_registry.unblock_apps = Mock(return_value={"app_b"})

        lifecycle_service.reconcile_blocked_apps()

        mock_registry.unblock_apps.assert_called_once_with(BlockReason.ONLY_APP)
        mock_registry.block_app.assert_not_called()


class TestResolveOnlyApps:
    def test_config_keys_set_the_filter(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_registry: MagicMock,
    ) -> None:
        """Every requested key that names an enabled app becomes the filter."""
        mock_hassette.config.only_apps = ("app_a", "app_b")
        mock_registry.enabled_manifests = {"app_a": MagicMock(), "app_b": MagicMock(), "app_c": MagicMock()}

        lifecycle_service.resolve_only_apps()

        mock_registry.set_only_apps.assert_called_with({"app_a", "app_b"})

    def test_unknown_key_still_filters_everything_out(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_registry: MagicMock,
    ) -> None:
        """A mistyped key matches no app rather than silently starting all of them."""
        mock_hassette.config.only_apps = ("app_typo",)
        mock_registry.enabled_manifests = {"app_a": MagicMock()}

        lifecycle_service.resolve_only_apps()

        mock_registry.set_only_apps.assert_called_with({"app_typo"})

    def test_honored_in_prod_mode(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_registry: MagicMock,
    ) -> None:
        """The --app flag works in both dev and production mode."""
        mock_hassette.config.dev_mode = False
        mock_hassette.config.only_apps = ("app_a",)
        mock_registry.enabled_manifests = {"app_a": MagicMock(), "app_b": MagicMock()}

        lifecycle_service.resolve_only_apps()

        mock_registry.set_only_apps.assert_called_with({"app_a"})


class TestRefreshConfig:
    async def test_an_error_while_reloading_leaves_the_apps_as_they_were(
        self,
        real_registry_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_manifest: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An error that isn't an invalid config is a bug, so it is logged with its traceback too."""
        registry = real_registry_service.registry
        registry.set_manifests({"app_a": mock_manifest})
        object.__setattr__(mock_hassette.config, "reload", Mock(side_effect=RuntimeError("disk error")))
        real_registry_service._bootstrapped.set()

        with pytest.raises(ReloadConfigInvalidError, match="see the Hassette log") as raised:
            await real_registry_service.refresh_config()

        assert "disk error" not in str(raised.value)

        assert list(registry.manifests) == ["app_a"]
        (record,) = [r for r in caplog.records if "Config reload rejected" in r.message]
        assert record.exc_info
        # A rejection changes what the dashboard shows too, so it is announced like a successful read.
        (announced,) = mock_hassette.send_event.await_args_list
        assert announced.args[0].topic == Topic.HASSETTE_EVENT_CONFIG_READ

    async def test_only_apps_filter_is_restored_before_manifests_persist(
        self, real_registry_service: AppLifecycleService, mock_hassette: MagicMock
    ) -> None:
        """The --app filter is back in place before the persist await, so a status read during
        that write never sees the filter cleared.
        """
        manifest1 = MagicMock()
        manifest1.enabled = True
        registry = real_registry_service.registry
        registry.set_manifests({"app_a": manifest1})
        registry.set_only_apps({"app_a"})
        mock_hassette.config.apps.manifests = {"app_a": manifest1}
        mock_hassette.config.only_apps = ("app_a",)
        object.__setattr__(mock_hassette.config, "reload", Mock())
        filters_seen_during_persist: list[frozenset[str]] = []
        real_registry_service.persist_manifests = AsyncMock(  # pyright: ignore[reportAttributeAccessIssue]
            side_effect=lambda: filters_seen_during_persist.append(registry.only_apps)
        )

        await real_registry_service.refresh_config()

        assert filters_seen_during_persist == [frozenset({"app_a"})]
        assert registry.only_apps == frozenset({"app_a"})


class TestReconcileAppRegistrations:
    """Tests for reconcile_app_registrations — the post-ready reconciliation helper."""

    async def test_reconcile_calls_reconcile_registrations(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_app_instance: AsyncMock,
    ) -> None:
        """reconcile_registrations() is called with live IDs after barriers complete."""
        instances = {"test_instance": mock_app_instance}
        await lifecycle_service.reconcile_app_registrations("test_app", instances)

        mock_hassette.command_executor.reconcile_registrations.assert_awaited_once()
        call_kwargs = mock_hassette.command_executor.reconcile_registrations.call_args
        assert call_kwargs.args[0] == "test_app"

    async def test_reconcile_failure_does_not_raise(
        self,
        lifecycle_service: AppLifecycleService,
        mock_hassette: MagicMock,
        mock_app_instance: AsyncMock,
    ) -> None:
        """Reconciliation failure is swallowed — does not propagate to caller."""
        mock_hassette.command_executor.reconcile_registrations = AsyncMock(side_effect=RuntimeError("DB full"))

        instances = {"test_instance": mock_app_instance}

        await lifecycle_service.reconcile_app_registrations("test_app", instances)


async def reconcile_one_instance(
    lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, instance: AsyncMock
) -> Any:
    """Reconcile one app instance and return the executor's ``reconcile_registrations`` call."""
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


class TestSetAppsConfigs:
    def test_sets_manifests_on_registry(self, lifecycle_service: AppLifecycleService, mock_registry: MagicMock) -> None:
        """Calls registry.set_manifests with the provided config."""
        manifests: dict[str, AppManifest] = {"app_a": MagicMock()}

        lifecycle_service.set_apps_configs(manifests)

        mock_registry.set_manifests.assert_called_once()
        mock_registry.set_only_apps.assert_called_with(())


class TestPersistManifests:
    """Tests for persist_manifests() — the per-item-isolated manifest upsert trigger."""

    async def test_upserts_every_manifest_in_registry(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, mock_registry: MagicMock
    ) -> None:
        """Calls command_executor.upsert_app_manifest once per manifest currently in the registry."""
        manifest_a = MagicMock()
        manifest_b = MagicMock()
        mock_registry.manifests = {"app_a": manifest_a, "app_b": manifest_b}

        await lifecycle_service.persist_manifests()

        mock_hassette.command_executor.upsert_app_manifest.assert_any_call(manifest_a)
        mock_hassette.command_executor.upsert_app_manifest.assert_any_call(manifest_b)
        assert mock_hassette.command_executor.upsert_app_manifest.await_count == 2

    async def test_one_failure_does_not_block_remaining_upserts(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, mock_registry: MagicMock
    ) -> None:
        """A failed upsert is isolated — the remaining manifests still get persisted, and the
        failure never propagates out of persist_manifests() to the bootstrap/reload caller.
        """
        manifest_a = MagicMock()
        manifest_b = MagicMock()
        mock_registry.manifests = {"app_a": manifest_a, "app_b": manifest_b}
        mock_hassette.command_executor.upsert_app_manifest = AsyncMock(side_effect=[RuntimeError("DB full"), 1])

        await lifecycle_service.persist_manifests()

        assert mock_hassette.command_executor.upsert_app_manifest.await_count == 2

    async def test_upserts_run_concurrently_not_sequentially(
        self, lifecycle_service: AppLifecycleService, mock_hassette: MagicMock, mock_registry: MagicMock
    ) -> None:
        """A sequential loop would hang here: each upsert only returns once *both* are in
        flight, so a sequential implementation would await the first call forever — surfaced
        by `asyncio.wait_for` below as a `TimeoutError` rather than an actual hang. Deterministic
        per regression-test-patterns.md's startup-race pattern — no sleep-based timing races.
        """
        both_in_flight = asyncio.Event()
        in_flight_count = 0

        async def blocking_upsert(_manifest: object) -> None:
            nonlocal in_flight_count
            in_flight_count += 1
            if in_flight_count == 2:
                both_in_flight.set()
            await both_in_flight.wait()

        mock_registry.manifests = {"app_a": MagicMock(), "app_b": MagicMock()}
        mock_hassette.command_executor.upsert_app_manifest = AsyncMock(side_effect=blocking_upsert)

        await asyncio.wait_for(lifecycle_service.persist_manifests(), timeout=HANG_GUARD_TIMEOUT_SECONDS)

        assert in_flight_count == 2
