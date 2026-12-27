"""AppChangeReconcilerMixin — the pass that makes the running apps match what should be running, and its queue."""

import asyncio
import typing
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from logging import Logger
from pathlib import Path

from pydantic import ValidationError

import hassette.event_handling.accessors as A
from hassette.app.loader import APP_CODE, app_roots, forget_failed_import
from hassette.core.app_lifecycle.common import (
    ALREADY_RUNNING_REASON,
    ALREADY_STOPPED_REASON,
    NEWER_CODE_NOTE,
    NOT_IN_CONFIG_REASON,
    ActionOutcomes,
    log_refusals,
)
from hassette.core.app_lifecycle.desired_state import InstanceInputs, Intent, IntentRecord
from hassette.core.app_lifecycle.instances import gather_all
from hassette.events.hassette import HassetteSimpleEvent
from hassette.exceptions import (
    AppActionsClosedError,
    AppBlockedError,
    AppRemovedError,
    ConfigError,
    InvalidAppConfigError,
    ReloadConfigInvalidError,
)
from hassette.schemas.app_config_shape import configs_by_name
from hassette.schemas.app_outcomes import AppReload, InstanceOutcome, OutcomeResult
from hassette.types import Topic
from hassette.utils.exception_utils import validation_summary
from hassette.utils.service_utils import cancel_and_drain

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
    from hassette.core.app_lifecycle.registry import AppRegistry
    from hassette.task_bucket import TaskBucket


class Action(StrEnum):
    """What a caller can ask for on an app or one of its instances."""

    START = "start"
    STOP = "stop"
    RELOAD = "reload"


@dataclass(eq=False)
class ActionRequest:
    """A start, stop or reload made by hand, waiting for the pass that serves it."""

    action: Action
    app_key: str
    instance_name: str | None
    """One instance, or ``None`` for the whole app."""
    result: "asyncio.Future[tuple[InstanceOutcome, ...]]"

    def covers(self, name: str) -> bool:
        """Whether the request targets the instance ``name``."""
        return self.instance_name is None or self.instance_name == name


def fail_future(future: "asyncio.Future[typing.Any]", exc: Exception) -> None:
    """Set ``exc`` on ``future`` and mark it retrieved, so asyncio doesn't warn when the caller is gone."""
    future.set_exception(exc)
    future.exception()


def config_problem(exc: Exception) -> str:
    """Why the config on disk was rejected, without pydantic's copy of the rejected input: it can be a secret."""
    if not isinstance(exc, ConfigError):
        return "The configuration could not be read; see the Hassette log"
    if not isinstance(exc.__cause__, ValidationError):
        return f"The configuration is invalid: {exc}"
    app = f"app {exc.app_key!r}: " if isinstance(exc, InvalidAppConfigError) else ""
    summary = validation_summary(exc.__cause__.errors())
    return f"The configuration is invalid: {app}{summary}"


def eligible_apps(registry: "AppRegistry") -> set[str]:
    """The apps the config enables and the ``--app`` filter lets through."""
    return {app_key for app_key in registry.enabled_manifests if not registry.is_blocked(app_key)}


@dataclass
class PassWork:
    """What one pass was asked to do, besides comparing every app."""

    requests: dict[str, ActionRequest] = field(default_factory=dict)
    """At most one per app key: a second request for an app waits for the next pass."""
    refresh: "asyncio.Future[None] | None" = None
    """Set when the pass re-reads the config and app files; resolved when it ends."""
    reload_all: "asyncio.Future[tuple[AppReload, ...]] | None" = None
    """Set when the pass refreshes and restarts every running or failed app, on new code even if no file changed."""
    rebootstrap: "asyncio.Future[None] | None" = None
    """Set when the pass repeats bootstrap on the manifests the registry already holds."""

    def fail(self, exc: Exception) -> None:
        """Give every caller still waiting ``exc``. A refresh's caller could do nothing with it, so that just ends."""
        for future in [request.result for request in self.requests.values()] + [self.reload_all, self.rebootstrap]:
            if future is not None and not future.done():
                fail_future(future, exc)
        if self.refresh is not None and not self.refresh.done():
            self.refresh.set_result(None)


class PassQueue:
    """The work waiting for the next pass. Requests that arrive during a pass collect here."""

    def __init__(self) -> None:
        self.wake = asyncio.Event()
        """Set when there may be work: a request arrived, or bootstrap was released."""
        self.pass_running = False
        """Whether a pass is running, so an action queued now has to wait for it."""
        self._requests: dict[str, list[ActionRequest]] = {}
        self._refresh: asyncio.Future[None] | None = None
        self._reload_all: asyncio.Future[tuple[AppReload, ...]] | None = None
        self._rebootstrap: asyncio.Future[None] | None = None
        self._closed = False

    def add_action(
        self, action: Action, app_key: str, instance_name: str | None
    ) -> "asyncio.Future[tuple[InstanceOutcome, ...]]":
        """Queue an action and return its result.

        A repeat of the app's last waiting request shares that request's result. Anything else for an app that
        already has one waiting is served by a later pass, so requests for one app run in order.
        """
        self.require_open()
        waiting = self._requests.setdefault(app_key, [])
        if not waiting or (waiting[-1].action, waiting[-1].instance_name) != (action, instance_name):
            waiting.append(ActionRequest(action, app_key, instance_name, asyncio.get_running_loop().create_future()))
        self.wake.set()
        return waiting[-1].result

    def add_refresh(self) -> "asyncio.Future[None]":
        """Ask the next pass to re-read the config and app files."""
        self.require_open()
        self._refresh = self._refresh or asyncio.get_running_loop().create_future()
        self.wake.set()
        return self._refresh

    def add_reload_all(self) -> "asyncio.Future[tuple[AppReload, ...]]":
        """Ask the next pass to reload every app. A repeat while one is waiting shares its result."""
        self.require_open()
        self._reload_all = self._reload_all or asyncio.get_running_loop().create_future()
        self.wake.set()
        return self._reload_all

    def add_rebootstrap(self) -> "asyncio.Future[None]":
        """Ask the next pass to repeat bootstrap without re-reading the config."""
        self.require_open()
        self._rebootstrap = self._rebootstrap or asyncio.get_running_loop().create_future()
        self.wake.set()
        return self._rebootstrap

    def take(self) -> PassWork:
        """Remove and return the next pass's work: each app's oldest request, and any refresh or reload-all."""
        work = PassWork(
            requests={app_key: waiting.pop(0) for app_key, waiting in self._requests.items()},
            refresh=self._refresh,
            reload_all=self._reload_all,
            rebootstrap=self._rebootstrap,
        )
        self._requests = {app_key: waiting for app_key, waiting in self._requests.items() if waiting}
        self._refresh = self._reload_all = self._rebootstrap = None
        if self._requests:
            self.wake.set()
        else:
            self.wake.clear()
        return work

    def require_open(self) -> None:
        """Raise ``AppActionsClosedError`` once no pass will run any more."""
        if self._closed:
            raise AppActionsClosedError("Hassette is shutting down, so apps can't be started, stopped or reloaded")

    def open(self) -> None:
        """Accept work again, for a service that was stopped and started."""
        self._closed = False

    def close(self) -> None:
        """Refuse new work and fail everything still waiting."""
        self._closed = True
        while self._requests or self._refresh or self._reload_all or self._rebootstrap:
            self.take().fail(AppActionsClosedError("Hassette shut down before it got to this action"))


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

    def is_requested(self, name: str) -> bool:
        """Whether a request in this pass targets the instance ``name``."""
        return self.request is not None and self.request.covers(name)


class AppChangeReconcilerMixin:
    """The app pass and the task that runs it, for ``AppLifecycleService``.

    A pass works out which instances should run and on what inputs, compares that with what is tracked, then stops,
    swaps code and starts whatever differs. Repeating one is safe, and one that was missed is made up by the next.
    Passes run one at a time, and each ends when every app it started has finished starting or failed, so nothing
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
        APP_CODE.track(app_roots(self.hassette.config))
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
            work: The requests to serve, and whether to refresh or reload every app.
            bootstrap: Whether this is the first pass that may start apps.
        """
        may_start = bootstrap or self._bootstrapped.is_set()
        refresh: ConfigRefresh | None = None
        if work.rebootstrap is not None and work.reload_all is None:
            await self._apply_manifests()
        elif bootstrap or work.refresh is not None or work.reload_all is not None:
            try:
                refresh = await self.refresh_config()
            except ReloadConfigInvalidError as exc:  # already logged; the rest of the pass still runs
                if work.reload_all is not None:
                    fail_future(work.reload_all, exc)

        swap = False
        newer_on_disk = False
        looked_at_disk = may_start and (
            refresh is not None or any(request.action is not Action.STOP for request in work.requests.values())
        )
        if looked_at_disk:
            disk, loaded = await asyncio.to_thread(APP_CODE.read_disk)
            swap = refresh is not None and (work.reload_all is not None or APP_CODE.needs_swap(disk, loaded))
            if not swap:
                newer_on_disk = APP_CODE.loaded_files_changed(disk, loaded)
                APP_CODE.record_hashes(disk, loaded)

        for request in work.requests.values():
            self._record_intent(request, swap=swap)
        app_keys = sorted({*self.registry.manifests, *self.registry.tracked_app_keys(), *work.requests})
        reloading_all = work.reload_all is not None and refresh is not None
        plans = {
            app_key: self._plan_app(
                app_key, work.requests.get(app_key), swap=swap, may_start=may_start, reloading_all=reloading_all
            )
            for app_key in app_keys
        }

        await self._stop_planned(plans.values(), refresh)
        if swap:
            await self._swap_code()
        elif not looked_at_disk and any(plan.create for plan in plans.values()):
            # This pass had no reason to look at the disk (only stops, or an invalid config), but found an instance
            # that should be running and isn't. Nothing may import a file that hasn't been hashed.
            APP_CODE.record_hashes(*await asyncio.to_thread(APP_CODE.read_disk))
        await self._start_planned(plans.values())

        starts_afresh = bootstrap or work.rebootstrap is not None
        if starts_afresh:
            self._log_bootstrap()
        self._log_pass(plans.values(), work, refresh, swap=swap, bootstrap=bootstrap, reloading_all=reloading_all)
        changed = any(plan.changes_anything for plan in plans.values())
        dashboard_out_of_date = refresh is not None and (refresh.differs or changed)
        if starts_afresh or dashboard_out_of_date:
            await self.hassette.send_event(
                HassetteSimpleEvent.from_topic(topic=Topic.HASSETTE_EVENT_APP_LOAD_COMPLETED)
            )

        for app_key, request in work.requests.items():
            self._answer(request, plans[app_key], newer_on_disk=newer_on_disk)
        if work.reload_all is not None and not work.reload_all.done():
            work.reload_all.set_result(self._reload_all_result(plans.values()))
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
            problem = config_problem(exc)
            self.logger.error("Config reload rejected: %s", problem, exc_info=not isinstance(exc, ConfigError))
            raise ReloadConfigInvalidError(problem) from exc

        APP_CODE.add_roots(app_roots(self.hassette.config))
        self.set_apps_configs(self.hassette.config.apps.manifests)
        # Restores the --app filter before the persist await, so status reads never see it cleared.
        await self._apply_manifests()
        registry.intents.drop_stale(registry.manifests)
        removed = before.keys() - registry.manifests.keys()
        return ConfigRefresh(
            differs=before != registry.manifests, departed=frozenset((eligible - eligible_apps(registry)) | removed)
        )

    async def _apply_manifests(self) -> None:
        """Apply the ``--app`` filter to the registry's manifests and persist them."""
        self.resolve_only_apps()
        self.reconcile_blocked_apps()
        await self.persist_manifests()

    def _current_inputs(self, app_key: str, *, swap: bool) -> dict[str, InstanceInputs]:
        """What each configured instance of an app should be built from; ``swap`` when this pass swaps the code."""
        manifest = self.registry.get_manifest(app_key)
        if manifest is None:
            return {}
        # Plans are made before the swap, so this is the number swap() will set.
        code_version = APP_CODE.version_for(app_key) + (1 if swap else 0)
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

    def _record_intent(self, request: ActionRequest, *, swap: bool) -> None:
        """Store what a request says the user wants, unless it can't be served (``_answer`` says why)."""
        app_key = request.app_key
        manifest = self.registry.get_manifest(app_key)
        if manifest is None or (request.action is not Action.STOP and self.registry.is_blocked(app_key)):
            return
        inputs = self._current_inputs(app_key, swap=swap)
        if request.instance_name is not None and request.instance_name not in inputs:
            return
        intent = Intent.STOPPED if request.action is Action.STOP else Intent.RUN
        self.registry.intents.record(app_key, request.instance_name, IntentRecord(intent, manifest.enabled, inputs))

    def should_run(self, app_key: str, instance_name: str) -> bool:
        """Whether an instance should be running: the ``--app`` filter decides first, then the user, then config.

        ``autostart = false`` never stops anything. It only keeps an instance that isn't tracked from starting.
        """
        manifest = self.registry.get_manifest(app_key)
        if manifest is None or self.registry.is_blocked(app_key):
            return False
        if instance_name not in self.registry.configured_names(app_key):
            return False
        if (intent := self.registry.intents.get(app_key, instance_name)) is not None:
            return intent is Intent.RUN
        return manifest.enabled and (manifest.autostart or instance_name in self.registry.tracked_names(app_key))

    def _plan_app(
        self, app_key: str, request: ActionRequest | None, *, swap: bool, may_start: bool, reloading_all: bool
    ) -> AppPlan:
        """Compare one app's tracked instances with what should run, and plan the difference.

        A failed instance is retried only when its inputs changed or a request asks for it. A change that a hand stop or
        a needs-restart flag holds back is reported here, and recorded so the next pass doesn't report it again.
        """
        names = self.registry.display_names(app_key)
        if request is not None and request.instance_name is not None and request.instance_name not in names:
            names.append(request.instance_name)
        inputs = self._current_inputs(app_key, swap=swap)
        plan = AppPlan(app_key, ActionOutcomes(names), inputs, request)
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
            out_of_date = wanted and entry is not None and entry.inputs != plan.inputs[name]
            # A reload of every app also reports one the config no longer runs, whose old work may still be running.
            no_longer_run = reloading_all and not wanted and not self._stopped_by_hand(plan.app_key, name)
            if action is not None or out_of_date or no_longer_run:
                plan.outcomes.refused(name, refusal)
            if out_of_date:  # recorded so the refusal is logged once per change, not on every pass
                self.registry.set_inputs(plan.app_key, name, plan.inputs[name])
            return

        if not wanted:
            if entry is None:
                if action is Action.STOP:
                    plan.outcomes.succeeded(name, ALREADY_STOPPED_REASON)
            else:
                # A failure left behind by a hand stop stays visible until someone acts on it.
                keep_failure = (
                    not entry.holds_app and action is not Action.STOP and self._stopped_by_hand(plan.app_key, name)
                )
                if not keep_failure:
                    plan.stop.append(name)
            return

        if not may_start:
            return
        if entry is None:
            plan.create.append(name)
        elif (
            action is Action.RELOAD
            or (entry.inputs is not None and entry.inputs != plan.inputs[name])
            or (action is Action.START and not entry.holds_app)
        ):
            plan.stop.append(name)
            plan.create.append(name)
        elif action is Action.START:
            plan.outcomes.succeeded(name, ALREADY_RUNNING_REASON)

    def _stopped_by_hand(self, app_key: str, name: str) -> bool:
        """Whether a hand stop is why the instance shouldn't run, and not the ``--app`` filter or the config."""
        return (
            self.registry.intents.get(app_key, name) is Intent.STOPPED
            and not self.registry.is_blocked(app_key)
            and name in self.registry.configured_names(app_key)
        )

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

    async def _swap_code(self) -> None:
        """Start a new code generation, once every app has stopped.

        The files are read again because they may have changed while the apps stopped. If anything here raises, the old
        hashes stay, so the next refresh sees the change again, and the apps still start on what is loaded.
        """
        try:
            APP_CODE.swap()
            APP_CODE.record_hashes(*await asyncio.to_thread(APP_CODE.read_disk))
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

    def _answer(self, request: ActionRequest, plan: AppPlan, *, newer_on_disk: bool) -> None:
        """Resolve a request with what the pass did to its targets, or why it couldn't be served."""
        app_key = request.app_key
        outcomes = plan.outcomes
        names = [name for name in outcomes.names if request.covers(name)]
        if request.action is Action.STOP:
            if not names:
                self.logger.warning("Cannot stop app %s, not found", app_key)
            request.result.set_result(outcomes.finish(names))
            return

        if self.registry.get_manifest(app_key) is None:
            fail_future(
                request.result,
                AppRemovedError(f"App {app_key!r} is not configured", outcomes=outcomes.snapshot(names)),
            )
            return
        if self.registry.is_blocked(app_key):
            fail_future(
                request.result,
                AppBlockedError(f"App {app_key!r} is blocked by the --app filter", outcomes=outcomes.snapshot(names)),
            )
            return

        if request.instance_name is not None and request.instance_name not in plan.inputs:
            outcomes.failed(request.instance_name, NOT_IN_CONFIG_REASON)
        if request.action is Action.START and request.instance_name is None:
            # A name outside the config can't be started, and its entry is none of a start's business.
            names = [name for name in names if name in plan.inputs]
        if newer_on_disk:
            for name in names:
                outcomes.add_note(name, NEWER_CODE_NOTE)
        request.result.set_result(outcomes.finish(names))

    def _reload_all_result(self, plans: Iterable[AppPlan]) -> tuple[AppReload, ...]:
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

    def _log_pass(
        self,
        plans: Iterable[AppPlan],
        work: PassWork,
        refresh: ConfigRefresh | None,
        *,
        swap: bool,
        bootstrap: bool,
        reloading_all: bool,
    ) -> None:
        """Log one line for a pass that changed something, and each refusal that no response carries."""
        started: list[str] = []
        restarted: list[str] = []
        stopped: list[str] = []
        failed: list[str] = []
        for plan in plans:
            outcomes = plan.outcomes.snapshot()
            if not reloading_all:  # else its response lists every refusal
                log_refusals(
                    self.logger, plan.app_key, [item for item in outcomes if not plan.is_requested(item.instance_name)]
                )
            if not plan.changes_anything:
                continue
            {Action.RELOAD: restarted, Action.START: started, Action.STOP: stopped}[plan.action].append(plan.app_key)
            if any(item.result is OutcomeResult.FAILED for item in outcomes):
                failed.append(plan.app_key)
        if not (started or restarted or stopped):
            return

        why = ["startup"] if bootstrap else []
        if refresh is not None and refresh.differs:
            why.append("config changed")
        if work.reload_all is not None and refresh is not None:
            why.append("reload all")
        elif swap:
            why.append("app code changed")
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
