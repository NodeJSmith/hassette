"""AppChangeReconcilerMixin — file-watcher and config-change detection and reconciliation."""

import asyncio
import typing
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass
from logging import Logger
from pathlib import Path

import hassette.event_handling.accessors as A
from hassette.core.app_change_detector import ChangeSet
from hassette.core.app_lifecycle_common import ActionOutcomes, log_refusals
from hassette.events.hassette import HassetteSimpleEvent
from hassette.exceptions import AppBlockedError, AppRemovedError, ConfigError
from hassette.schemas.app_config_shape import configs_by_name, configured_instance_names
from hassette.types import Topic
from hassette.utils.exception_utils import get_short_traceback

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.config.classes import AppManifest
    from hassette.core.app_bootstrap_coordinator import AppBootstrapCoordinator
    from hassette.core.app_change_detector import AppChangeDetector
    from hassette.core.app_factory import AppFactory
    from hassette.core.app_key_lock import AppKeyLock
    from hassette.core.app_lifecycle_common import PendingReconciliation
    from hassette.core.app_registry import AppRegistry
    from hassette.schemas.app_outcomes import InstanceOutcome


@dataclass(frozen=True)
class AppRestart:
    """One app's part of a config or file change: which of its instances to stop and recreate."""

    app_key: str
    names: tuple[str, ...] | None = None
    """The instance names to touch, or None for every instance of the app. Each one is stopped if tracked, and
    created if still configured, so a removed name is only stopped and an added one only created."""
    force_reload: bool = False
    """Re-import the app class from disk, if its file changed, before recreating. Only set with ``names=None``:
    a re-import always restarts every instance."""


class AppChangeReconcilerMixin:
    """File-watcher and config-change detection and reconciliation for ``AppLifecycleService``."""

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    hassette: "Hassette"
    logger: Logger
    registry: "AppRegistry"
    factory: "AppFactory"
    change_detector: "AppChangeDetector"
    bootstrap_coordinator: "AppBootstrapCoordinator"
    _change_event_lock: asyncio.Lock
    _pending_reconciliation: "PendingReconciliation | None"
    _get_app_key_lock: Callable[[str], "AppKeyLock"]
    _resolve_manifest: Callable[[str], "AppManifest | None"]
    _record_pre_release_reconciliation: Callable[..., None]
    _take_pre_release_reconciliation: Callable[
        [], tuple[dict[str, "AppManifest"] | None, dict[str, "AppManifest"] | None, frozenset[Path]]
    ]
    should_autostart: Callable[[str], bool]
    should_auto_reconcile: Callable[[str], bool]
    start_app: Callable[..., Awaitable[tuple["InstanceOutcome", ...]]]
    stop_app: Callable[[str], Awaitable[tuple["InstanceOutcome", ...]]]
    _start_app_unlocked: Callable[..., Awaitable[None]]
    _stop_app_unlocked: Callable[..., Awaitable[None]]
    _stop_targets: Callable[[str], set[str]]
    _outcomes_for: Callable[[str, Iterable[str]], ActionOutcomes]
    _instance_in_config: Callable[[str, str, "AppManifest"], bool]
    _create_instance_unlocked: Callable[..., Awaitable[None]]
    _stop_instance_unlocked: Callable[..., Awaitable[None]]
    persist_manifests: Callable[[], Awaitable[None]]
    set_apps_configs: Callable[[dict[str, "AppManifest"]], None]
    resolve_only_apps: Callable[[], Awaitable[None]]
    _fold_unblocked_apps_into_changes: Callable[[ChangeSet], ChangeSet]

    async def apply_changes(
        self,
        changes: ChangeSet,
        original_config: dict[str, "AppManifest"],
        current_config: dict[str, "AppManifest"],
    ) -> None:
        """Apply detected changes by stopping, reloading, or starting apps.

        Precondition: the four change buckets are disjoint, as guaranteed by
        ``AppChangeDetector.detect_changes`` (orphans are keys absent from the
        current config; reimport/reload/new are all keys present in it). Orphans
        are processed first; a key in both ``orphans`` and a reload bucket would
        be stopped and then skipped. Callers constructing a ``ChangeSet`` by hand
        (e.g. tests) must keep the buckets disjoint.

        Args:
            changes: The set of changes to apply
            original_config: The app manifests before this change (used to diff per-instance
                ``app_config`` entries for the ``reload_apps`` bucket — see below)
            current_config: The app manifests after this change
        """
        self.logger.debug("Applying app changes: %s", changes)

        # AppBlockedError from the restarts and start_app() below is caught per app_key, even though it
        # should be structurally unreachable here: AppChangeDetector.detect_changes() filters every
        # ChangeSet bucket by only_apps before this method ever sees app_key, and
        # _fold_unblocked_apps_into_changes() only adds apps that were *just* unblocked. That
        # invariant spans three files and isn't enforced at this boundary, so if it's ever
        # violated, an uncaught raise here would abort every app after the blocked one.
        for app_key in changes.orphans:
            self.logger.debug("Stopping orphaned app %s", app_key)
            try:
                await self.stop_app(app_key)
            finally:
                # Its debug routes now answer 404, so nothing could end a capture left behind (spec 148 D8),
                # including on an instance the stop failed to remove or a stop cancelled partway. Instances the
                # stop did remove were already reset by ``shutdown_instance``; this covers the ones still here.
                for survivor in self.registry.get_live_apps(app_key).values():
                    survivor.set_debug_capture(False)
                self.registry.clear_debug_capture(app_key)
        if changes.orphans:
            self._queue_retire_unconfigured_instances()

        # Each key is decided under its own app-key lock: the decision reads registry state that a stop
        # already holding the lock can change while this waits. A key with nothing to restart releases its
        # lock as soon as it is decided; a key that restarts keeps it until the last replacement is
        # created. Keys are taken in sorted order so two callers can't deadlock.
        restarts: list[AppRestart] = []
        async with AsyncExitStack() as held:
            for app_key in sorted(changes.reimport_apps | changes.reload_apps):
                # `decision` releases the key's lock on leaving the block (no-op plan, raise, cancellation)
                # unless the lock is handed to `held` first, which then releases it after the restarts.
                async with AsyncExitStack() as decision:
                    await decision.enter_async_context(self._get_app_key_lock(app_key))
                    restart = self._decide_restart(
                        app_key, original_config, current_config, reimport=app_key in changes.reimport_apps
                    )
                    if restart is not None:
                        restarts.append(restart)
                        held.push_async_exit(decision.pop_all())
            await self._restart_apps_unlocked(restarts)

        for app_key in changes.new_apps:
            if not self.should_autostart(app_key):
                self.logger.debug("Skipping autostart of app %s (autostart=false)", app_key)
                continue

            self.logger.debug("Starting new app %s", app_key)
            try:
                log_refusals(self.logger, app_key, await self.start_app(app_key))
            except AppBlockedError:
                self.logger.error("Skipping start of blocked app %s — this should not be reachable", app_key)
            except AppRemovedError:
                self.logger.debug("Skipping start of app %s: its manifest is gone", app_key)

    def _decide_restart(
        self,
        app_key: str,
        original_config: dict[str, "AppManifest"],
        current_config: dict[str, "AppManifest"],
        *,
        reimport: bool,
    ) -> "AppRestart | None":
        """Decide what one reimported or reloaded key needs: a restart, or None for nothing.

        ``reimport`` is True for a key in ``reimport_apps`` and False for one in ``reload_apps``; the two buckets
        are disjoint (``AppChangeDetector.detect_changes``). Caller must hold the key's lock.
        """
        if not self._should_restart(app_key):
            return None
        if reimport:
            return AppRestart(app_key, force_reload=True)
        return self._plan_reload(app_key, original_config, current_config)

    def _should_restart(self, app_key: str) -> bool:
        if self.should_auto_reconcile(app_key):
            return True
        self.logger.debug("Skipping restart of autostart=false app %s (not running)", app_key)
        return False

    def _plan_reload(
        self,
        app_key: str,
        original_config: dict[str, "AppManifest"],
        current_config: dict[str, "AppManifest"],
    ) -> "AppRestart | None":
        """Plan the restart a config change needs, or return None when no instance changed.

        Instances compare by name, so moving a block restarts nothing, and a rename is one stop and
        one create. The plan covers the names only in the old config, the names only in the new one,
        and the names in both whose ``app_config`` dict changed. It covers every instance when the app
        has none running (dormant) or a manifest is missing on either side.

        A dormant app (no running instances) that reaches here via should_auto_reconcile
        (autostart just flipped to True) needs all instances created, not just the changed ones,
        or its unchanged siblings would stay unstarted.
        """
        old_manifest = original_config.get(app_key)
        new_manifest = current_config.get(app_key)
        if app_key not in self.registry or old_manifest is None or new_manifest is None:
            return AppRestart(app_key)

        old_instances = configs_by_name(old_manifest.app_config)
        new_instances = configs_by_name(new_manifest.app_config)
        changed = tuple(
            name
            for name in old_instances | new_instances
            if name not in old_instances or name not in new_instances or old_instances[name] != new_instances[name]
        )
        if not changed:
            self.logger.debug("No per-instance config changes detected for app %s", app_key)
            return None
        return AppRestart(app_key, names=changed)

    async def _restart_apps_unlocked(self, restarts: list["AppRestart"]) -> None:
        """Stop every instance the restarts replace, then create every replacement.

        Bus/Scheduler owner registries are keyed by instance name, and a config change can hand a
        name from one instance to another, within one app or across apps (``a`` -> ``b`` while
        another instance goes ``b`` -> ``c``). Creating any replacement while the old holder of its
        name is still running would let the old one's teardown remove the new one's registrations,
        so nothing is created until everything being replaced has stopped.

        Caller must hold the app-key lock of every restart's key (``apply_changes`` takes them while
        deciding the restarts, and ``asyncio.Lock`` is not reentrant).

        A name that left the config is gone once its stop ends, but its listeners stay active until something
        retires them, so the sweep's retire step is queued right after the stops. It runs on the database's write
        queue, which the reload doesn't wait on; if it is dropped, the next retention cycle retires them.

        No response carries these outcomes, so each restart's refusals are logged here, once per instance.
        """
        outcomes = {
            restart.app_key: self._outcomes_for(
                restart.app_key,
                self._stop_targets(restart.app_key) if restart.names is None else restart.names,
            )
            for restart in restarts
        }
        for restart in restarts:
            await self._stop_for_restart(restart, outcomes[restart.app_key])
        if any(self._stopped_name_left_config(restart.app_key, outcomes[restart.app_key]) for restart in restarts):
            self._queue_retire_unconfigured_instances()
        for restart in restarts:
            await self._start_for_restart(restart, outcomes[restart.app_key])
        for restart in restarts:
            log_refusals(self.logger, restart.app_key, outcomes[restart.app_key].snapshot())

    def _queue_retire_unconfigured_instances(self) -> None:
        """Ask the database to retire removed names' rows now, leaving a dropped request to the hourly sweep."""
        try:
            database = self.hassette.database_service
        except RuntimeError:
            # The accessor raises only when no DatabaseService is wired (a test harness); there are no rows to retire.
            self.logger.debug("DatabaseService not wired; no removed instance's rows to retire")
            return
        if not database.enqueue_retire_unconfigured_instances():
            self.logger.warning(
                "Dropped the queued retire of removed instances' rows; the next retention cycle does it"
            )

    def _stopped_name_left_config(self, app_key: str, outcomes: ActionOutcomes) -> bool:
        """Whether a restart's stop half targeted a name its app's current config doesn't have."""
        manifest = self.registry.get_manifest(app_key)
        configured = configured_instance_names(manifest.app_config) if manifest is not None else []
        return not set(outcomes.names).issubset(configured)

    async def _stop_for_restart(self, restart: "AppRestart", outcomes: ActionOutcomes) -> None:
        # Both stop bodies catch and log their own failures, so one app's failed stop can't abort the batch.
        if restart.names is None:
            self.logger.debug("Stopping app %s for reload", restart.app_key)
            await self._stop_app_unlocked(restart.app_key, outcomes=outcomes)
            return
        self.logger.debug("Stopping changed instance(s) %s of app %s", list(restart.names), restart.app_key)
        await asyncio.gather(
            *(self._stop_instance_unlocked(restart.app_key, name, outcomes=outcomes) for name in restart.names)
        )

    async def _start_for_restart(self, restart: "AppRestart", outcomes: ActionOutcomes) -> None:
        # AppRestart carries only the key and names, so the manifest is read from the registry here.
        app_key = restart.app_key
        app_manifest = self._resolve_manifest(app_key)
        if not app_manifest:
            self.logger.warning("App %s has no manifest any more; not restarting it", app_key)
            return

        if restart.names is None:
            outcomes.begin_create_half(configured_instance_names(app_manifest.app_config))
            try:
                await self._start_app_unlocked(app_key, app_manifest, restart.force_reload, outcomes=outcomes)
            except AppBlockedError:
                self.logger.error("Skipping reload of blocked app %s — this should not be reachable", app_key)
            except Exception:
                self.logger.error("Failed to reload app %s:\n%s", app_key, get_short_traceback())
            return

        async def create_one(name: str) -> None:
            # A failure of one instance must not abort the other instances, or the other apps in the batch.
            try:
                await self._create_instance_unlocked(app_key, name, app_manifest, outcomes=outcomes)
            except Exception:
                self.logger.error("Failed to reload instance %s of app %s:\n%s", name, app_key, get_short_traceback())

        valid = [name for name in restart.names if self._instance_in_config(app_key, name, app_manifest)]
        # A removed name gets no create, so its capture pair is pruned here; a whole-app start prunes in its create.
        self.registry.prune_stale_debug_capture(app_key, self.registry.configured_names(app_key))
        outcomes.begin_create_half(valid)
        await asyncio.gather(*(create_one(name) for name in valid))

    async def handle_change_event(
        self,
        changed_file_paths: typing.Annotated[frozenset[Path], A.get_path("payload.data.changed_file_paths")],
    ) -> None:
        """Handle changes detected by the file watcher.

        Called as a Bus event handler with DI-injected ``changed_file_paths``. Serialized by
        ``self._change_event_lock`` — this listener runs in the bus's ``parallel`` execution
        mode (framework tier), so two file-watcher events dispatched close together would
        otherwise run this method concurrently and race on ``_pending_reconciliation`` and on
        ``refresh_config()``'s in-place mutation of ``self.registry.manifests``.
        """
        async with self._change_event_lock:
            self.logger.debug("Handling app change event for files: %s", changed_file_paths)

            original_apps_config, current_apps_config = await self.refresh_config()

            if self.bootstrap_coordinator.is_released() and self._pending_reconciliation is not None:
                # A pre-release change is still queued. Fold it into this diff's baseline so the
                # comparison spans everything since before release, then clear the queue — otherwise
                # bootstrap's later replay would apply that stale snapshot on top of a config it no
                # longer matches.
                self.logger.debug("Merging queued pre-release reconciliation into post-release change")
                pending_original, _, pending_paths = self._take_pre_release_reconciliation()
                if pending_original is not None:
                    original_apps_config = pending_original
                    changed_file_paths |= pending_paths

            changes = self.change_detector.detect_changes(
                original_apps_config, current_apps_config, changed_file_paths, only_apps=self.registry.only_apps
            )

            changes = self._fold_unblocked_apps_into_changes(changes)

            if not changes.has_any_change:
                self.logger.debug("%s changed but no app changes detected", changed_file_paths)
                return

            if not self.bootstrap_coordinator.is_released():
                if changes.has_changes:
                    self.logger.debug("Deferring app reconciliation until bootstrap release opens")
                    self._record_pre_release_reconciliation(
                        original_apps_config=original_apps_config,
                        current_apps_config=current_apps_config,
                        changed_file_paths=changed_file_paths,
                    )
                else:
                    # A metadata-only change (e.g. display_name) has nothing for apply_changes()
                    # to redo later, so there's no reconciliation to defer. But WebApiService can
                    # already be serving manifests to a connected dashboard before bootstrap
                    # release opens (see RuntimeQueryService.depends_on, which excludes
                    # AppHandler), and release may not open for a long time -- or at all -- while
                    # Home Assistant is unreachable. Broadcast now via _reconcile_changes(), which
                    # skips apply_changes() since changes.has_changes is False here.
                    self.logger.debug("%s changed (metadata-only) before bootstrap release opened", changed_file_paths)
                    await self._reconcile_changes(changes, original_apps_config, current_apps_config)
                return

            self.logger.debug("%s changed, app changes detected - %s", changed_file_paths, changes)
            await self._reconcile_changes(changes, original_apps_config, current_apps_config)

    async def refresh_config(self) -> tuple[dict[str, "AppManifest"], dict[str, "AppManifest"]]:
        """Reload the configuration and return (original_apps_config, current_apps_config).

        Both dicts include every manifest regardless of `enabled` status -- not filtered here,
        and not by the exclusive-app filter either, so both configs stay directly comparable.
        `AppChangeDetector.detect_changes()` derives its own enabled-only view internally for
        lifecycle actions, but needs the full picture to also catch a metadata-only change to
        an app that's disabled on both sides (see `ChangeSet.metadata_apps`).
        """
        original_apps_config = {k: deepcopy(v) for k, v in self.registry.manifests.items()}
        try:  # reload() swaps in only a valid config: on failure, config and registry stay as they are
            self.hassette.config.reload()
        except Exception as exc:  # an invalid config on disk (ConfigError) needs no traceback; a bug does
            self.logger.error("Config reload rejected: %s", exc, exc_info=not isinstance(exc, ConfigError))
            return original_apps_config, {k: deepcopy(v) for k, v in original_apps_config.items()}

        self.set_apps_configs(self.hassette.config.apps.manifests)
        # Restore the --app filter before the persist await, so status reads never see it cleared.
        await self.resolve_only_apps()
        await self.persist_manifests()
        current_apps_config = {k: deepcopy(v) for k, v in self.registry.manifests.items()}

        return original_apps_config, current_apps_config

    async def _replay_pre_release_reconciliation_if_needed(self) -> bool:
        """Replay a deferred pre-release reconciliation, if one is queued.

        Returns:
            True if a queued reconciliation was replayed and broadcast a manifest-refetch
            signal via ``_reconcile_changes`` -- callers that send their own unconditional
            "bootstrap finished" broadcast afterward should skip it when this returns True,
            or the same signal goes out twice for one bootstrap pass.
        """
        # Shares _pending_reconciliation state with handle_change_event(), which serializes on
        # this same lock — without it, a file-watcher event arriving as bootstrap replays could
        # race the take/clear of that state.
        async with self._change_event_lock:
            if self._pending_reconciliation is None:
                return False

            original_apps_config, current_apps_config, changed_file_paths = self._take_pre_release_reconciliation()
            if original_apps_config is None or current_apps_config is None:
                return False
            self.logger.debug("Replaying deferred app reconciliation after bootstrap release opens")
            await self.resolve_only_apps()

            changes = self.change_detector.detect_changes(
                original_apps_config, current_apps_config, changed_file_paths, only_apps=self.registry.only_apps
            )

            changes = self._fold_unblocked_apps_into_changes(changes)

            if not changes.has_any_change:
                self.logger.debug("Deferred app reconciliation produced no changes")
                return False

            await self._reconcile_changes(changes, original_apps_config, current_apps_config)
            return True

    async def _reconcile_changes(
        self,
        changes: ChangeSet,
        original_config: dict[str, "AppManifest"],
        current_config: dict[str, "AppManifest"],
    ) -> None:
        """Apply a non-empty ``ChangeSet`` and broadcast a manifest-refetch signal.

        The single place ``handle_change_event()`` and
        ``_replay_pre_release_reconciliation_if_needed()`` route every ``ChangeSet``-driven
        apply-then-broadcast decision through, rather than hand-rolling it at each call site's
        own terminal branch -- a new branch that calls ``apply_changes()``/``send_event()``
        directly instead of through here risks reintroducing the class of gap where one branch
        applies changes (or persists metadata) but forgets to broadcast. Callers must already
        have confirmed ``changes.has_any_change`` before calling. This is distinct from
        ``bootstrap_apps()``'s own unconditional "bootstrap sequence finished" broadcast, which
        isn't driven by a ``ChangeSet`` and stays a direct ``send_event()`` call there.
        """
        if changes.has_changes:
            await self.apply_changes(changes, original_config, current_config)

        await self.hassette.send_event(
            HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED),
        )
