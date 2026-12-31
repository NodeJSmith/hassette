"""AppChangeReconcilerMixin — the pass that makes the running apps match what should be running."""

import asyncio
import typing
from collections.abc import Awaitable, Callable, Collection, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path

import hassette.event_handling.accessors as A
from hassette.app.config_sources import env_snapshot
from hassette.app.loader import APP_CODE, CodeChange, cached_class, forget_failed_import
from hassette.config.state import describe_rejection
from hassette.core.app_lifecycle.common import (
    ALREADY_RUNNING_REASON,
    ALREADY_STOPPED_REASON,
    DISABLED_REASON,
    LEFT_STOPPED_REASON,
    NEWER_CODE_NOTE,
    NOT_IN_CONFIG_REASON,
    NOT_RUNNING_REASON,
    REJECTED_CONFIG_NOTE,
    UNREAD_CONFIG_NOTE,
    ActionOutcomes,
    log_refusals,
)
from hassette.core.app_lifecycle.desired_state import EnvValues, InstanceInputs, Intent, IntentRecord
from hassette.core.app_lifecycle.instances import gather_all
from hassette.core.app_lifecycle.pass_queue import Action, ActionRequest, PassQueue, PassWork, fail_future
from hassette.events.hassette import HassetteSimpleEvent
from hassette.exceptions import (
    AppActionsClosedError,
    AppBlockedError,
    AppRemovedError,
    ConfigError,
    ReloadConfigInvalidError,
)
from hassette.schemas.app_config_shape import configs_by_name
from hassette.schemas.app_outcomes import AppReload, OutcomeResult
from hassette.types import Topic
from hassette.utils.service_utils import cancel_and_drain

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.app.import_graph import SourceFiles
    from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
    from hassette.core.app_lifecycle.registry import AppRegistry, InstanceEntry
    from hassette.task_bucket import TaskBucket


MAX_LOGGED_FILES = 5
"""How many changed files a log line names before it only counts the rest."""


def eligible_apps(registry: "AppRegistry") -> set[str]:
    """The apps the config enables and the ``--app`` filter lets through."""
    return {app_key for app_key in registry.enabled_manifests if not registry.is_blocked(app_key)}


@dataclass(frozen=True)
class ConfigRefresh:
    """What re-reading the config changed."""

    differs: bool
    """Whether any manifest differs from before, so a dashboard showing them is out of date."""
    departed: frozenset[str]
    """Apps the edit removed, disabled, or put outside the ``--app`` filter."""


@dataclass
class AppPlan:
    """One app's part of a pass: what to stop, what to create, and what happened to each instance."""

    app_key: str
    outcomes: ActionOutcomes
    inputs: dict[str, InstanceInputs]
    """The current inputs of each configured instance."""
    env_values: Mapping[str, EnvValues | None] = field(repr=False)
    """What the environment gives each instance's settings now. Empty when this pass doesn't refresh, or the app's class
    isn't loaded: nothing is compared then. Kept out of repr: the values can be secrets."""
    request: ActionRequest | None = None
    stop: list[str] = field(default_factory=list)
    create: list[str] = field(default_factory=list)
    """Instances to create once every stop in the pass has finished. A name in both lists is a restart."""

    @property
    def changes_anything(self) -> bool:
        """Whether the pass stops or creates any of the app's instances."""
        return bool(self.stop or self.create)

    @property
    def action(self) -> Action:
        """What the pass did to the app as a whole; meaningful only for a plan that acted or refused.

        Stopping some instances and creating others counts as a reload, and so does only refusing a restart.
        """
        if bool(self.stop) == bool(self.create):
            return Action.RELOAD
        return Action.START if self.create else Action.STOP

    def is_out_of_date(self, name: str, entry: "InstanceEntry") -> bool:
        """Whether a wanted instance was built from something other than what it should be built from now.

        Environment values that can no longer be read count as a change, so the restart fails and shows the error.
        """
        env_changed = name in self.env_values and self.env_values[name] != entry.env_values
        return entry.inputs != self.inputs[name] or env_changed

    def is_requested(self, name: str) -> bool:
        """Whether a request in this pass targets the instance ``name``."""
        return self.request is not None and self.request.covers(name)


class AppChangeReconcilerMixin:
    """The app pass and the task that runs it, for ``AppLifecycleService``.

    A pass works out which instances should run and on what inputs, compares that with what is tracked, then stops,
    swaps changed code and starts whatever differs. Repeating one is safe, and one that was missed is made up by the
    next. Passes run one at a time, and each ends when every app it started has finished starting or failed, so nothing
    ever acts on a half-started app.
    """

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    hassette: "Hassette"
    logger: Logger
    registry: "AppRegistry"
    task_bucket: "TaskBucket"
    bootstrap_coordinator: "AppBootstrapCoordinator"
    queue: PassQueue
    _bootstrapped: asyncio.Event
    _stop_names: Callable[..., Coroutine[typing.Any, typing.Any, None]]
    _start_names: Callable[..., Coroutine[typing.Any, typing.Any, None]]
    persist_manifests: Callable[[], Awaitable[None]]
    set_apps_configs: Callable[..., None]
    resolve_only_apps: Callable[[], None]
    reconcile_blocked_apps: Callable[[], None]

    async def run_passes(self) -> None:
        """Run passes until cancelled. ``AppHandler``'s serve task is this, and nothing else runs a pass.

        Passes run before bootstrap is released too, but start nothing. The first one after the release is the
        bootstrap pass, and it always refreshes. If it raises, so does this, which ends the process; a later
        pass that raises fails only the requests it was serving.
        """
        APP_CODE.track(self.hassette.config)
        self.queue.open()
        release_watch = self.task_bucket.spawn(self._wake_at_release(), name="app_lifecycle:wake_at_release")
        try:
            await self._apply_manifests()
            while True:
                await self.queue.wake.wait()
                bootstrap = self.bootstrap_coordinator.is_released() and not self._bootstrapped.is_set()
                work = self.queue.take()
                await self._run_and_report(work, bootstrap=bootstrap)
        finally:
            self.queue.close()
            await cancel_and_drain(release_watch)

    async def _wake_at_release(self) -> None:
        await self.bootstrap_coordinator.wait_released()
        self.queue.wake.set()

    async def _run_and_report(self, work: PassWork, *, bootstrap: bool) -> None:
        """Run one pass, making sure every caller it serves gets an answer."""
        self.queue.pass_running = True
        try:
            await self.run_pass(work, bootstrap=bootstrap)
        except Exception as exc:
            work.fail(exc)
            if bootstrap:
                raise
            self.logger.exception("An app pass failed partway; the next one picks up what it left")
        finally:
            self.queue.pass_running = False
            # Only a cancelled pass gets here with callers still waiting.
            work.fail(AppActionsClosedError("Hassette shut down while this action was running"))

    async def bootstrap_apps(self) -> None:
        """Repeat bootstrap on the manifests the registry already holds, for a test reset."""
        await self.bootstrap_coordinator.wait_released()
        await asyncio.shield(self.queue.add_rebootstrap())

    async def wait_bootstrapped(self) -> None:
        """Wait until the bootstrap pass has completed."""
        await self._bootstrapped.wait()

    def has_bootstrapped(self) -> bool:
        """Whether the bootstrap pass has completed."""
        return self._bootstrapped.is_set()

    async def handle_change_event(
        self,
        changed_file_paths: typing.Annotated[frozenset[Path], A.get_path("payload.data.changed_file_paths")],
    ) -> None:
        """Refresh after the file watcher saw a change, and wait for the pass that does it.

        The paths are only logged: the pass compares the files on disk itself, so a lost or merged event loses nothing.
        """
        self.logger.debug("Refreshing apps, files changed: %s", changed_file_paths)
        try:
            refresh = self.queue.add_refresh()
        except AppActionsClosedError:
            self.logger.debug("Ignoring the change, Hassette is shutting down")
            return
        await asyncio.shield(refresh)

    async def run_pass(self, work: PassWork, *, bootstrap: bool = False) -> None:
        """Bring the running apps in line with the config, the loaded code, and what the user asked for by hand.

        Every stop finishes before the code is swapped, and the swap happens before the first start: an old
        instance must not import new code while it shuts down, and an instance name can move between apps.

        Args:
            work: The requests to serve, and whether to refresh or to reload all or changed apps.
            bootstrap: Whether this is the first pass that may start apps.
        """
        may_start = bootstrap or self._bootstrapped.is_set()
        refresh: ConfigRefresh | None = None
        if work.rebootstrap is not None and work.reload is None:
            await self._apply_manifests()
        elif bootstrap or work.refresh is not None or work.reload is not None:
            try:
                refresh = await self.refresh_config()
            except ReloadConfigInvalidError as exc:  # already logged; the rest of the pass still runs
                if work.reload is not None:
                    fail_future(work.reload, exc)

        reloading_all = work.reload_all and refresh is not None
        code = CodeChange()
        outdated: frozenset[Path] = frozenset()
        disk: SourceFiles = {}
        looked_at_disk = may_start and (
            refresh is not None or any(request.action is not Action.STOP for request in work.requests.values())
        )
        if looked_at_disk:
            disk, loaded = await asyncio.to_thread(APP_CODE.read_disk)
            if reloading_all:
                # An app's file may be missing, or link outside the app directories, and so be in no read of the disk.
                app_files = {manifest.full_path.resolve() for manifest in self.registry.manifests.values()}
                code = CodeChange(APP_CODE.all_files(disk, loaded) | app_files)
            elif refresh is not None:
                code = await asyncio.to_thread(APP_CODE.changes_since_refresh, disk)
            if not code.affected:  # else _swap_code records the files, and swaps every outdated one
                outdated = await asyncio.to_thread(APP_CODE.outdated_files, disk, loaded)
                APP_CODE.prepare_for_import(disk, loaded)

        for request in work.requests.values():
            self._record_intent(request, swapping=code.affected)
        app_keys = sorted({*self.registry.manifests, *self.registry.tracked_app_keys(), *work.requests})
        plans = {
            app_key: self._plan_app(
                app_key,
                work.requests.get(app_key),
                swapping=code.affected,
                may_start=may_start,
                reloading_all=reloading_all,
                refreshing=refresh is not None,
            )
            for app_key in app_keys
        }

        await self._stop_planned(plans.values(), refresh)
        if code.affected:
            await self._swap_code(code.affected, disk)
        elif not looked_at_disk and any(plan.create for plan in plans.values()):
            # This pass had no reason to look at the disk (only stops, or an invalid config), but found an instance
            # that should be running and isn't. Nothing may import a file that hasn't been read here first.
            APP_CODE.prepare_for_import(*await asyncio.to_thread(APP_CODE.read_disk))
        await self._start_planned(plans.values())

        starts_afresh = bootstrap or work.rebootstrap is not None
        if starts_afresh:
            self._log_bootstrap()
        self._log_pass(plans.values(), work, refresh, code, bootstrap=bootstrap)
        changed = any(plan.changes_anything for plan in plans.values())
        config_differs = refresh is not None and refresh.differs
        # Code no app uses is announced too: the edit is loaded now, and a dashboard may be listing it as unread.
        if starts_afresh or config_differs or changed or code.affected:
            await self.hassette.send_event(
                HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED)
            )

        config_note = self._unread_config_note() if work.requests else None
        for app_key, request in work.requests.items():
            self._answer(request, plans[app_key], outdated=outdated, config_note=config_note)
        if work.reload is not None and not work.reload.done():
            work.reload.set_result(self._reload_result(plans.values()))
        for future in (work.refresh, work.rebootstrap):
            if future is not None:
                future.set_result(None)
        if bootstrap:
            self._bootstrapped.set()

    async def refresh_config(self) -> ConfigRefresh:
        """Re-read the config and install it, or log why it is invalid and raise.

        An invalid config changes nothing, and the caller must then leave the code alone too: new code never runs on
        the old config. The save that fixes the file refreshes again.

        Raises:
            ReloadConfigInvalidError: The config on disk is invalid or could not be read.
        """
        registry = self.registry
        before = dict(registry.manifests)
        eligible = eligible_apps(registry)
        try:  # reload() swaps in only a valid config: on failure, config and registry stay as they are
            self.hassette.config.reload()
        except Exception as exc:  # an invalid config on disk (ConfigError) needs no traceback; a bug does
            problem = describe_rejection(exc)
            await self._announce_config_read()
            self.logger.error("Config reload rejected: %s", problem, exc_info=not isinstance(exc, ConfigError))
            raise ReloadConfigInvalidError(problem) from exc

        await self._announce_config_read()
        APP_CODE.add_roots(self.hassette.config)
        self.set_apps_configs(self.hassette.config.apps.manifests)
        # Restores the --app filter before the persist await, so status reads never see it cleared.
        await self._apply_manifests()
        registry.intents.drop_stale(registry.manifests)
        removed = before.keys() - registry.manifests.keys()
        return ConfigRefresh(
            differs=before != registry.manifests, departed=frozenset((eligible - eligible_apps(registry)) | removed)
        )

    async def _announce_config_read(self) -> None:
        """Say that the config was read again, so a dashboard refetches what it shows about it.

        Silent during the bootstrap pass: no client holds an older reading, and app starts shouldn't wait on this.
        """
        if not self._bootstrapped.is_set():
            return
        await self.hassette.send_event(HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_CONFIG_READ))

    async def _apply_manifests(self) -> None:
        """Apply the ``--app`` filter to the registry's manifests and persist them."""
        self.resolve_only_apps()
        self.reconcile_blocked_apps()
        await self.persist_manifests()

    def _current_inputs(self, app_key: str, *, swapping: Collection[Path]) -> dict[str, InstanceInputs]:
        """What each configured instance of an app should be built from, once this pass has swapped ``swapping``."""
        manifest = self.registry.get_manifest(app_key)
        if manifest is None:
            return {}
        code_version = APP_CODE.version_for(manifest.full_path.resolve(), swapping)
        return {
            name: InstanceInputs(
                config=config,
                filename=manifest.filename,
                class_name=manifest.class_name,
                app_dir=manifest.app_dir,
                store_key=manifest.store_key,
                code_version=code_version,
            )
            for name, config in configs_by_name(manifest.app_config).items()
        }

    def current_env_values(self, app_key: str) -> dict[str, EnvValues | None]:
        """What each configured instance's entry, the environment and ``.env`` files give its settings now.

        Empty when the app's class isn't loaded.
        """
        manifest = self.registry.get_manifest(app_key)
        app_class = cached_class(manifest.full_path, manifest.class_name) if manifest is not None else None
        if manifest is None or app_class is None:
            return {}
        return {
            name: env_snapshot(app_class.app_config_cls, config)
            for name, config in configs_by_name(manifest.app_config).items()
        }

    def _record_intent(self, request: ActionRequest, *, swapping: Collection[Path]) -> None:
        """Store what a request says the user wants, unless it can't be served (``_answer`` says why)."""
        app_key = request.app_key
        manifest = self.registry.get_manifest(app_key)
        if manifest is None or (request.action is not Action.STOP and self.registry.is_blocked(app_key)):
            return
        inputs = self._current_inputs(app_key, swapping=swapping)
        if request.instance_name is not None and request.instance_name not in inputs:
            return
        intent = Intent.STOPPED if request.action is Action.STOP else Intent.RUN
        record = IntentRecord(intent, manifest.enabled, inputs)
        if request.action is Action.RELOAD:
            tracked = self.registry.tracked_names(app_key)
            self.registry.intents.record_reload(app_key, request.instance_name, record, tracked)
        else:
            self.registry.intents.record(app_key, request.instance_name, record)

    def should_run(self, app_key: str, instance_name: str) -> bool:
        """Whether an instance should be running: the ``--app`` filter decides first, then the user, then config.

        ``autostart = false`` never stops anything. It only keeps an instance that isn't tracked from starting.
        """
        manifest = self.registry.get_manifest(app_key)
        if manifest is None or not self.may_run(app_key, instance_name):
            return False
        if (intent := self.registry.intents.get(app_key, instance_name)) is not None:
            return intent is Intent.RUN
        return manifest.enabled and (manifest.autostart or instance_name in self.registry.tracked_names(app_key))

    def _plan_app(
        self,
        app_key: str,
        request: ActionRequest | None,
        *,
        swapping: Collection[Path],
        may_start: bool,
        reloading_all: bool,
        refreshing: bool,
    ) -> AppPlan:
        """Compare one app's tracked instances with what should run, and plan the difference.

        A failed instance is retried only when its inputs or environment values changed, or a request asks for it. A
        change that a hand stop or a needs-restart flag holds back is reported here, and recorded so the next pass
        doesn't report it again.
        """
        names = self.registry.display_names(app_key)
        if request is not None and request.instance_name is not None and request.instance_name not in names:
            names.append(request.instance_name)
        inputs = self._current_inputs(app_key, swapping=swapping)
        env_values = self.current_env_values(app_key) if refreshing else {}
        plan = AppPlan(app_key, ActionOutcomes(names), inputs, env_values, request)
        for name in names:
            self._plan_instance(plan, name, may_start=may_start, reloading_all=reloading_all)
        if held_back := self.registry.intents.take_unreported_changes(app_key, inputs):
            self.logger.info(
                "App '%s' changed, but %s was stopped by hand and stays stopped until you start it",
                app_key,
                ", ".join(f"'{name}'" for name in held_back),
            )
        return plan

    def _plan_instance(self, plan: AppPlan, name: str, *, may_start: bool, reloading_all: bool) -> None:
        """Add one instance to its app's plan, or record its outcome when there is nothing to do."""
        entry = self.registry.get_instances(plan.app_key).get(name)
        action = plan.request.action if plan.request is not None and plan.is_requested(name) else None
        if entry is not None and entry.inputs is None and action is None:
            return  # no pass created it, so there is nothing to compare; whoever did owns it
        wanted = self.should_run(plan.app_key, name)

        if (refusal := self.registry.refusal_reason(plan.app_key, name)) is not None:
            # Its old instance may still be running work, so nothing replaces it until Hassette restarts.
            out_of_date = wanted and entry is not None and plan.is_out_of_date(name, entry)
            # A reload of every app also reports one the config no longer runs, whose old work may still be running.
            no_longer_run = reloading_all and not wanted and not self._stopped_by_hand(plan.app_key, name)
            if action is not None or out_of_date or no_longer_run:
                plan.outcomes.refused(name, refusal)
            # Recorded so the refusal is logged once per change, not on every pass.
            if entry is not None and out_of_date:
                env_values = plan.env_values.get(name, entry.env_values)
                self.registry.set_inputs(plan.app_key, name, plan.inputs[name], env_values)
            return

        if not wanted:
            stopped_by_hand = self._stopped_by_hand(plan.app_key, name)
            if entry is None:
                if action is Action.STOP:
                    plan.outcomes.unchanged(name, ALREADY_STOPPED_REASON)
                elif action is Action.RELOAD and self.may_run(plan.app_key, name):
                    plan.outcomes.left_stopped(name, LEFT_STOPPED_REASON if stopped_by_hand else NOT_RUNNING_REASON)
            else:
                # A failure left behind by a hand stop stays visible until someone acts on it.
                keep_failure = not entry.holds_app and action is not Action.STOP and stopped_by_hand
                if not keep_failure:
                    plan.stop.append(name)
                elif action is Action.RELOAD:
                    # The instance still shows FAILED, so say why.
                    plan.outcomes.left_stopped(name, f"{LEFT_STOPPED_REASON}; {entry.error_message}")
            return

        if not may_start:
            return
        if entry is None:
            plan.create.append(name)
        elif (
            action is Action.RELOAD
            or (entry.inputs is not None and plan.is_out_of_date(name, entry))
            or (action is Action.START and not entry.holds_app)
        ):
            plan.stop.append(name)
            plan.create.append(name)
        elif action is Action.START:
            plan.outcomes.unchanged(name, ALREADY_RUNNING_REASON)

    def _stopped_by_hand(self, app_key: str, name: str) -> bool:
        """Whether a hand stop is why the instance shouldn't run, and not the ``--app`` filter or the config."""
        return self.registry.intents.get(app_key, name) is Intent.STOPPED and self.may_run(app_key, name)

    def may_run(self, app_key: str, name: str) -> bool:
        """Whether a start would run the instance: it is configured, and the ``--app`` filter lets its app run."""
        return not self.registry.is_blocked(app_key) and name in self.registry.configured_names(app_key)

    async def _stop_planned(self, plans: Iterable[AppPlan], refresh: ConfigRefresh | None) -> None:
        """Run every stop in the pass concurrently, then clean up after what left the config.

        What left may not have been running, so the clean-up doesn't depend on the pass having stopped it.
        """
        plans = list(plans)
        departed = refresh.departed if refresh is not None else frozenset()
        config_changed = refresh is not None and refresh.differs
        try:
            await gather_all(
                (self._stop_names(plan.app_key, plan.stop, outcomes=plan.outcomes) for plan in plans if plan.stop),
                name="app:stop",
            )
        finally:
            for app_key in departed:
                # The app is no longer meant to run, so end its debug capture (spec 148 D8), including on an instance
                # the stop failed to remove or a stop cancelled partway.
                for survivor in self.registry.get_live_apps(app_key).values():
                    survivor.set_debug_capture(False)
                self.registry.clear_debug_capture(app_key)
        for plan in plans:
            self.registry.prune_stale_debug_capture(plan.app_key, plan.inputs)
        # A config change may have removed names, running or not. An instance whose removal an earlier pass saw may have
        # stopped only now.
        if config_changed or any(name not in plan.inputs for plan in plans for name in plan.stop):
            # A removed instance's listener rows stay active until something retires them. This runs on the
            # database's write queue, which the pass doesn't wait on.
            if not self.hassette.database_service.enqueue_retire_unconfigured_instances():
                self.logger.warning(
                    "Dropped the queued retire of removed instances' rows; the next retention cycle does it"
                )

    async def _swap_code(self, affected: Collection[Path], disk: "SourceFiles") -> None:
        """Evict the affected files, once every planned stop has finished.

        The files are read again because they may have changed while the apps stopped. Only ``disk``, which the plan was
        made from, is marked as applied, so the next refresh acts on such a change. If anything here raises, nothing is
        recorded: the next refresh sees the whole change again, and the apps still start on what is loaded.
        """
        try:
            APP_CODE.swap(affected)
            APP_CODE.prepare_for_import(*await asyncio.to_thread(APP_CODE.read_disk))
            APP_CODE.mark_applied(disk)
        except Exception:
            self.logger.exception("Could not swap the app code; apps start on whatever is loaded")

    async def _start_planned(self, plans: Iterable[AppPlan]) -> None:
        """Create every planned instance: apps concurrently, one app's instances in turn."""
        starting = [plan for plan in plans if plan.create]
        for plan in starting:
            plan.outcomes.begin_create_half(plan.create)
            manifest = self.registry.get_manifest(plan.app_key)
            if manifest is not None and any(plan.is_requested(name) for name in plan.create):
                forget_failed_import(manifest.full_path)
        await gather_all(
            (
                self._start_names(plan.app_key, plan.create, inputs=plan.inputs, outcomes=plan.outcomes)
                for plan in starting
            ),
            name="app:start",
        )

    def _unread_config_note(self) -> str | None:
        """What to tell someone who starts or reloads an app while the config has an edit that isn't in use.

        A ``.env`` file isn't mentioned: an app reads its own values from there each time it starts.
        """
        config = self.hassette.config
        if config.state.rejected is not None:
            return REJECTED_CONFIG_NOTE
        unread = [path.name for path in config.state.unread_files() if path not in config.locations.env_files]
        return UNREAD_CONFIG_NOTE.format(files=" and ".join(unread)) if unread else None

    def _answer(
        self, request: ActionRequest, plan: AppPlan, *, outdated: Collection[Path], config_note: str | None
    ) -> None:
        """Resolve a request with what the pass did to its targets, or why it couldn't be served."""
        app_key = request.app_key
        outcomes = plan.outcomes
        names = [name for name in outcomes.names if request.covers(name)]
        if request.action is Action.STOP:
            if not names:
                self.logger.warning("Cannot stop app %s, not found", app_key)
            request.result.set_result(outcomes.finish(names))
            return

        manifest = self.registry.get_manifest(app_key)
        if manifest is None:
            fail_future(
                request.result,
                AppRemovedError(f"App {app_key!r} is not configured", outcomes=outcomes.snapshot(names)),
            )
            return
        if self.registry.is_blocked(app_key):
            fail_future(
                request.result,
                AppBlockedError(
                    f"App {app_key!r} is left out by only_apps or --app", outcomes=outcomes.snapshot(names)
                ),
            )
            return

        if request.instance_name is not None and request.instance_name not in plan.inputs:
            outcomes.failed(request.instance_name, NOT_IN_CONFIG_REASON)
        if request.action is Action.START and request.instance_name is None:
            # A name outside the config can't be started, and its entry is none of a start's business.
            names = [name for name in names if name in plan.inputs]
        if request.action is Action.RELOAD and not manifest.enabled:
            # Said here because planning can't know how the stop will end: one that failed or was refused keeps its own
            # outcome. A name outside the config is left out, since a start couldn't run it.
            stopped_for_good = {name for name in names if name in plan.stop and name not in plan.create}
            for outcome in outcomes.snapshot(stopped_for_good & plan.inputs.keys()):
                if outcome.result is OutcomeResult.SUCCEEDED:
                    outcomes.left_stopped(outcome.instance_name, DISABLED_REASON)
        if manifest.full_path.resolve() in outdated:
            for name in names:
                outcomes.add_note(name, NEWER_CODE_NOTE)
        if config_note is not None:
            for name in names:
                outcomes.add_note(name, config_note)
        request.result.set_result(outcomes.finish(names))

    def _reload_result(self, plans: Iterable[AppPlan]) -> tuple[AppReload, ...]:
        """What the pass did to each app it stopped, started, restarted or refused, in ``plans`` order.

        An app it left alone, such as one stopped by hand, isn't listed.
        """
        reloads: list[AppReload] = []
        for plan in plans:
            acted_on = {*plan.stop, *plan.create}
            acted_on |= {
                item.instance_name for item in plan.outcomes.snapshot() if item.result is OutcomeResult.REFUSED
            }
            if acted_on:
                reloads.append(AppReload(plan.app_key, plan.action.value, plan.outcomes.finish(acted_on)))
        return tuple(reloads)

    def _log_bootstrap(self) -> None:
        if not self.registry.manifests:
            return
        snapshot = self.registry.get_snapshot()
        if not snapshot.running_count and not snapshot.failed_count:
            self.logger.warning("No apps were initialized (all apps may be disabled)")
            return
        self.logger.info(
            "Initialized %d apps successfully, %d failed to start", snapshot.running_count, snapshot.failed_count
        )

    def _app_files(self, plans: Iterable[AppPlan]) -> set[Path]:
        """The resolved app file of each planned app that is still configured."""
        manifests = [self.registry.get_manifest(plan.app_key) for plan in plans]
        return {manifest.full_path.resolve() for manifest in manifests if manifest is not None}

    def _describe_files(self, files: Iterable[Path]) -> str:
        """The first few of ``files``, below their app directories, and how many more there are."""
        found: set[str] = set()  # a file in both the old and the new release of an app directory is named once
        for path in files:
            # The outermost root, so a file in a subdirectory with its own app entry keeps the longer path.
            root = min((root for root in APP_CODE.roots if path.is_relative_to(root)), key=lambda r: len(r.parts))
            found.add(str(path.relative_to(root)))
        names = sorted(found)
        more = [f"and {len(names) - MAX_LOGGED_FILES} more"] if len(names) > MAX_LOGGED_FILES else []
        return ", ".join(names[:MAX_LOGGED_FILES] + more)

    def _log_pass(
        self,
        plans: Collection[AppPlan],
        work: PassWork,
        refresh: ConfigRefresh | None,
        code: CodeChange,
        *,
        bootstrap: bool,
    ) -> None:
        """Log one line for a pass that changed something, and what else no response carries.

        That is each refusal, and the changed files that restarted no app: an edit that seems to do nothing is
        otherwise a mystery.
        """
        started: list[str] = []
        restarted: list[str] = []
        stopped: list[str] = []
        failed: list[str] = []
        for plan in plans:
            outcomes = plan.outcomes.snapshot()
            if refresh is None or work.reload is None:  # else its response lists every refusal
                log_refusals(
                    self.logger, plan.app_key, [item for item in outcomes if not plan.is_requested(item.instance_name)]
                )
            if not plan.changes_anything:
                continue
            {Action.RELOAD: restarted, Action.START: started, Action.STOP: stopped}[plan.action].append(plan.app_key)
            if any(item.result is OutcomeResult.FAILED for item in outcomes):
                failed.append(plan.app_key)
        created_files = self._app_files(plan for plan in plans if plan.create)
        effective = {path for path, reached in code.reach.items() if not reached.isdisjoint(created_files)}
        # A file under an old app root counts as changed only because the root was dropped, so it isn't worth a line.
        current = {path for path in code.reach if any(path.is_relative_to(root) for root in APP_CODE.current_roots)}
        if without_effect := current - effective:
            self.logger.info(
                "App files changed, but no app restarted for them: %s", self._describe_files(without_effect)
            )
        if not (started or restarted or stopped):
            return

        why = ["startup"] if bootstrap else []
        if refresh is not None and refresh.differs:
            why.append("config changed")
        if work.reload is not None and refresh is not None:
            why.append("reload all" if work.reload_all else "reload changed")
        if effective:
            why.append(f"app code changed: {self._describe_files(effective)}")
        why += [f"{request.action} {app_key}" for app_key, request in work.requests.items()]
        what = [
            f"{verb} {', '.join(app_keys)}"
            for verb, app_keys in (
                ("started", started),
                ("restarted", restarted),
                ("stopped", stopped),
                ("failed", failed),
            )
            if app_keys
        ]
        self.logger.info("Updated apps (%s): %s", ", ".join(why) or "out of date", "; ".join(what))
