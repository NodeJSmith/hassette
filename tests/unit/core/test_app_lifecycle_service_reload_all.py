"""Unit tests for the reload-all restart rule on AppLifecycleService.

Split out of ``test_app_lifecycle_service_coverage.py`` to keep each file under the size gate. Covers
``_decide_restart``, ``ReloadAllPlan.absorb``, ``restarts_in_reload_all`` and ``_reload_all_restart_keys``.
"""

from typing import Any
from unittest.mock import MagicMock, Mock

from hassette.core.app_lifecycle_common import ReloadAllPlan
from hassette.core.app_lifecycle_reconcile import restarts_in_reload_all
from hassette.core.app_lifecycle_service import AppLifecycleService
from tests.support.factories import make_change_set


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
