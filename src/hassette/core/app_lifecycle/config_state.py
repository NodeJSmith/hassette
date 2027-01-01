"""AppConfigStateMixin — manifest persistence, config installation, and the ``--app`` exclusive filter."""

import asyncio
import typing
from copy import deepcopy
from logging import Logger

import anyio

from hassette.core.app_lifecycle.common import MANIFEST_UPSERT_TIMEOUT_SECONDS
from hassette.core.database.queries.lifecycle_rows import record_block_change
from hassette.types.enums import BlockReason

if typing.TYPE_CHECKING:
    from hassette_wire import TimelineBlockStatus

    from hassette import Hassette
    from hassette.config.classes import AppManifest
    from hassette.core.app_lifecycle.registry import AppRegistry


class AppConfigStateMixin:
    """Manifest persistence, config installation, and the ``--app`` exclusive filter for ``AppLifecycleService``."""

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    hassette: "Hassette"
    logger: Logger
    registry: "AppRegistry"
    _announced_only_apps: tuple[set[str], set[str]] | None

    async def persist_manifests(self) -> None:
        """Upsert all current manifests into the ``app_manifests`` DB table concurrently.

        Called before the first pass (``run_passes()``) and by each refresh (``refresh_config()``), before any
        app starts. Manifests are upserted concurrently via
        ``asyncio.gather(return_exceptions=True)`` — a sequential loop here would serialize up to
        ``N * MANIFEST_UPSERT_TIMEOUT_SECONDS`` onto every boot and hot-reload if the DB is merely slow
        rather than down. Each upsert still has its own
        ``anyio.fail_after()`` timeout and try/except (see ``persist_manifest()``), so one app's
        failure never affects another's, and a failed write is self-correcting on the next
        successful write. This must never block app startup or a config reload.
        """
        manifests = self.registry.manifests
        self.logger.debug("Persisting %d manifest(s) to the app_manifests table", len(manifests))
        await asyncio.gather(
            *(self.persist_manifest(app_key, manifest) for app_key, manifest in manifests.items()),
            return_exceptions=True,
        )
        self.logger.debug("Finished persisting manifests")

    async def persist_manifest(self, app_key: str, manifest: "AppManifest") -> None:
        """Upsert a single manifest, isolating its own timeout and failure from the batch.

        Never raises — a timeout or a genuine write failure is logged and swallowed so that
        one app's persistence problem can't affect any other app's, whether called from the
        ``persist_manifests()`` batch or directly for a single app.
        """
        try:
            with anyio.fail_after(MANIFEST_UPSERT_TIMEOUT_SECONDS):
                await self.hassette.command_executor.upsert_app_manifest(manifest)
        except TimeoutError:
            # This timeout only cancels our wait on `DatabaseService`'s write queue — the
            # single-writer worker task isn't inside this scope, so the write may still land
            # moments after we give up on it. Unlike a genuine write failure, "timed out"
            # doesn't mean the write didn't happen.
            self.logger.warning(
                "Timed out waiting for manifest persist for app '%s' — write may still complete "
                "in the background; dashboard metadata may be stale until the next successful write",
                app_key,
            )
        except Exception:
            self.logger.warning(
                "Failed to persist manifest for app '%s' — dashboard metadata may be stale "
                "until the next successful write",
                app_key,
                exc_info=True,
            )

    def set_apps_configs(self, apps_config: dict[str, "AppManifest"]) -> None:
        """Install a deep copy of the app manifests and clear the ``--app`` filter.

        Callers must run ``resolve_only_apps()`` afterwards; until then no filter applies.

        Args:
            apps_config: The new manifests, keyed by app key.
        """
        self.logger.debug("Setting apps configuration")
        self.registry.set_manifests(deepcopy(apps_config))
        self.registry.set_only_apps(())

        self.logger.debug(
            "Found %d apps in configuration: %s", len(self.registry.manifests), list(self.registry.manifests.keys())
        )

    def resolve_only_apps(self) -> None:
        """Apply the exclusive-app filter, ``only_apps`` in the config or ``--app``, if given."""
        requested = set(self.hassette.config.only_apps)
        if not requested:
            return

        # Deliberately `requested`, not `known` — narrowing to `known` would turn an all-typo
        # request into an empty filter, which means "no filter" and starts every app.
        self.registry.set_only_apps(requested)

        known = requested & set(self.registry.enabled_manifests)
        # Every refresh re-applies the filter, so it is announced only when it reads differently.
        if self._announced_only_apps == (requested, known):
            return
        self._announced_only_apps = (requested, known)
        unknown = requested - known
        if unknown:
            self.logger.error(
                "No enabled app matches --app key(s) %s; enabled apps are: %s",
                ", ".join(sorted(unknown)),
                ", ".join(sorted(self.registry.enabled_manifests)) or "(none)",
            )
        if known:
            self.logger.warning("Running only %s, skipping all other apps", ", ".join(sorted(known)))

    def reconcile_blocked_apps(self) -> None:
        """Synchronize blocked state with the current exclusive-app filter, recording each change.

        Writes a ``lifecycle_events`` row per change: ``blocked`` for a newly blocked app, ``unblocked`` for an app
        that left the blocked set and is still enabled, and ``removed`` for one that left it because it left the
        enabled config. The prior set is empty at bootstrap, so each blocked app gets a ``blocked`` row per session.
        """
        previously_blocked = self.registry.unblock_apps(BlockReason.ONLY_APP)
        enabled_manifests = self.registry.enabled_manifests

        currently_blocked: set[str] = set()
        if self.registry.only_apps:
            for app_key in enabled_manifests:
                if app_key not in self.registry.only_apps:
                    self.registry.block_app(app_key, BlockReason.ONLY_APP)
                    currently_blocked.add(app_key)

        no_longer_blocked = previously_blocked - currently_blocked
        for app_key in sorted(currently_blocked - previously_blocked):
            record_block_change(self.hassette, app_key, "blocked", BlockReason.ONLY_APP)
        for app_key in sorted(no_longer_blocked):
            status: TimelineBlockStatus = "unblocked" if app_key in enabled_manifests else "removed"
            record_block_change(self.hassette, app_key, status, BlockReason.ONLY_APP)
