from logging import Logger, getLogger
from typing import TYPE_CHECKING, ClassVar, Generic, cast, final

from hassette_wire import LogAuthor, LogLevel, SourceTier
from whenever import ZonedDateTime

from hassette.api import Api
from hassette.bus import Bus
from hassette.cache import AsyncCache, CacheProtocol
from hassette.cache.paths import CACHE_DB_FILENAME, CACHE_DIR_NAME
from hassette.config.classes import AppManifest, resolve_instance_name
from hassette.conversion import StateRegistry, TypeRegistry
from hassette.integration import Integration
from hassette.logging_ import LogIdentity, set_logger_identity
from hassette.resources.base import FinalMeta, Resource
from hassette.scheduler import Scheduler
from hassette.state_manager import StateManager
from hassette.types import AppConfigT
from hassette.types.enums import ResourceRole
from hassette.utils import date_utils

from .app_config import AppConfig
from .utils import get_app_config_class

if TYPE_CHECKING:
    from hassette import Hassette

APP_LOGGER_PREFIX = "hassette.apps"

DEBUG_CAPTURE_ENDS = "It ends at `hassette app debug %s off` or a hassette restart."
"""How debug capture ends, worded for the WARNINGs that announce it; ``%s`` is the app key."""

_APP_PUBLIC_API: frozenset[str] = frozenset(
    {
        "logger",
        "api",
        "scheduler",
        "bus",
        "integration",
        "states",
        "app_config",
        "instance_name",
        "unique_name",
        "now",
        "on_initialize",
        "on_shutdown",
        "before_initialize",
        "after_initialize",
        "before_shutdown",
        "after_shutdown",
        "task_bucket",
        "cache",
        "cache_key",
        "is_ready",
        "wait_ready",
        "state_registry",
        "type_registry",
    }
)
"""App-author API allowlist — see design/specs/010-lifecycle-extraction/design.md.

`App.__dir__` returns only these names, hiding the framework-internal names
(lifecycle state transitions, child-resource wiring, readiness signaling) that
Resource and LifecycleMixin otherwise expose.
"""

_APPSYNC_HOOKS: frozenset[str] = frozenset(
    {
        "before_initialize_sync",
        "on_initialize_sync",
        "after_initialize_sync",
        "before_shutdown_sync",
        "on_shutdown_sync",
        "after_shutdown_sync",
    }
)
"""AppSync's additional app-author-visible sync hooks, layered on top of `_APP_PUBLIC_API`."""


class App(Generic[AppConfigT], Resource, metaclass=FinalMeta):
    """Base class for applications in the Hassette framework.

    This class provides a structure for applications, allowing them to be initialized and managed
    within the Hassette ecosystem. Lifecycle will generally be managed for you via the service status events,
    which send an event to the Bus and set the `status` attribute, based on the app's lifecycle.
    """

    default_cache_ttl: ClassVar[int | None] = None
    """Default TTL (seconds) for this app's cache entries. Falls back to
    ``hassette.config.default_cache_ttl`` when unset, and to no expiration when both are unset."""

    role: ClassVar[ResourceRole] = ResourceRole.APP
    """Role of the resource, e.g. 'App', 'Service', etc."""

    source_tier: ClassVar[SourceTier] = "app"
    """Tier this resource's log lines are attributed to."""

    app_manifest: AppManifest | None
    """Manifest describing this app instance, set at construction from its config section.

    Stored per instance, not on the class: two config sections can point at the same
    App subclass, so each instance carries its own manifest rather than reading a
    class-shared one — otherwise the section loaded last would overwrite display_name
    and enabled for every instance. Mirrors how app_key is stored per instance. None
    only when an App is constructed directly without a manifest; the factory and the
    test harness both pass one.
    """

    app_config_cls: ClassVar[type[AppConfig]]
    """Config class to use for instances of the created app. Configuration from hassette.toml or
    other sources will be validated by this class.

    Set when the subclass is defined, from its generic parameter (`App[MyConfig]` gives `MyConfig`;
    no parameter gives `AppConfig`), so it is available on any imported app class, loaded or not."""

    logger: Logger
    """Logger for the instance."""

    debug_capture: bool
    """Whether debug capture is on for this instance: it and the framework loggers it owns log at ``DEBUG``.

    Framework-supplied: ``AppFactory`` passes it in from the app registry, and ``AppHandler.set_debug_capture``
    changes it on a live instance through `set_debug_capture`. The registry stays the source of truth for the
    status read; this copy is what level resolution reads.
    """

    _lifecycle_logger: Logger
    """Backs ``lifecycle_logger``; built by ``_setup_logger()`` during construction."""

    api: Api
    """API instance for interacting with Home Assistant."""

    scheduler: Scheduler
    """Scheduler instance for scheduled tasks owned by this app."""

    bus: Bus
    """Event bus instance for event handlers owned by this app."""

    states: StateManager
    """States manager instance for accessing Home Assistant states."""

    integration: Integration
    """Buttons, switches, sensors and binary sensors this instance declares to Home Assistant through hass-hassette."""

    app_config: AppConfigT
    """Configuration for this app instance."""

    cache: CacheProtocol
    """Cache instance for storing arbitrary data, scoped to this app instance."""

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        cls.app_config_cls = get_app_config_class(cls)

    def __init__(
        self,
        hassette: "Hassette",
        *,
        app_config: AppConfigT,
        app_key: str,
        app_manifest: AppManifest | None = None,
        api_factory: type[Resource] | None = None,
        parent: Resource | None = None,
        cache: CacheProtocol | None = None,
        debug_capture: bool = False,
    ) -> None:
        # A directly constructed App gets the same name check config loading applies, so an unnamed one fails
        # here instead of sharing a cache directory and logger name with its siblings.
        resolve_instance_name(app_config.instance_name, app_key=app_key)
        # app_config must be set before super().__init__ because unique_name (used by the
        # logger) and owner_framework_log_level (used by the lifecycle logger's level) read app_config
        self.app_config = app_config
        self._app_key = app_key
        self.app_manifest = app_manifest
        # Read by level resolution, which runs inside super().__init__, so it is set first too.
        self.debug_capture = debug_capture
        super().__init__(hassette, parent=parent)
        self.api = cast("Api", self.add_child(api_factory or Api))
        if isinstance(self.api, Api):
            # Only an app's own Api records its writes; a test double such as RecordingApi records nothing.
            self.api.record_writes_for(app_key, self.instance_name)
        self.scheduler = self.add_child(Scheduler)
        self.bus = self.add_child(Bus, priority=0)
        self.states = self.add_child(StateManager)
        self.integration = self.add_child(Integration)
        if debug_capture:
            self._lifecycle_logger.warning(
                "Debug capture is on: this instance and the framework loggers it owns log at DEBUG. %s",
                DEBUG_CAPTURE_ENDS % app_key,
            )

        if cache is not None:
            self.cache = cache
        else:
            db_path = hassette.config.data_dir / self.cache_key / CACHE_DIR_NAME / CACHE_DB_FILENAME
            default_ttl = self.default_cache_ttl
            if default_ttl is None:
                default_ttl = hassette.config.default_cache_ttl
            self.cache = AsyncCache(db_path, default_ttl)

    def __dir__(self) -> list[str]:
        return sorted(_APP_PUBLIC_API)

    @property
    def unique_name(self) -> str:
        """Unique name for the app instance, used for logging and ownership of resources.

        The instance name itself, which config validation keeps unique across every app.
        """
        return self.app_config.instance_name

    def _get_logger_name(self) -> str:
        # A sub-namespace of its own keeps an app named like a framework package (``scheduler``, ``api``)
        # from becoming the parent of that package's module loggers.
        return f"{APP_LOGGER_PREFIX}.{self.unique_name}"

    def _setup_logger(self) -> None:
        super()._setup_logger()
        # Framework-authored and owned by this app: generic lifecycle code writes about the app
        # here instead of on the app's own logger. Its level is the app's framework_log_level, else
        # LoggingConfig.app_handler, never the app's log_level.
        self._lifecycle_logger = getLogger(f"{self.logger.name}.Lifecycle")
        self.apply_lifecycle_log_level()
        set_logger_identity(self._lifecycle_logger, self.owner_log_identity("framework"))

    def apply_lifecycle_log_level(self) -> None:
        """Resolve the lifecycle logger's level and set it."""
        self._lifecycle_logger.setLevel(self.resolve_log_level("framework", self.hassette.config.logging.app_handler))

    def reapply_log_levels(self) -> None:
        """Re-resolve every logger this app owns, its lifecycle logger included."""
        super().reapply_log_levels()
        self.apply_lifecycle_log_level()

    def set_debug_capture(self, enabled: bool) -> None:
        """Turn debug capture on or off for this live instance and re-apply every owned logger's level.

        Framework-internal: ``AppHandler.set_debug_capture`` calls it after updating the registry, and
        ``AppLifecycleService`` calls it to bring a new instance in line with the registry just before registering it.
        """
        self.debug_capture = enabled
        self.reapply_log_levels()

    @property
    def lifecycle_logger(self) -> Logger:
        """Framework-authored logger, owned by this app, that generic lifecycle code writes through."""
        return self._lifecycle_logger

    def owner_log_identity(self, author: LogAuthor) -> LogIdentity:
        """Identity for a logger this app owns: ``author`` plus this app instance as owner."""
        return LogIdentity(author=author, app_key=self.app_key, instance_name=self.instance_name)

    def owner_framework_log_level(self) -> LogLevel | None:
        """Return this app's ``framework_log_level``, or None when unset; ``DEBUG`` while debug capture is on.

        The level for the framework loggers this app owns, not its own logger's level (`config_log_level`).
        """
        if self.debug_capture:
            return "DEBUG"
        return self.app_config.framework_log_level

    @property
    def config_log_level(self) -> LogLevel:
        """Return the app's own log level, falling back to the global ``logging.apps`` level.

        ``DEBUG`` while debug capture is on.
        """
        if self.debug_capture:
            return "DEBUG"
        return self.app_config.log_level or self.hassette.config.logging.apps

    @property
    def app_key(self) -> str:
        """Key for this app in the hassette.toml configuration.

        Set per instance at construction. Two config sections can point at the same
        App subclass, so each instance stores its own key — reading it from a
        class-shared attribute would let the last section loaded clobber it for all.
        """
        return self._app_key

    @property
    def instance_name(self) -> str:
        """Name for the instance of the app. Used for logging and ownership of resources."""
        return self.app_config.instance_name

    @property
    def cache_key(self) -> str:
        """Key used to scope this app instance's cache directory.

        Returns the manifest's explicit ``cache_key`` when set; otherwise defaults to
        ``f"{app_key}/{instance_name}"`` so each app instance gets its own cache directory.
        """
        if self.app_manifest and self.app_manifest.cache_key:
            return self.app_manifest.cache_key
        return f"{self.app_key}/{self.instance_name}"

    @property
    def state_registry(self) -> StateRegistry:
        """State registry for managing state class registrations and conversions."""
        return self.hassette.state_registry

    @property
    def type_registry(self) -> TypeRegistry:
        """Type registry for managing state value type conversions."""
        return self.hassette.type_registry

    def now(self) -> ZonedDateTime:
        """Return the current date and time."""
        return date_utils.now()

    @final
    async def _framework_before_hooks(self) -> None:
        """Initialize the cache (check the file, open connections, create schema).

        Runs before ``before_initialize()`` so the cache is ready no matter how a subclass
        overrides the user lifecycle hooks. An injected non-``AsyncCache`` (e.g. a ``DummyCache``
        in tests) is used as-is.
        """
        if isinstance(self.cache, AsyncCache):
            await self.cache.initialize()

    @final
    async def cleanup(self) -> None:
        """Cleanup resources owned by the instance.

        This method is called during shutdown to close the cache.
        Child cleanup (Bus, Scheduler, etc.) is handled by _finalize_shutdown() propagation,
        not by this method.

        Deliberately does not catch a ``self.cache.close()`` failure -- letting it propagate
        is what lets ``_run_post_hook_shutdown_stage()``'s existing catch-all record a ``FAILED``
        shutdown outcome (it already logs the exception there). Swallowing it here would leave the
        outcome ``DONE`` although the cache never confirmed it closed.
        """
        await super().cleanup()
        await self.cache.close()

    def _force_terminal(self) -> None:
        """Override to also stop the cache's aiosqlite connections synchronously.

        ``_force_terminal()`` intentionally skips ``cleanup()`` (see
        ``Resource._force_terminal()``'s docstring) because production assumes force-terminal is
        nearly always followed by process exit. That assumption does not hold in a long-lived
        process -- notably the test suite -- where a leaked ``aiosqlite.Connection`` instead sits
        open until the garbage collector eventually reclaims it, firing an unraisable-exception
        warning attributed to whichever test happens to be running at that moment.
        """
        if isinstance(self.cache, AsyncCache):
            self.cache.force_close()
        super()._force_terminal()


class AppSync(App[AppConfigT]):
    """Synchronous adapter for App."""

    def __dir__(self) -> list[str]:
        return sorted(_APP_PUBLIC_API | _APPSYNC_HOOKS)

    @final
    async def before_initialize(self) -> None:
        """Optional: prepare to accept new work, allocate sockets, queues, temp files, etc."""
        await self.task_bucket.run_in_thread(self.before_initialize_sync)

    @final
    async def on_initialize(self) -> None:
        """Primary hook: perform your own initialization (sockets, queues, temp files…)."""
        await self.task_bucket.run_in_thread(self.on_initialize_sync)

    @final
    async def after_initialize(self) -> None:
        """Optional: finalize initialization, signal readiness, etc."""
        await self.task_bucket.run_in_thread(self.after_initialize_sync)

    @final
    async def before_shutdown(self) -> None:
        """Optional: stop accepting new work, signal loops to wind down, etc."""
        await self.task_bucket.run_in_thread(self.before_shutdown_sync)

    @final
    async def on_shutdown(self) -> None:
        """Primary hook: release your own stuff (sockets, queues, temp files…)."""
        await self.task_bucket.run_in_thread(self.on_shutdown_sync)

    @final
    async def after_shutdown(self) -> None:
        """Optional: last-chance actions after on_shutdown, before cleanup/STOPPED."""
        await self.task_bucket.run_in_thread(self.after_shutdown_sync)

    def before_shutdown_sync(self) -> None:
        """Optional: stop accepting new work, signal loops to wind down, etc."""

    def on_shutdown_sync(self) -> None:
        """Primary hook: release your own stuff (sockets, queues, temp files…)."""

    def after_shutdown_sync(self) -> None:
        """Optional: last-chance actions after on_shutdown, before cleanup/STOPPED."""

    def before_initialize_sync(self) -> None:
        """Optional: prepare to accept new work, allocate sockets, queues, temp files, etc."""

    def on_initialize_sync(self) -> None:
        """Primary hook: perform your own initialization (sockets, queues, temp files…)."""

    def after_initialize_sync(self) -> None:
        """Optional: finalize initialization, signal readiness, etc."""

    @final
    def initialize_sync(self) -> None:
        """Use on_initialize_sync instead."""
        raise NotImplementedError("Use on_initialize_sync instead.")

    @final
    def shutdown_sync(self) -> None:
        """Use on_shutdown_sync instead."""
        raise NotImplementedError("Use on_shutdown_sync instead.")
