"""AppStartStopMixin — app-level and instance-level start/stop/reload."""

import contextlib
import typing
from collections.abc import AsyncIterator, Awaitable, Callable
from logging import Logger

from hassette.core.app_lifecycle_common import (
    ALREADY_RUNNING_REASON,
    ALREADY_STOPPED_REASON,
    BAD_CONFIGURATION_PREFIX,
    CLASS_LOAD_FAILED_PREFIX,
    CLEARED_FAILURE_REASON,
    FAILED,
    NOT_IN_CONFIG_REASON,
    NOT_STARTED,
    STOPPED,
    ActionOutcomes,
    AppAdmissionMode,
    failure_reason,
)
from hassette.core.app_registry import name_in_current_config
from hassette.exceptions import (
    AppBlockedError,
    AppRemovedError,
    InvalidInheritanceError,
    UndefinedUserConfigError,
)
from hassette.schemas.app_config_shape import configured_instance_names
from hassette.utils.exception_utils import get_short_traceback

if typing.TYPE_CHECKING:
    from hassette import AppConfig, Hassette
    from hassette.app import App
    from hassette.config.classes import AppManifest
    from hassette.core.app_factory import AppFactory
    from hassette.core.app_key_lock import AppKeyLock
    from hassette.core.app_registry import AppRegistry
    from hassette.resources.shutdown_outcome import ShutdownOutcome
    from hassette.schemas.app_outcomes import InstanceOutcome


class AppStartStopMixin:
    """App-level and instance-level start/stop/reload for ``AppLifecycleService``."""

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    hassette: "Hassette"
    logger: Logger
    registry: "AppRegistry"
    factory: "AppFactory"
    _admit_start: Callable[..., Awaitable[None]]
    _get_app_key_lock: Callable[[str], "AppKeyLock"]
    _reconcile_lock: "AppKeyLock"
    _resolve_manifest: Callable[[str], "AppManifest | None"]
    initialize_instances: Callable[..., Awaitable[None]]
    shutdown_instance: "Callable[..., Awaitable[ShutdownOutcome | None]]"
    shutdown_instances: "Callable[..., Awaitable[ShutdownOutcome]]"
    set_app_status: Callable[..., Awaitable[None]]

    async def start_app(
        self,
        app_key: str,
        force_reload: bool = False,
        *,
        admission_mode: AppAdmissionMode = AppAdmissionMode.REJECT_IF_UNRELEASED,
    ) -> "tuple[InstanceOutcome, ...]":
        """Create instances for an app and await their initialization.

        No-ops for any instance that already has a live registry entry (``succeeded``, "already running") —
        calling start on an already-running app does not recreate its instances. While any instance of this
        app_key is live, new instances get its class and ``force_reload`` is ignored (``AppFactory.load_class``),
        so one app key never runs two class versions. Use ``reload_app()`` to stop-then-recreate with a fresh
        class.

        Args:
            app_key: The app key to start
            force_reload: Whether to re-import the app's module if its file changed or its last import failed
            admission_mode: What to do if bootstrap has not released yet: wait for release, or raise
                ``AppBootstrapNotReleasedError``.

        Returns:
            One outcome per configured instance, in display order.

        Raises:
            AppRemovedError: The app has no manifest (disabled, or removed from config).
            AppBlockedError: The app is blocked by the ``--app`` filter.
        """
        self._require_manifest(app_key)

        await self._admit_start(app_key=app_key, admission_mode=admission_mode)

        async with self._creation_hold() as release_creation:
            return await self._start_app_keyed(app_key, force_reload, release_creation)

    @contextlib.asynccontextmanager
    async def _creation_hold(self) -> AsyncIterator[Callable[[], None]]:
        """Hold the reconcile lock while a start or reload creates instances; yield the function that releases it.

        The lock owns the one-module-generation guarantee, which is about which code gets imported, so a path
        holds it only through the class load and instance creation, then calls the yielded function before
        ``on_initialize`` runs. Initializations of different apps then overlap, and a reload-all waits only for
        creations. Releasing twice is a no-op, and leaving the block releases a hold still taken.

        A reload-all's restart set includes every key whose app-key lock is busy, so an app that is still
        initializing when a reload-all gets the lock is waited for and restarted onto the new code
        (``_reload_all_restart_keys``). That is why an app created on the old generation may finish initializing
        after the eviction.
        """
        await self._reconcile_lock.acquire()
        held = True

        def release() -> None:
            nonlocal held
            if held:
                held = False
                self._reconcile_lock.release()

        try:
            yield release
        finally:
            release()

    async def start_app_under_reconcile_lock(
        self, app_key: str, force_reload: bool = False
    ) -> "tuple[InstanceOutcome, ...]":
        """``start_app`` for a caller that already holds the reconcile lock and has passed admission.

        The reconcile lock is not reentrant, so a reconcile's new apps call this instead of ``start_app``. The
        caller keeps the lock through the instances' initialization.

        Raises:
            AppRemovedError: The app has no manifest (disabled, or removed from config).
            AppBlockedError: The app is blocked by the ``--app`` filter.
        """
        return await self._start_app_keyed(app_key, force_reload, None)

    async def _start_app_keyed(
        self, app_key: str, force_reload: bool, release_creation: "Callable[[], None] | None"
    ) -> "tuple[InstanceOutcome, ...]":
        """Take the app-key lock and start the app; ``release_creation`` is called before initialization."""
        async with self._get_app_key_lock(app_key):
            # Re-fetch under the lock: admission (WAIT_FOR_RELEASE awaits AppBootstrapCoordinator's release latch)
            # and the wait for the reconcile lock can both park for a long time, and a reconciliation can remove
            # or replace this app's manifest meanwhile. Acting on the earlier manifest would create instances for
            # an app that no longer exists (or no longer matches current config).
            app_manifest = self._require_manifest(app_key)
            outcomes = self._outcomes_for(app_key, configured_instance_names(app_manifest.app_config))
            try:
                await self._start_app_unlocked(
                    app_key, app_manifest, force_reload, outcomes=outcomes, release_creation=release_creation
                )
            except AppBlockedError:
                raise
            except Exception as exc:
                self.logger.error("Failed to start app %s:\n%s", app_key, get_short_traceback())
                return outcomes.finish(failure_reason(exc))
            return outcomes.finish()

    def _require_manifest(self, app_key: str, outcomes: "tuple[InstanceOutcome, ...]" = ()) -> "AppManifest":
        """Return ``app_key``'s manifest, or raise ``AppRemovedError`` carrying ``outcomes`` when it is gone."""
        app_manifest = self._resolve_manifest(app_key)
        if app_manifest is None:
            raise AppRemovedError(f"App {app_key!r} is not configured", outcomes=outcomes)
        return app_manifest

    def _outcomes_for(self, app_key: str, names: "typing.Iterable[str]") -> ActionOutcomes:
        """A new request's outcomes, targeting ``names`` of ``app_key``."""
        return ActionOutcomes(self._targets(app_key, names))

    def _targets(self, app_key: str, names: "typing.Iterable[str]") -> list[str]:
        """``names`` of ``app_key`` in display order, as ``ActionOutcomes`` targets them; unknown names sort last."""
        order = {name: position for position, name in enumerate(self.registry.display_names(app_key))}
        return sorted(names, key=lambda name: (order.get(name, len(order)), name))

    async def _start_app_unlocked(
        self,
        app_key: str,
        app_manifest: "AppManifest",
        force_reload: bool,
        *,
        outcomes: ActionOutcomes,
        release_creation: "Callable[[], None] | None" = None,
    ) -> None:
        """Create instances for an app and await their initialization, recording each configured instance's outcome.

        Caller must hold ``self._get_app_key_lock(app_key)``, and ``outcomes`` must target every
        configured name of ``app_manifest``. Extracted from ``start_app`` so
        ``reload_app`` can acquire the app-key lock once and call both the stop and start bodies
        without deadlocking on the non-reentrant ``asyncio.Lock`` (calling the public,
        lock-acquiring `start_app`/`stop_app` from inside an already-held lock would hang).

        ``release_creation``, when given, releases the reconcile lock once the instances are created and before
        they initialize (``_creation_hold``). A caller that holds the reconcile lock for longer passes none.
        """
        if self.registry.is_blocked(app_key):
            # A blocked app's manifest still exists and still reports a configured instance
            # count, so it stays addressable by every check above this one — this is the only
            # thing standing between a manual start/reload and bypassing the exclusive-app
            # filter that blocked it in the first place. Raises so the web route and CLI surface an
            # actionable rejection instead of reporting success for a request nothing acted on;
            # start_app() and reload_app() re-raise it past their catch-all. It carries the outcomes
            # of a reload's stop half, which really ran.
            raise AppBlockedError(f"App {app_key!r} is blocked by the --app filter", outcomes=outcomes.snapshot())

        # The config can change while a reload's stop half runs, so its create half may find more names.
        configured_names = configured_instance_names(app_manifest.app_config)
        outcomes.add_targets(self._targets(app_key, configured_names))

        # A prior config can leave failed entries under names the *current* config no
        # longer has — e.g. an autostart=false app that wasn't auto-reconciled on the config
        # change (see should_auto_reconcile) and is now being started manually. Prune those
        # before create_instances() runs (not inside it), so pruning applies uniformly whether
        # or not class-loading itself fails. Each removal is a STOPPED write, which sends its own event.
        # A no-op on the reload_app() path: _stop_app_unlocked() already removed every unflagged failed
        # entry for app_key before this runs. This only ever does real work for a standalone start_app() call.
        for name in self.registry.stale_failed_names(app_key, configured_names):
            await self.set_app_status(app_key, name, STOPPED)
        # A capture pair under a name that left the config would otherwise sit unseen until a restart (spec 148 D8).
        self.registry.prune_stale_debug_capture(app_key, configured_names)

        try:
            self.logger.debug("Creating instances for app %s", app_key)
            results = self.factory.create_instances(app_key, app_manifest, force_reload=force_reload, outcomes=outcomes)
        except (UndefinedUserConfigError, InvalidInheritanceError) as exc:
            self.logger.error(
                "Failed to load app '%s' due to bad configuration - check previous logs for details", app_key
            )
            outcomes.fail_undecided(f"{BAD_CONFIGURATION_PREFIX}{failure_reason(exc)}")
            return
        except Exception as exc:
            self.logger.error("Failed to load app class for '%s':\n%s", app_key, get_short_traceback())
            outcomes.fail_undecided(f"{CLASS_LOAD_FAILED_PREFIX}{failure_reason(exc)}")
            return

        created_names = await self._record_created(app_key, results, outcomes=outcomes)

        # Pass all running instances so reconciliation sees every live listener/job ID.
        # only_names restricts which instances actually run on_initialize() — pre-existing
        # ones are skipped but still contribute to the reconciliation's live-ID set, preventing
        # their telemetry rows from being retired.
        instances = self.registry.get_live_apps(app_key)
        if release_creation is not None:
            release_creation()
        if instances:
            await self.initialize_instances(
                app_key, instances, app_manifest, only_names=created_names, outcomes=outcomes
            )

    async def _record_created(
        self, app_key: str, results: "dict[str, App[AppConfig] | Exception]", *, outcomes: ActionOutcomes
    ) -> set[str]:
        """Write each factory result's status: NOT_STARTED registers a new ``App``, FAILED records its exception.

        A name flagged needs-restart since the factory checked is refused, and its ``App`` is never registered
        or initialized: the registry would drop the write, leaving the ``App`` to run unregistered. Process
        exit flags names without the app-key lock, and each write here awaits its event send, so a later name
        can be flagged while an earlier one's event goes out. The check sits right before the write, with no
        ``await`` between it and ``registry.set_status``.

        Debug capture can change during those sends too, and ``AppHandler.set_debug_capture`` reaches only
        registered instances, so each ``App`` takes the registry's current capture flag right before its write.

        Returns:
            The names whose new ``App`` was registered, the ones to initialize.
        """
        registered: set[str] = set()
        for name, result in results.items():
            if isinstance(result, Exception):
                await self.set_app_status(app_key, name, FAILED, error=result)
            elif (refusal := self.registry.refusal_reason(app_key, name)) is not None:
                outcomes.refused(name, refusal)
            else:
                if result.debug_capture != (captured := self.registry.is_debug_captured(app_key, name)):
                    result.set_debug_capture(captured)
                await self.set_app_status(app_key, name, NOT_STARTED, app=result)
                registered.add(name)
        return registered

    async def stop_app(self, app_key: str) -> "tuple[InstanceOutcome, ...]":
        """Stop and remove all instances for a given app key.

        Args:
            app_key: The app key to stop

        Returns:
            One outcome per targeted instance, in display order: every configured name, plus any tracked
            name outside the config. A name flagged needs-restart is ``refused`` (spec 140 D3); one with
            nothing to stop is ``succeeded``, "already stopped".
        """
        async with self._get_app_key_lock(app_key):
            outcomes = self._outcomes_for(app_key, self._stop_targets(app_key))
            await self._stop_app_unlocked(app_key, outcomes=outcomes)
            self._prune_stopped_debug_capture(app_key)
            return outcomes.finish()

    def _prune_stopped_debug_capture(self, app_key: str) -> None:
        """Drop capture pairs whose name is neither configured nor running, such as a stopped orphan's (spec 148 D8).

        No route or status read could reach such a pair. Called by the public stops only: a reload's stop is
        followed by a start, which prunes the same way.
        """
        self.registry.prune_stale_debug_capture(app_key, self.registry.configured_names(app_key))

    def _stop_targets(self, app_key: str) -> set[str]:
        """A whole-app stop's targets: every configured name, plus any tracked name outside the config."""
        return set(self.registry.display_names(app_key))

    async def _stop_app_unlocked(self, app_key: str, *, outcomes: ActionOutcomes) -> None:
        """Shut down all instances for a given app key, recording each target's outcome.

        Caller must hold ``self._get_app_key_lock(app_key)``. Extracted from ``stop_app`` so
        ``reload_app`` can acquire the app-key lock once and call both the stop and start bodies
        without deadlocking on the non-reentrant ``asyncio.Lock``.

        Only an app key with no targets is "not found".

        Running instances stay registered through their teardown: ``shutdown_instance`` writes STOPPED
        for each one once its teardown has finished, so readers never see a STOPPED placeholder while
        ``on_shutdown`` still runs. Names holding only an unflagged failure entry have no
        teardown; each is discarded up front with a STOPPED write, so the WS status cache doesn't keep a stale
        FAILED for it. A flagged name keeps its entry and is refused.
        """
        if not outcomes.names:
            self.logger.warning("Cannot stop app %s, not found", app_key)
            return
        self._record_untracked_stops(app_key, outcomes.names, outcomes=outcomes)
        try:
            instances = self.registry.get_live_apps(app_key)
            await self._discard_failed_instances(
                app_key, self.registry.tracked_names(app_key) - set(instances), outcomes=outcomes
            )
            if instances:
                await self.shutdown_instances(list(instances.values()), outcomes=outcomes)
        except Exception as exc:
            self.logger.error("Failed to stop app %s:\n%s", app_key, get_short_traceback())
            outcomes.fail_undecided(failure_reason(exc))
        self._refuse_flagged_stops(app_key, outcomes.names, outcomes=outcomes)

    def _record_untracked_stops(self, app_key: str, names: "typing.Iterable[str]", *, outcomes: ActionOutcomes) -> None:
        """Record each of ``names`` the registry doesn't track as ``succeeded``, "already stopped" (spec 140 D1).

        Decided when the stop picks its targets, so a target its teardown never recorded fails at ``finish``
        instead of passing as stopped.
        """
        tracked = self.registry.tracked_names(app_key)
        for name in names:
            if name not in tracked:
                outcomes.succeeded(name, ALREADY_STOPPED_REASON)

    def _refuse_flagged_stops(self, app_key: str, names: "typing.Iterable[str]", *, outcomes: ActionOutcomes) -> None:
        """Record each of ``names`` flagged needs-restart as ``refused``, over whatever its teardown recorded.

        A flagged instance's work may still be running, so a stop never reports it stopped (spec 140 D3). One this
        stop flagged keeps its failure, since ``ActionOutcomes`` never replaces a newly flagged outcome. Scoped to
        the caller's names: concurrent per-instance stops can share one collector.
        """
        for name in names:
            if (refusal := self.registry.refusal_reason(app_key, name)) is not None:
                outcomes.refused(name, refusal)

    async def _discard_failed_instances(self, app_key: str, names: set[str], *, outcomes: ActionOutcomes) -> None:
        """Write STOPPED for each unflagged failure entry under ``names``, and record each as cleared.

        A flagged entry is left alone: only ``AppRegistry.clear_all`` removes one, and the stop refuses it
        (``_refuse_flagged_stops``).
        """
        entries = self.registry.get_instances(app_key)
        # Walked in display order, not set order, so the STOPPED events go out in the order the UI lists them.
        for name in self.registry.display_names(app_key):
            entry = entries.get(name)
            if name not in names or entry is None or entry.holds_app or entry.needs_restart is not None:
                continue
            await self.set_app_status(app_key, name, STOPPED)
            outcomes.succeeded(name, CLEARED_FAILURE_REASON)

    async def reload_app(
        self,
        app_key: str,
        force_reload: bool = False,
        *,
        admission_mode: AppAdmissionMode = AppAdmissionMode.REJECT_IF_UNRELEASED,
    ) -> "tuple[InstanceOutcome, ...]":
        """Stop and reinitialize a single app by key (based on current config).

        Each instance's outcome is its create half's, except that a stop half which flagged the instance
        needs-restart stands (spec 140 D6).

        Args:
            app_key: The app key to reload
            force_reload: Whether to re-import the app's module if its file changed or its last import failed
            admission_mode: What to do if bootstrap has not released yet: wait for release, or raise
                ``AppBootstrapNotReleasedError``.

        Returns:
            One outcome per targeted instance, in display order: every configured name, plus any tracked
            name outside the config, which is only stopped.

        Raises:
            AppRemovedError: The app's manifest was gone after the stop half; carries the stop half's outcomes.
            AppBlockedError: The app is blocked by the ``--app`` filter; carries the stop half's outcomes.
        """
        self.logger.debug("Reloading app %s", app_key)
        await self._admit_start(app_key=app_key, admission_mode=admission_mode)
        # Acquire the reconcile lock, then the app-key lock once, and call the unlocked stop/start bodies directly —
        # calling the public stop_app()/start_app() here (each of which also acquires this
        # lock) would deadlock on the non-reentrant asyncio.Lock. The stop half takes no part in the module
        # generation, but the lock order (reconcile, then key) means it runs under the reconcile lock the create
        # half needs; the lock is released before the instances initialize.
        async with self._creation_hold() as release_creation, self._get_app_key_lock(app_key):
            outcomes = self._outcomes_for(app_key, self._stop_targets(app_key))
            try:
                await self._stop_app_unlocked(app_key, outcomes=outcomes)

                app_manifest = self._require_manifest(app_key, outcomes.snapshot())
                outcomes.begin_create_half(configured_instance_names(app_manifest.app_config))
                await self._start_app_unlocked(
                    app_key, app_manifest, force_reload, outcomes=outcomes, release_creation=release_creation
                )
            except (AppBlockedError, AppRemovedError):
                # The stop above already ran — a blocked-but-running instance (e.g. left over
                # from before this guard existed, or from an --app filter change that never
                # auto-stops already-running apps) is still cleaned up. Only the restart is
                # refused, and the caller must see that refusal rather than a lying "reloaded".
                raise
            except Exception as exc:
                self.logger.error("Failed to reload app %s:\n%s", app_key, get_short_traceback())
                return outcomes.finish(failure_reason(exc))
            return outcomes.finish()

    def _instance_in_config(self, app_key: str, instance_name: str, app_manifest: "AppManifest") -> bool:
        """Check ``instance_name`` against the current manifest's configured names.

        Shared by ``reload_instance``, ``start_instance`` and a config change's per-instance restarts.
        Each re-validates the name after acquiring the per-app-key lock, mirroring
        ``start_app()``'s post-lock re-fetch pattern, since the manifest (and therefore the
        configured names) can change while a caller was parked in ``_admit_start()``.
        ``stop_instance`` doesn't use it: an unconfigured name it doesn't track has nothing to
        stop, and one it tracks is an orphan that must stay stoppable.
        """
        if name_in_current_config(instance_name, app_manifest):
            return True
        self.logger.debug("Instance %s of app %s is not in its config — skipping", instance_name, app_key)
        return False

    async def _create_instance_unlocked(
        self,
        app_key: str,
        instance_name: str,
        app_manifest: "AppManifest",
        force_reload: bool = False,
        *,
        outcomes: ActionOutcomes,
        release_creation: "Callable[[], None] | None" = None,
    ) -> None:
        """Load the class, create, and initialize the instance ``instance_name``, recording its outcome.

        Caller must hold ``self._get_app_key_lock(app_key)`` and have already validated that
        the current manifest configures ``instance_name``. Shared by
        ``_reload_instance_unlocked`` (after stopping the old instance) and ``start_instance``
        (nothing to stop first).

        Also the authoritative guard against starting an instance of a blocked app: a blocked
        app's manifest still exists and still configures its instances, so a
        not-yet-tracked instance still gets a synthetic ``STOPPED`` placeholder in
        ``build_manifest_info()`` and stays addressable by configured-name and already-running
        checks alone. Without this check, the web UI's per-instance Start button (and the CLI's
        ``app start --instance``) could start an instance the exclusive-app filter excluded.

        The blocked check raises (rather than a silent no-op) so the web route and CLI surface an
        actionable rejection instead of reporting success for a request nothing acted on — see
        ``_start_app_unlocked``'s matching guard for the same reasoning. ``start_instance()``
        and ``_reload_instance_unlocked()``'s caller (``reload_instance()``) both special-case
        this exception to re-raise past their otherwise-swallowing try/except.

        An instance flagged as needing a hassette restart is the exception: it is recorded as refused and
        returns without raising or logging (see the check below for why).

        ``release_creation``, when given, releases the reconcile lock once the instance is created and before it
        initializes (``_creation_hold``).
        """
        if self.registry.is_blocked(app_key):
            raise AppBlockedError(f"App {app_key!r} is blocked by the --app filter", outcomes=outcomes.snapshot())

        # The old instance under a flagged name may still be running work, so no replacement is created over
        # it. Checked before load_class(), so a refused instance never re-imports the module or records a
        # class-load failure over its flag. Recorded rather than raised or logged: an HTTP request reports it
        # in its response, and a caller with no response logs it once (log_refusals).
        if (refusal := self.registry.refusal_reason(app_key, instance_name)) is not None:
            outcomes.refused(instance_name, refusal)
            return

        app_class = self.factory.load_class(app_key, app_manifest, force_reload)
        if app_class is None:
            load_error = self.factory.get_load_error(app_manifest)
            outcomes.failed(instance_name, f"{CLASS_LOAD_FAILED_PREFIX}{failure_reason(load_error)}")
            await self.set_app_status(app_key, instance_name, FAILED, error=load_error)
            return

        created = self.factory.create_single_instance(
            app_key, app_manifest, instance_name, app_class, outcomes=outcomes
        )
        registered = await self._record_created(app_key, {instance_name: created}, outcomes=outcomes)
        if isinstance(created, Exception) or instance_name not in registered:
            return

        if release_creation is not None:
            release_creation()

        # initialize_instances() settles its own init failures (shutdown_instance with a cause) and
        # doesn't raise them, and nothing before inst.initialize() raises (the STARTING write logs a failed
        # send instead), so an exception here comes from post-ready reconciliation: the app initialized,
        # and its shutdown hooks may run.
        try:
            await self.initialize_instances(
                app_key, {instance_name: created}, app_manifest, instance_name=instance_name, outcomes=outcomes
            )
        except Exception as exc:
            phantom = self.registry.get(app_key, instance_name)
            if phantom is not None:
                # Still registered: it goes through shutdown, under the entry deadline, and is flagged
                # if its work may still be running.
                await self.shutdown_instance(phantom, cause=exc, outcomes=outcomes)
            else:
                failure = Exception(f"Post-registration failure for {app_key}[{instance_name}]")
                outcomes.failed(instance_name, str(failure))
                await self.set_app_status(app_key, instance_name, FAILED, error=failure)
            raise

    async def _stop_instance_unlocked(self, app_key: str, instance_name: str, *, outcomes: ActionOutcomes) -> None:
        """Shut down the instance ``instance_name``, if one exists, and record its outcome.

        Caller must hold ``self._get_app_key_lock(app_key)``. Scoped to the target instance only,
        mirroring ``_stop_app_unlocked`` but for one instance instead of the whole app key — so
        restarting one instance never emits a STOPPED event for an unrelated sibling's failed
        entry. A running instance stays registered until ``shutdown_instance`` writes STOPPED for it
        after its teardown; a name holding only a failure entry is discarded up front.

        Wraps its body in try/except, mirroring ``_stop_app_unlocked`` — this keeps the
        unguarded public ``stop_instance()`` (and ``_reload_instance_unlocked``, which calls
        this before creating the replacement) from letting a shutdown failure escape uncaught.
        """
        self._record_untracked_stops(app_key, [instance_name], outcomes=outcomes)
        try:
            inst = self.registry.get(app_key, instance_name)
            if inst is None:
                await self._discard_failed_instances(app_key, {instance_name}, outcomes=outcomes)
            else:
                await self.shutdown_instances([inst], outcomes=outcomes)
        except Exception as exc:
            self.logger.error(
                "Failed to stop instance %s of app %s:\n%s", instance_name, app_key, get_short_traceback()
            )
            outcomes.fail_undecided(failure_reason(exc), [instance_name])
        self._refuse_flagged_stops(app_key, [instance_name], outcomes=outcomes)

    async def reload_instance(
        self,
        app_key: str,
        instance_name: str,
        force_reload: bool = False,
        *,
        admission_mode: AppAdmissionMode = AppAdmissionMode.REJECT_IF_UNRELEASED,
    ) -> "tuple[InstanceOutcome, ...]":
        """Stop and reinitialize a single instance of an app by key and name (current config).

        Its outcome is the create half's, except that a stop half which flagged the instance needs-restart
        stands (spec 140 D6).

        Args:
            app_key: The app key
            instance_name: The name of the instance to reload
            force_reload: Whether to re-import the app's module if its file changed or its last import failed
            admission_mode: What to do if bootstrap has not released yet: wait for release, or raise
                ``AppBootstrapNotReleasedError``.

        Returns:
            The instance's outcome, as a one-item tuple.

        Raises:
            AppRemovedError: The app has no manifest once the lock is held.
            AppBlockedError: The app is blocked by the ``--app`` filter; carries the stop half's outcome.
        """
        self.logger.debug("Reloading instance %s of app %s", instance_name, app_key)
        await self._admit_start(app_key=app_key, admission_mode=admission_mode)
        async with self._creation_hold() as release_creation, self._get_app_key_lock(app_key):
            outcomes = self._outcomes_for(app_key, [instance_name])
            try:
                await self._reload_instance_unlocked(
                    app_key, instance_name, force_reload, outcomes=outcomes, release_creation=release_creation
                )
            except (AppBlockedError, AppRemovedError):
                # The stop half of the reload may already have run (see _reload_instance_unlocked) — only
                # the restart is refused, and the caller must see that refusal rather than a
                # lying "reloaded". Mirrors reload_app()'s identical special-casing.
                raise
            except Exception as exc:
                self.logger.error(
                    "Failed to reload instance %s of app %s:\n%s", instance_name, app_key, get_short_traceback()
                )
                return outcomes.finish(failure_reason(exc))
            return outcomes.finish()

    async def _reload_instance_unlocked(
        self,
        app_key: str,
        instance_name: str,
        force_reload: bool = False,
        *,
        outcomes: ActionOutcomes,
        release_creation: "Callable[[], None] | None" = None,
    ) -> None:
        """Stop and reinitialize a single instance, recording its outcome.

        Caller must hold ``self._get_app_key_lock(app_key)``; ``reload_instance`` takes it.
        ``release_creation`` is passed to ``_create_instance_unlocked``.
        """
        app_manifest = self._require_manifest(app_key)

        if not self._instance_in_config(app_key, instance_name, app_manifest):
            outcomes.failed(instance_name, NOT_IN_CONFIG_REASON)
            return

        await self._stop_instance_unlocked(app_key, instance_name, outcomes=outcomes)
        outcomes.begin_create_half([instance_name])
        await self._create_instance_unlocked(
            app_key, instance_name, app_manifest, force_reload, outcomes=outcomes, release_creation=release_creation
        )

    async def stop_instance(self, app_key: str, instance_name: str) -> "tuple[InstanceOutcome, ...]":
        """Stop and remove a single instance for a given app key and name.

        No admission check — matches the existing ``stop_app`` convention, which works before
        bootstrap release too. No config check either: a still-tracked instance whose name left the
        config while it was still running stays stoppable, and an untracked name has nothing to stop.

        Args:
            app_key: The app key
            instance_name: The name of the instance to stop

        Returns:
            The instance's outcome, as a one-item tuple: ``refused`` when it is flagged needs-restart
            (spec 140 D3), ``succeeded`` "already stopped" when nothing was there to stop.
        """
        async with self._get_app_key_lock(app_key):
            outcomes = self._outcomes_for(app_key, [instance_name])
            await self._stop_instance_unlocked(app_key, instance_name, outcomes=outcomes)
            self._prune_stopped_debug_capture(app_key)
            return outcomes.finish()

    async def start_instance(
        self,
        app_key: str,
        instance_name: str,
        *,
        admission_mode: AppAdmissionMode = AppAdmissionMode.REJECT_IF_UNRELEASED,
    ) -> "tuple[InstanceOutcome, ...]":
        """Create and initialize a single instance for a given app key and name.

        No-ops (``succeeded``, "already running") if the target instance is already running — unlike
        ``reload_instance``, this does not stop-then-recreate. Starting over a live instance without
        stopping it first would overwrite the registry entry (a NOT_STARTED registration replaces any prior entry
        under that name) while leaving the original instance's listeners, scheduler jobs, and tasks running but
        unreachable by later stop/shutdown calls. Callers that want a fresh instance should use
        ``reload_instance`` instead.

        Args:
            app_key: The app key
            instance_name: The name of the instance to start
            admission_mode: What to do if bootstrap has not released yet: wait for release, or raise
                ``AppBootstrapNotReleasedError``.

        Returns:
            The instance's outcome, as a one-item tuple.

        Raises:
            AppRemovedError: The app has no manifest (disabled, or removed from config).
            AppBlockedError: The app is blocked by the ``--app`` filter.
        """
        self._require_manifest(app_key)

        await self._admit_start(app_key=app_key, admission_mode=admission_mode)

        async with self._creation_hold() as release_creation, self._get_app_key_lock(app_key):
            # Re-fetch under the lock — mirrors start_app()'s stale-manifest race guard.
            app_manifest = self._require_manifest(app_key)
            outcomes = self._outcomes_for(app_key, [instance_name])
            try:
                if not self._instance_in_config(app_key, instance_name, app_manifest):
                    outcomes.failed(instance_name, NOT_IN_CONFIG_REASON)
                elif self.registry.get(app_key, instance_name) is not None:
                    self.logger.debug(
                        "Instance %s of app %s is already running — skipping start", instance_name, app_key
                    )
                    outcomes.succeeded(instance_name, ALREADY_RUNNING_REASON)
                else:
                    await self._create_instance_unlocked(
                        app_key, instance_name, app_manifest, outcomes=outcomes, release_creation=release_creation
                    )
            except AppBlockedError:
                raise
            except Exception as exc:
                self.logger.error(
                    "Failed to start instance %s of app %s:\n%s", instance_name, app_key, get_short_traceback()
                )
                return outcomes.finish(failure_reason(exc))
            return outcomes.finish()
