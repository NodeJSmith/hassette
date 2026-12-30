"""Nested configuration model groups for HassetteConfig.

Each class groups a logical subset of configuration fields. All inherit
``ExcludeExtrasMixin`` and ``BaseModel`` (not ``BaseSettings``) so Pydantic
initialises them as sub-models, not independent settings roots.
"""

import json
import math
import os
from functools import partial
from logging import getLogger
from pathlib import Path
from typing import Annotated, Any

from hassette_wire import LogLevel
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    PositiveFloat,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from hassette.config.build import default_apps_dir
from hassette.config.classes import AppManifest, ExcludeExtrasMixin
from hassette.config.helpers import (
    DEFAULT_LOG_LEVEL,
    coerce_log_level,
    is_json_object,
    log_level_default_factory,
)
from hassette.config.setting_ui import SettingGroup, setting_ui
from hassette.logging_ import RESERVED_EXTRA_LOGGER_NAMES, LogFormat
from hassette.types.enums import BlockingIOBehavior
from hassette.types.types import RawAppDict
from hassette.utils.aiosqlite_utils import SQLITE_BUSY_TIMEOUT_MS

LOGGER = getLogger(__name__)
SHUTDOWN_TIMEOUT_SECONDS = 10
"""Default for ``LifecycleConfig.shutdown_timeout_seconds``: the bound on each shutdown hook."""

SESSION_FINALIZE_TIMEOUT_SECONDS = SQLITE_BUSY_TIMEOUT_MS / 1000
"""Fixed cap on writing the session's final record in the foundation shutdown stage."""

SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 5
"""Fixed cap on draining the database write queue in the foundation shutdown stage."""

SYNC_EXECUTOR_JOIN_TIMEOUT_SECONDS = 10.0
"""Fixed join-or-interrupt budget for sync-handler worker threads at shutdown (HA's
``EXECUTOR_SHUTDOWN_TIMEOUT``)."""

EXECUTOR_FLUSH_TIMEOUT_SECONDS = SHUTDOWN_DRAIN_TIMEOUT_SECONDS
"""Cap on the command executor's final flush of queued execution records at shutdown, the first step of the
foundation stage: the database write-queue drain's cap, the step that persists what the flush hands it."""

FOUNDATION_SHUTDOWN_BUDGET_SECONDS = (
    EXECUTOR_FLUSH_TIMEOUT_SECONDS
    + SESSION_FINALIZE_TIMEOUT_SECONDS
    + SHUTDOWN_DRAIN_TIMEOUT_SECONDS
    + SYNC_EXECUTOR_JOIN_TIMEOUT_SECONDS
)
"""Fixed budget of the foundation shutdown stage, the sum of its sequential steps' caps: the command
executor's flush, the session finalize, the write-queue drain, and the worker-thread join. The stop stage gets
``total_shutdown_timeout_seconds`` minus this."""


LogLevelAnnotation = Annotated[LogLevel, BeforeValidator(partial(coerce_log_level, fallback=DEFAULT_LOG_LEVEL))]
APP_REQUIRED_KEYS = RawAppDict.__required_keys__
DERIVED_FIELDS = frozenset({"apps", "manifests"})
"""`AppsConfig` fields that hold derived data: apps are written as tables beside the settings, not under these."""
DEFAULT_WEB_API_PORT = 8126


def validate_positive_or_none(value: Any) -> float | None:
    """Validate that a timeout value is None or a positive number."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("timeout must be None or a positive number")
    val = float(value)
    if not math.isfinite(val) or val <= 0:
        raise ValueError("timeout must be None or a positive number")
    return val


PositiveTimeoutOrNone = Annotated[float | None, BeforeValidator(validate_positive_or_none)]


class WebSocketConfig(ExcludeExtrasMixin, BaseModel):
    """WebSocket connection and timeout settings.

    Reconnect pacing is fixed, not configurable: see ``hassette.core.websocket.reconnect``. The
    authentication, response, total and cleanup timeouts are module constants in
    ``hassette.core.websocket.service`` and ``hassette.core.websocket.io``.
    """

    connection_timeout_seconds: int = Field(
        default=5,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.HOME_ASSISTANT, "Connection time limit", unit="seconds"),
    )
    """How long Hassette waits for the connection to Home Assistant to open."""

    heartbeat_interval_seconds: int = Field(
        default=30,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.HOME_ASSISTANT, "Connection check interval", unit="seconds"),
    )
    """How often Hassette pings Home Assistant to keep the connection open."""


class LoggingConfig(ExcludeExtrasMixin, BaseModel):
    """Logging level, format, queue, persistence, and per-service log-level settings."""

    log_level: LogLevelAnnotation = Field(
        default=DEFAULT_LOG_LEVEL, json_schema_extra=setting_ui(SettingGroup.LOGS, "Log level")
    )
    """The least important kind of message Hassette logs."""

    log_format: LogFormat = Field(default="auto", json_schema_extra=setting_ui(SettingGroup.LOGS, "Console log format"))
    """How log lines look in the console.

    ``"auto"`` detects TTY vs pipe automatically. ``"console"`` forces colored human-readable output.
    ``"compact"`` is the console format with a time-only timestamp and no level padding, for narrow viewers such
    as the add-on's Log tab; ``"auto"`` never picks it. ``"json"`` forces one-JSON-object-per-line output.
    """

    log_queue_max: int = Field(default=2000, ge=1, json_schema_extra=setting_ui(SettingGroup.LOGS, "Log queue size"))
    """How many log lines can wait to be written before new ones are dropped."""

    log_retention_days: int = Field(
        default=30, ge=1, json_schema_extra=setting_ui(SettingGroup.LOGS, "Keep logs for", unit="days")
    )
    """How long saved log lines are kept.

    Must be <= database.retention_days.
    """

    database_service: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Database log level", at_default="Same as log level"),
    )
    """The log level for the database.

    Defaults to log_level.
    """

    bus_service: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Event bus log level", at_default="Same as log level"),
    )
    """The log level for event delivery.

    Defaults to log_level.
    """

    scheduler_service: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Scheduler log level", at_default="Same as log level"),
    )
    """The log level for the scheduler.

    Defaults to log_level.
    """

    app_handler: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "App loading log level", at_default="Same as log level"),
    )
    """The log level for app loading and the integration.

    Defaults to log_level.
    """

    web_api: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Web API log level", at_default="Same as log level"),
    )
    """The log level for the web UI and API.

    Defaults to log_level.
    """

    websocket: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(
            SettingGroup.LOGS, "Home Assistant connection log level", at_default="Same as log level"
        ),
    )
    """The log level for the Home Assistant connection.

    Defaults to log_level.
    """

    file_watcher: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "File watching log level", at_default="Same as log level"),
    )
    """The log level for file watching.

    Defaults to log_level.
    """

    task_bucket: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Background task log level", at_default="Same as log level"),
    )
    """The log level for background tasks.

    Defaults to log_level.
    """

    command_executor: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "Run recording log level", at_default="Same as log level"),
    )
    """The log level for running and recording handlers and jobs.

    Defaults to log_level.
    """

    apps: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "App log level", at_default="Same as log level"),
    )
    """The log level for apps that don't set their own.

    Defaults to log_level.
    """

    state_proxy: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(SettingGroup.LOGS, "State cache log level", at_default="Same as log level"),
    )
    """The log level for the cache of entity states.

    Defaults to log_level.
    """

    api: LogLevelAnnotation = Field(
        default_factory=log_level_default_factory,
        json_schema_extra=setting_ui(
            SettingGroup.LOGS, "Home Assistant requests log level", at_default="Same as log level"
        ),
    )
    """The log level for requests to Home Assistant.

    Defaults to log_level.
    """

    extra_loggers: tuple[Annotated[str, StringConstraints(min_length=1, pattern=r".*\S.*")], ...] = Field(
        default_factory=tuple, json_schema_extra=setting_ui(SettingGroup.LOGS, "Extra loggers", unset="None")
    )
    """Other Python loggers whose messages Hassette logs as its own.

    Use this to opt an app author's own package logger (e.g. ``logging.getLogger("my_app.notify")``) into
    structured console output, WebSocket log capture, and DB persistence, without renaming it
    into the ``hassette.`` namespace.

    Each named logger is reset the same way the ``hassette`` logger is: existing handlers and
    filters on it are cleared before Hassette's own handler is attached. If you configure a
    third-party logger that already has its own handler (e.g. a library-installed
    ``FileHandler``), that handler is removed.

    An empty or whitespace-only name is rejected — ``logging.getLogger("")`` returns the root
    logger, not a no-op, and (e.g. from a stray comma in a TOML array) would silently reroute
    the root logger through Hassette's pipeline, double-logging every propagating logger in the
    process. ``"root"`` is rejected for the identical reason — ``logging.getLogger("root")`` is
    stdlib's special case for that same root logger object, not a distinctly-named one.
    ``"hassette"`` and ``"py.warnings"`` are also rejected: both are already managed outright by
    Hassette's own logging setup, and reconfiguring them here would silently override wiring the
    framework depends on (see ``reject_reserved_logger_name`` below).
    """

    @field_validator("extra_loggers")
    @classmethod
    def reject_reserved_logger_name(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject a name that either aliases the root logger or that Hassette already manages.

        ``"root"`` (``hassette.logging_.RESERVED_EXTRA_LOGGER_NAMES``) resolves to the same
        object as the process's root logger — the same stdlib special case that makes an empty
        string do this too (see the field docstring above) — so adopting it would clear the root
        logger's handlers and route every propagating logger through Hassette's pipeline, not
        just reconfigure one named logger.

        ``"hassette"`` and ``"py.warnings"`` are reset and wired by
        ``enable_basic_logging()``/``LoggingService`` regardless of this setting. ``py.warnings``
        in particular is fixed at ``WARNING`` independent of ``log_level`` so that
        ``HassetteBlockingIOWarning`` capture can't be silently disabled by raising
        ``log_level`` — letting it back in through ``extra_loggers`` would reintroduce exactly
        that footgun.
        """
        reserved = RESERVED_EXTRA_LOGGER_NAMES.intersection(value)
        if reserved:
            names = ", ".join(sorted(reserved))
            raise ValueError(
                f'extra_loggers may not contain {names} — reserved ("root" aliases the process\'s '
                'root logger; "hassette"/"py.warnings" are already managed by Hassette\'s own logging setup)'
            )
        return value

    all_hass_events: bool = Field(
        default=False, json_schema_extra=setting_ui(SettingGroup.LOGS, "Log every Home Assistant event")
    )
    """Whether debug logs include every event Home Assistant sends.

    Should be used sparingly.
    """

    all_hassette_events: bool = Field(
        default=False, json_schema_extra=setting_ui(SettingGroup.LOGS, "Log every Hassette event")
    )
    """Whether debug logs include every event from Hassette and your apps.

    Should be used sparingly.
    """


class LifecycleConfig(ExcludeExtrasMixin, BaseModel):
    """Startup, shutdown, and per-operation timeout settings for the resource lifecycle."""

    startup_timeout_seconds: int = Field(
        default=30, gt=0, json_schema_extra=setting_ui(SettingGroup.HASSETTE, "Startup time limit", unit="seconds")
    )
    """How long each stage of startup can take before Hassette gives up.

    Must be >= app_startup_timeout_seconds since AppHandler readiness waits for app bootstrap.
    """

    app_startup_timeout_seconds: int = Field(
        default=20, gt=0, json_schema_extra=setting_ui(SettingGroup.APPS, "App startup time limit", unit="seconds")
    )
    """How long an app can take to start before Hassette gives up on it."""

    shutdown_timeout_seconds: float = Field(
        default=SHUTDOWN_TIMEOUT_SECONDS,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.HASSETTE, "Shutdown step time limit", unit="seconds"),
    )
    """How long each shutdown step, including an app's on_shutdown, can run before it's cancelled.

    Closing an app's store gets the same limit. Both are shortened when their stage has less time left.
    """

    total_shutdown_timeout_seconds: float = Field(
        default=45,
        gt=FOUNDATION_SHUTDOWN_BUDGET_SECONDS,
        json_schema_extra=setting_ui(SettingGroup.HASSETTE, "Total shutdown time limit", unit="seconds"),
    )
    """The longest the whole shutdown of Hassette can take.

    The foundation stage (command executor flush, session finalize, database and worker threads) keeps a fixed
    budget; everything else stops within the rest, and so does each runtime app stop or reload. Your supervisor's
    stop grace period must exceed this.
    """

    sync_executor_max_workers: int = Field(
        default_factory=lambda: min(32, (os.cpu_count() or 1) + 4),
        ge=1,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Threads for sync handlers"),
    )
    """How many sync handlers and jobs can run at the same time.

    Defaults to min(32, CPU count + 4).
    """

    sync_executor_saturation_warn_threshold: float = Field(
        default=0.75, ge=0.0, le=1.0, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Busy threads warning level")
    )
    """The share of sync handler threads, from 0 to 1, that must be busy before Hassette logs a warning.

    Independent from command_executor_capacity_warn_threshold — the two govern different subsystems (thread-pool
    occupancy vs. per-entity write-queue depth) and may be tuned separately.
    """

    sync_executor_saturation_warn_rate_limit_seconds: float = Field(
        default=30.0,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Busy threads warning gap", unit="seconds"),
    )
    """The shortest time between two warnings about busy threads.

    Raising this above the internal 30s probe cadence delays, but does not eliminate, probe-triggered warnings
    during sustained pool starvation.
    """

    command_executor_capacity_warn_threshold: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        json_schema_extra=setting_ui(SettingGroup.HISTORY, "Full run queue warning level"),
    )
    """The share of the run record queue, from 0 to 1, that must be full before Hassette logs a warning.

    Independent from sync_executor_saturation_warn_threshold — see there for why the two are not shared.
    """

    command_executor_capacity_warn_rate_limit_seconds: float = Field(
        default=30.0,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.HISTORY, "Full run queue warning gap", unit="seconds"),
    )
    """The shortest time between two warnings about a full run record queue."""

    event_handler_timeout_seconds: PositiveTimeoutOrNone = Field(
        default=600.0,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Handler time limit", unit="seconds", unset="No limit"),
    )
    """How long a handler can run before it's cancelled, unless it sets its own limit.

    ``None`` disables the default timeout. Individual listeners can override via ``timeout=`` or
    ``timeout_disabled=True``.
    """

    max_concurrent_dispatches: int = Field(
        default=50, ge=1, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Handlers running at once")
    )
    """How many handlers can run at the same time before new events wait.

    The bus fans an event out to one task per matching listener. Without a bound, a state
    storm hitting many listeners spawns unbounded tasks and can exhaust memory and the event
    loop. When this many handlers are already in flight, the bus waits for a slot before
    spawning more — that wait propagates back through the inbound event channel to the
    Home Assistant WebSocket reader (true backpressure).

    A running handler holds its slot until it returns or hits ``event_handler_timeout_seconds``,
    so a slow handler can stall dispatch up to that timeout. A handler waiting in ``Bus.wait_for``
    doesn't count, even if it does other work while a task it started waits, and neither does a
    trigger waiting its turn behind a running handler. They continue as soon as their wait ends,
    so more handlers than this can be running after many waits end together. Read once at startup; changing it
    requires a restart.
    """

    error_handler_timeout_seconds: PositiveTimeoutOrNone = Field(
        default=5.0,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Error handler time limit", unit="seconds", unset="No limit"),
    )
    """How long an error handler can run before it's cancelled.

    ``None`` disables the default timeout.
    """

    run_sync_timeout_seconds: PositiveFloat = Field(
        default=6.0, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Blocking call time limit", unit="seconds")
    )
    """How long sync code waits for a call to Hassette before giving up."""

    task_cancellation_timeout_seconds: PositiveFloat = Field(
        default=5.0, json_schema_extra=setting_ui(SettingGroup.HASSETTE, "Task cancel time limit", unit="seconds")
    )
    """How long Hassette waits for background tasks to stop before moving on."""


class AppsConfig(ExcludeExtrasMixin, BaseModel):
    """App directory and unconfigured-app warning settings; each app entry is a table beside them.

    In TOML, app definitions live alongside these settings under ``[hassette.apps]``:

    .. code-block:: toml

        [hassette.apps]
        directory = "apps"

        [hassette.apps.my_app]
        filename = "my_app.py"
        class_name = "MyApp"

    The ``model_validator`` separates known config fields from app-definition
    dicts so both coexist in the same TOML section.
    """

    warn_unconfigured: bool = Field(
        default=True, json_schema_extra=setting_ui(SettingGroup.APPS, "Warn about unused apps")
    )
    """Whether startup warns about app classes in the apps folder that your config doesn't use.

    The scan parses files without importing them and skips virtualenv, cache, version-control, and vendored-
    package directories.
    """

    manifests: SkipJsonSchema[dict[str, AppManifest]] = Field(default_factory=dict)
    """Validated app manifests, keyed by app name. Derived from `apps` at startup, never an input."""

    apps: SkipJsonSchema[dict[str, RawAppDict]] = Field(default_factory=dict)
    """Raw configuration for Hassette apps, keyed by app name. Filled from the app tables written under
    ``[hassette.apps]`` (see `extract_app_definitions`), never an input itself."""

    # <config home>/apps during a config build (see hassette.config.build), else ./apps
    directory: Path = Field(
        default_factory=default_apps_dir, json_schema_extra=setting_ui(SettingGroup.APPS, "Apps folder")
    )
    """The folder Hassette loads your apps from.

    Absolute, or relative to the config file that sets it. Defaults to ``apps`` in the config home:
    ``config_dir`` when it is set explicitly, else ``/config`` if it
    exists, else the working directory.
    """

    def as_input(self) -> dict[str, Any]:
        """Return this config in the shape the constructor accepts: settings, then each app as its own entry.

        A dump carries the derived `apps` and `manifests` fields, which the constructor rejects as input.
        """
        settings = self.model_dump(exclude=DERIVED_FIELDS)
        return {**settings, **self.apps}

    @model_validator(mode="before")
    @classmethod
    def extract_app_definitions(cls, data: Any) -> Any:
        """Separate app definitions (dicts, or JSON-object strings from env vars) from known config fields."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        known = set(cls.model_fields)
        for derived in DERIVED_FIELDS:
            if derived in data:
                raise ValueError(
                    f"{derived!r} isn't a setting: write each app as its own table under [hassette.apps], "
                    f"such as [hassette.apps.my_app]."
                )
        app_defs: dict[str, Any] = {}
        for key in list(data):
            if key in known:
                if isinstance(data[key], dict):
                    raise ValueError(
                        f"App name {key!r} conflicts with a reserved config field. "
                        f"Reserved names: {sorted(known - DERIVED_FIELDS)}. "
                        f"Rename the app in your configuration."
                    )
                continue
            value = data[key]
            # An env var (process or .env) defines a whole app as one JSON object: HASSETTE__APPS__<KEY>='{...}'
            if isinstance(value, str) and is_json_object(value):
                value = json.loads(value)
            if is_app_entry(key, value):
                del data[key]
                app_defs[key] = value
        if app_defs:
            data["apps"] = app_defs
        return data

    @field_validator("apps", mode="before")
    @classmethod
    def remove_incomplete_apps(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Remove any apps that are missing required fields before validation."""
        missing_required = {k: v for k, v in value.items() if isinstance(v, dict) and not APP_REQUIRED_KEYS.issubset(v)}
        if missing_required:
            LOGGER.warning(
                "The following apps are missing required keys (%s) and will be ignored: %s",
                ", ".join(sorted(APP_REQUIRED_KEYS)),
                list(missing_required.keys()),
            )
        return {k: v for k, v in value.items() if k not in missing_required}


def is_app_key(key: str) -> bool:
    """Report whether `key` under ``[hassette.apps]`` is an app's name rather than an `AppsConfig` setting."""
    return key not in AppsConfig.model_fields


def is_app_entry(key: str, value: object) -> bool:
    """Report whether `key` and `value` under ``[hassette.apps]`` are an app definition: an app name with a table."""
    return is_app_key(key) and isinstance(value, dict)


class SchedulerConfig(ExcludeExtrasMixin, BaseModel):
    """Scheduler threshold and job-timeout settings."""

    behind_schedule_threshold_seconds: PositiveFloat = Field(
        default=5.0, json_schema_extra=setting_ui(SettingGroup.SCHEDULER, "Late job warning after", unit="seconds")
    )
    """How late a job can start before Hassette logs that it's behind schedule."""

    job_timeout_seconds: PositiveTimeoutOrNone = Field(
        default=600.0,
        json_schema_extra=setting_ui(SettingGroup.SCHEDULER, "Job time limit", unit="seconds", unset="No limit"),
    )
    """How long a job can run before it's cancelled, unless it sets its own limit.

    ``None`` disables the default timeout. Individual jobs can override via ``timeout=`` or
    ``timeout_disabled=True``.
    """


class FileWatcherConfig(ExcludeExtrasMixin, BaseModel):
    """File watcher enable/disable setting."""

    watch_files: bool = Field(default=True, json_schema_extra=setting_ui(SettingGroup.APPS, "Watch files"))
    """Whether Hassette notices when app or config files change, in dev mode or with production reload on."""


class BlockingIODetectionConfig(ExcludeExtrasMixin, BaseModel):
    """Blocking-call detection settings for the shared event loop.

    Controls the two-tier detection system: Tier 1 (always-on responsiveness watchdog, which
    catches any loop stall, including CPU-bound work) and Tier 2 (call-site interception of
    known blocking I/O primitives, dev-default / prod-opt-in).
    """

    behavior: BlockingIOBehavior | None = Field(
        default=None, json_schema_extra=setting_ui(SettingGroup.EVENTS, "When code blocks Hassette", unset="Warn")
    )
    """What happens when an app's code holds up everything else: ignore it, warn, or raise an error.

    When ``None`` (default), the effective behavior is ``"warn"``. Per-app ``AppConfig.blocking_io_behavior``
    overrides this when set. Set to ``"ignore"`` to suppress detection globally, or ``"error"`` to escalate via
    ``filterwarnings("error")``.
    """

    watchdog_enabled: bool = Field(default=True, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Watch for freezes"))
    """Whether Hassette notices when it freezes because one piece of code holds everything up.

    Defaults to True.
    """

    lag_threshold_seconds: float = Field(
        default=0.1,
        gt=0,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Freeze length that counts", unit="seconds"),
    )
    """The shortest freeze that Hassette records.

    Defaults to 100ms — brief stalls under this threshold are not reported.
    """

    min_events: int = Field(
        default=2, ge=1, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Freezes before a report")
    )
    """How many times the same code must cause a freeze before it's reported.

    Defaults to 2 — a single stray stall is evidence, not proof, so it stays hidden until it recurs. Set to 1 to
    report every stall. Tier 2 findings are exact and are never gated.
    """

    capture_stack_on_block: bool = Field(
        default=True, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Record where a freeze happened")
    )
    """Whether Hassette saves what was running during a bad freeze.

    Defaults to True. Set to False to reduce overhead on low-memory systems.
    """

    deep_detection_enabled: bool | None = Field(
        default=None,
        json_schema_extra=setting_ui(SettingGroup.EVENTS, "Catch blocking calls as they happen", unset="Automatic"),
    )
    """Whether Hassette intercepts known blocking calls and names each one.

    Unset, it's on in dev mode, or in production if you allow it there.

    When ``None`` (default), follows ``dev_mode``: enabled in dev, disabled in production unless
    ``allow_deep_detection_in_prod`` is set. Set explicitly to ``True`` or ``False`` to override the dev_mode
    default.
    """

    allow_deep_detection_in_prod: bool = Field(
        default=False, json_schema_extra=setting_ui(SettingGroup.EVENTS, "Catch blocking calls in production")
    )
    """Whether blocking calls are also intercepted when dev mode is off.

    When True, Tier 2 call-site interception is active even when ``dev_mode`` is False, without also setting
    ``deep_detection_enabled``. An explicit ``deep_detection_enabled=False`` still disables Tier 2. Mirrors
    ``allow_reload_in_prod`` semantics. Defaults to False.
    """
