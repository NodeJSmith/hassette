"""AppLifecycleService — owns app lifecycle orchestration and change handling."""

import asyncio
import typing

from hassette_wire import LogLevel

from hassette.config.models import FOUNDATION_SHUTDOWN_BUDGET_SECONDS
from hassette.core.app_lifecycle.change_reconciler import AppChangeReconcilerMixin
from hassette.core.app_lifecycle.config_state import AppConfigStateMixin
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.core.app_lifecycle.instances import AppInstanceLifecycleMixin
from hassette.core.app_lifecycle.pass_queue import PassQueue
from hassette.core.app_lifecycle.registration_reconciler import AppRegistrationReconcilerMixin
from hassette.core.app_lifecycle.start_stop import AppStartStopMixin
from hassette.resources.base import Resource
from hassette.resources.lifecycle import mark_ready

if typing.TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.app_lifecycle.bootstrap_coordinator import AppBootstrapCoordinator
    from hassette.core.app_lifecycle.registry import AppRegistry


class AppLifecycleService(
    AppInstanceLifecycleMixin,
    AppStartStopMixin,
    AppChangeReconcilerMixin,
    AppConfigStateMixin,
    AppRegistrationReconcilerMixin,
    Resource,
):
    """Runs the app passes, and sends the events that report what they changed.

    Every start, stop and reload is a request to the pass (``AppChangeReconcilerMixin``), which
    ``AppHandler``'s serve task runs.

    Owns:
        - ``AppFactory`` (plain utility, created internally)

    Receives:
        - ``AppRegistry`` (shared reference from AppHandler)
    """

    registry: "AppRegistry"
    """Shared registry for tracking app state (owned by AppHandler)."""

    factory: AppFactory
    """Factory for creating app instances."""

    queue: PassQueue
    """The work waiting for the next pass."""

    def __init__(
        self,
        hassette: "Hassette",
        *,
        parent: Resource | None = None,
        registry: "AppRegistry",
    ) -> None:
        super().__init__(hassette, parent=parent)

        self.registry = registry
        self.factory = AppFactory(hassette, self.registry)
        self.queue = PassQueue()
        self._bootstrapped = asyncio.Event()
        self._announced_only_apps: tuple[set[str], set[str]] | None = None

    async def on_initialize(self) -> None:
        """Signal readiness immediately — no dependencies to wait for."""
        mark_ready(self, reason="AppLifecycleService initialized")

    @property
    def config_log_level(self) -> LogLevel:
        """Return the app handler's configured log level (``logging.app_handler``)."""
        return self.hassette.config.logging.app_handler

    @property
    def startup_timeout(self) -> int:
        """Timeout in seconds for app instance initialization."""
        return self.hassette.config.lifecycle.app_startup_timeout_seconds

    @property
    def entry_deadline_seconds(self) -> float:
        """Length of an instance stop's entry deadline: the stop stage's length at process exit."""
        return self.hassette.config.lifecycle.total_shutdown_timeout_seconds - FOUNDATION_SHUTDOWN_BUDGET_SECONDS

    @property
    def bootstrap_coordinator(self) -> "AppBootstrapCoordinator":
        """The coordinator that gates app starts until initial bootstrap is released."""
        return self.hassette.app_bootstrap_coordinator
