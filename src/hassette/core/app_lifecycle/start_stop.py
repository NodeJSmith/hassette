"""AppStartStopMixin — the start, stop and reload requests, and the bodies a pass runs for them."""

import asyncio
import typing
from collections.abc import Awaitable, Callable, Collection, Mapping
from logging import Logger

from hassette.core.app_lifecycle.common import (
    CLEARED_FAILURE_REASON,
    FAILED,
    NOT_STARTED,
    STOPPED,
    ActionOutcomes,
    failure_reason,
)
from hassette.core.app_lifecycle.pass_queue import Action, PassQueue
from hassette.core.hook_runs import active_hook
from hassette.exceptions import AppActionFromHookError, AppBootstrapNotReleasedError, AppRemovedError
from hassette.utils.exception_utils import get_short_traceback

if typing.TYPE_CHECKING:
    from hassette import AppConfig
    from hassette.app import App
    from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
    from hassette.core.app_lifecycle.desired_state import EnvValues, InstanceInputs
    from hassette.core.app_lifecycle.factory import AppFactory
    from hassette.core.app_lifecycle.registry import AppRegistry
    from hassette.resources.shutdown_outcome import ShutdownOutcome
    from hassette.schemas.app_outcomes import AppReload, InstanceOutcome


class AppStartStopMixin:
    """App-level and instance-level start/stop/reload for ``AppLifecycleService``.

    Each public method queues a request and waits for the pass that serves it, so it can wait behind another
    app's slow start or stop. Nothing is refused for being busy. A caller that stops waiting doesn't cancel the action.
    """

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    logger: Logger
    registry: "AppRegistry"
    factory: "AppFactory"
    queue: PassQueue
    bootstrap_coordinator: "AppBootstrapCoordinator"
    initialize_instances: Callable[..., Awaitable[None]]
    shutdown_instances: "Callable[..., Awaitable[ShutdownOutcome]]"
    set_app_status: Callable[..., Awaitable[None]]
    current_env_values: "Callable[[str], dict[str, EnvValues | None]]"

    async def start_app(self, app_key: str) -> "tuple[InstanceOutcome, ...]":
        """Start every instance of an app that isn't running, and keep it running until it is stopped by hand.

        A failed instance is tried again, and an import that failed is read from disk again. One that is already
        running is left alone (``succeeded``, "already running"); use ``reload_app()`` to restart it.

        Args:
            app_key: The app to start. It may be disabled in config: a hand start lasts until Hassette restarts.

        Returns:
            One outcome per configured instance, in display order.

        Raises:
            AppRemovedError: The app has no manifest.
            AppBlockedError: The app is blocked by the ``--app`` filter.
            AppBootstrapNotReleasedError: Home Assistant hasn't connected yet, so no app may start.
            AppActionFromHookError: Called from an app's lifecycle hook.
        """
        return await self._request(Action.START, app_key)

    async def start_instance(self, app_key: str, instance_name: str) -> "tuple[InstanceOutcome, ...]":
        """Start one instance, as ``start_app`` does for a whole app.

        Args:
            app_key: The app key.
            instance_name: The instance to start. A name outside the config is reported as a failed outcome.

        Returns:
            The instance's outcome, as a one-item tuple.

        Raises what ``start_app`` raises.
        """
        return await self._request(Action.START, app_key, instance_name)

    async def reload_app(self, app_key: str) -> "tuple[InstanceOutcome, ...]":
        """Stop an app's instances and start them again, on the code already loaded.

        A stopped instance, whether by hand or because it never started, is left stopped (``succeeded``, saying so):
        only a start runs it. A failed one is tried again, unless the failure is of a stop by hand.
        A config edit read in the same pass that disables the app stops its instances instead.

        Only an import that failed is read from disk again. When a loaded file that the app uses has changed on disk
        since, each outcome that isn't refused says so in its ``reason``.

        Args:
            app_key: The app to reload.

        Returns:
            One outcome per targeted instance, in display order: every configured name, plus any tracked
            name outside the config, which is only stopped. Each is its start's, except that a stop which flagged
            the instance needs-restart stands (spec 140 D6).

        Raises:
            AppRemovedError: The app has no manifest; carries the outcomes of any instance that was stopped.
            AppBlockedError: The app is blocked by the ``--app`` filter; carries the same.
            AppBootstrapNotReleasedError: Home Assistant hasn't connected yet, so no app may start.
            AppActionFromHookError: Called from an app's lifecycle hook.
        """
        return await self._request(Action.RELOAD, app_key)

    async def reload_instance(self, app_key: str, instance_name: str) -> "tuple[InstanceOutcome, ...]":
        """Stop and start one instance, as ``reload_app`` does for a whole app.

        Args:
            app_key: The app key.
            instance_name: The instance to reload. A name outside the config is reported as a failed outcome.

        Returns:
            The instance's outcome, as a one-item tuple.

        Raises what ``reload_app`` raises.
        """
        return await self._request(Action.RELOAD, app_key, instance_name)

    async def stop_app(self, app_key: str) -> "tuple[InstanceOutcome, ...]":
        """Stop an app, and keep it stopped until it is started or its ``enabled`` setting changes.

        Every kind of reload leaves it stopped. Works before bootstrap release too, when it keeps the
        app from starting.

        Args:
            app_key: The app to stop.

        Returns:
            One outcome per targeted instance, in display order: every configured name, plus any tracked
            name outside the config. A name flagged needs-restart is ``refused`` (spec 140 D3); one with
            nothing to stop is ``succeeded``, "already stopped".

        Raises:
            AppActionFromHookError: Called from an app's lifecycle hook.
        """
        return await self._request(Action.STOP, app_key)

    async def stop_instance(self, app_key: str, instance_name: str) -> "tuple[InstanceOutcome, ...]":
        """Stop one instance, as ``stop_app`` does for a whole app.

        Args:
            app_key: The app key.
            instance_name: The instance to stop. One still running after its name left the config can be stopped too.

        Returns:
            The instance's outcome, as a one-item tuple.

        Raises:
            AppActionFromHookError: Called from an app's lifecycle hook.
        """
        return await self._request(Action.STOP, app_key, instance_name)

    async def reload_all(self) -> "tuple[AppReload, ...]":
        """Re-read the config, import all the app code again, and restart every running or failed app.

        It restarts them even when no file changed. The config decides the rest, as after a file change: an app it
        added starts, and one it removed or disabled stops. An app stopped by hand stays stopped.

        Returns:
            One entry per app that was stopped, started, restarted or refused, sorted by app key. An app that was
            left alone isn't listed.

        Raises:
            ReloadConfigInvalidError: The config on disk is invalid, so no app was reloaded.
            AppBootstrapNotReleasedError: Home Assistant hasn't connected yet, so no app may start.
            AppActionFromHookError: Called from an app's lifecycle hook.
            AppActionsClosedError: Hassette is shutting down.
        """
        return await self._request_reload("every app", every_app=True)

    async def reload_changed(self) -> "tuple[AppReload, ...]":
        """Re-read the config and the app files, and restart only the apps an edit affects.

        This is what a file save does while automatic reloads are on. An app is affected when its file, a file it
        imports, or its config changed. A failed app is tried again only then. If a ``reload_all`` is waiting too, one
        pass serves both, and this returns its result.

        Returns:
            As ``reload_all`` does. Empty when nothing had changed.

        Raises what ``reload_all`` raises.
        """
        return await self._request_reload("the changed apps", every_app=False)

    async def _request_reload(self, what: str, *, every_app: bool) -> "tuple[AppReload, ...]":
        """Queue a reload that isn't of one named app, and wait for what it did."""
        self._require_accepted(f"reload {what}")
        if not self.bootstrap_coordinator.is_released():
            raise AppBootstrapNotReleasedError("Apps cannot be reloaded before bootstrap release")
        result = self.queue.add_reload(every_app=every_app)
        self._log_wait(f"reload of {what}")
        return await asyncio.shield(result)

    def _require_accepted(self, what: str) -> None:
        """Raise unless the caller may ask a pass for ``what``."""
        if (hook_of := active_hook()) is not None:
            # The pass that would serve this waits for the hook, which would be waiting for the pass.
            raise AppActionFromHookError(
                f"Can't {what} from a lifecycle hook of app instance {hook_of!r}: Hassette is waiting for that "
                "hook to finish first. Do it from an event handler or a scheduled job instead."
            )
        self.queue.require_open()

    async def _request(
        self, action: Action, app_key: str, instance_name: str | None = None
    ) -> "tuple[InstanceOutcome, ...]":
        """Queue one action and wait for its outcome, after the checks that need no pass."""
        self._require_accepted(f"{action} app {app_key!r}")
        if action is not Action.STOP:
            if self.registry.get_manifest(app_key) is None:
                raise AppRemovedError(f"App {app_key!r} is not configured")
            if not self.bootstrap_coordinator.is_released():
                raise AppBootstrapNotReleasedError(f"App {app_key!r} cannot start before bootstrap release")
        result = self.queue.add_action(action, app_key, instance_name)
        instance = f" (instance '{instance_name}')" if instance_name is not None else ""
        self._log_wait(f"{action} of app '{app_key}'{instance}")
        # Shielded: the result can be shared with other callers, and the action runs whoever is left waiting.
        return await asyncio.shield(result)

    def _log_wait(self, what: str) -> None:
        """If a pass is running, log that ``what`` has to wait for it, to explain a caller that timed out.

        Names any apps starting or stopping now. No app is named while the pass is only reading files or swapping code.
        """
        if not self.queue.pass_running:
            return
        busy = [f"'{key}'" for key in self.registry.transitioning_app_keys()]
        self.logger.info(
            "The %s is waiting for the app changes in progress%s",
            what,
            f" (starting or stopping: {', '.join(busy)})" if busy else "",
        )

    async def _stop_names(self, app_key: str, names: Collection[str], *, outcomes: ActionOutcomes) -> None:
        """Stop the tracked instances ``names``, recording each one's outcome. Only a pass calls this.

        Running instances stay registered through their teardown: ``shutdown_instance`` writes STOPPED
        for each one once its teardown has finished, so readers never see a STOPPED placeholder while
        ``on_shutdown`` still runs. A name holding only a failure has no teardown, so it is discarded up front.
        """
        try:
            live = self.registry.get_live_apps(app_key)
            for name in names:
                if name not in live:
                    await self.set_app_status(app_key, name, STOPPED)
                    outcomes.succeeded(name, CLEARED_FAILURE_REASON)
            await self.shutdown_instances([live[name] for name in names if name in live], outcomes=outcomes)
        except Exception as exc:
            self.logger.error("Failed to stop app %s:\n%s", app_key, get_short_traceback())
            outcomes.fail_undecided(failure_reason(exc), names)
        for name in names:
            # Process exit can flag an instance meanwhile. Its work may still be running, so it is never reported
            # stopped (spec 140 D3). One this stop flagged keeps its failure (``ActionOutcomes``).
            if (refusal := self.registry.refusal_reason(app_key, name)) is not None:
                outcomes.refused(name, refusal)

    async def _start_names(
        self,
        app_key: str,
        names: Collection[str],
        *,
        inputs: "dict[str, InstanceInputs]",
        outcomes: ActionOutcomes,
    ) -> None:
        """Create the configured instances ``names`` and initialize them in turn. Only a pass calls this.

        A name the stop before this flagged needs-restart is refused. A failure is recorded on the instance and in
        ``outcomes``, and never raised, so one app can't end the pass for the others.
        """
        app_manifest = self.registry.get_manifest(app_key)
        if app_manifest is None:
            return
        to_create: list[str] = []
        for name in names:
            if (refusal := self.registry.refusal_reason(app_key, name)) is None:
                to_create.append(name)
                continue
            outcomes.refused(name, refusal)
            # What it was refused for, so the next pass doesn't refuse the same change again.
            self.registry.set_inputs(app_key, name, inputs[name], self.current_env_values(app_key).get(name))
        if not to_create:
            return

        try:
            self.logger.debug("Creating instances %s of app %s", to_create, app_key)
            # Loaded first because current_env_values() finds nothing for a class that isn't. Reading the values before
            # the configs are built means an edit saved in between shows as a change at the next refresh.
            self.factory.load_class(app_key, app_manifest)
            env_values = self.current_env_values(app_key)
            results = self.factory.create_instances(app_key, app_manifest, to_create, outcomes=outcomes)
            created = await self._record_created(
                app_key, results, inputs=inputs, env_values=env_values, outcomes=outcomes
            )
            live = self.registry.get_live_apps(app_key)
            starts_whole_app = (inputs.keys() | live.keys()) <= set(names)
            if starts_whole_app:
                # Its stored rows can be reconciled at once.
                if created:
                    await self.initialize_instances(app_key, live, app_manifest, only_names=created, outcomes=outcomes)
                return
            # A sibling this pass didn't start keeps its rows as they are: reconcile one name at a time.
            for name in to_create:
                if name in created and name in live:
                    await self.initialize_instances(
                        app_key, {name: live[name]}, app_manifest, instance_name=name, outcomes=outcomes
                    )
        except Exception as exc:
            self.logger.error("Failed to start app %s:\n%s", app_key, get_short_traceback())
            outcomes.fail_undecided(failure_reason(exc), names)

    async def _record_created(
        self,
        app_key: str,
        results: "dict[str, App[AppConfig] | Exception]",
        *,
        inputs: "dict[str, InstanceInputs]",
        env_values: "Mapping[str, EnvValues | None]",
        outcomes: ActionOutcomes,
    ) -> set[str]:
        """Write each factory result's status and inputs: NOT_STARTED registers a new ``App``, FAILED an exception.

        A name flagged needs-restart since ``_start_names`` checked is refused, and its ``App`` is never
        registered or initialized: the registry would drop the write, leaving the ``App`` to run unregistered. Process
        exit flags names without waiting for the pass, and each write here awaits its event send, so a later name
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
                self.registry.set_inputs(app_key, name, inputs[name], env_values.get(name))
            elif (refusal := self.registry.refusal_reason(app_key, name)) is not None:
                outcomes.refused(name, refusal)
            else:
                if result.debug_capture != (captured := self.registry.is_debug_captured(app_key, name)):
                    result.set_debug_capture(captured)
                await self.set_app_status(app_key, name, NOT_STARTED, app=result)
                self.registry.set_inputs(app_key, name, inputs[name], env_values.get(name))
                registered.add(name)
        return registered
