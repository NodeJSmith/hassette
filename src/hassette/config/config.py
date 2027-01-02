import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from logging import getLogger
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from hassette_wire import HassettePart
from pydantic import (
    AliasChoices,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
)
from whenever import Instant

from hassette import context as ctx
from hassette.config.app_entries import clean_app
from hassette.config.build import ACTIVE_BUILD, ConfigBuild, TomlTable, default_build_data_dir, open_build
from hassette.config.checks import (
    check_config_dir_not_in_files,
    check_env_overrides_of_instance_blocks,
    check_explicit_locations,
    check_unknown_keys,
)
from hassette.config.classes import AppManifest, ExcludeExtrasMixin, default_store_key, unsafe_store_path_reason
from hassette.config.database_models import DatabaseConfig
from hassette.config.defaults import get_defaults_dict
from hassette.config.helpers import filter_paths_to_unique_existing, get_dev_mode
from hassette.config.locations import (
    ENV_NESTED_DELIMITER,
    SETTINGS_ENV_PREFIX,
    ConfigLocations,
    FileList,
    default_config_dir,
    local_overlay_paths,
    resolve_locations,
)
from hassette.config.models import (
    AppsConfig,
    BlockingIODetectionConfig,
    FileWatcherConfig,
    LifecycleConfig,
    LoggingConfig,
    SchedulerConfig,
    WebSocketConfig,
)
from hassette.config.provenance import Provenance, SettingLayer
from hassette.config.setting_ui import setting_ui
from hassette.config.sources import (
    FileDotEnvSettingsSource,
    HassetteTomlConfigSettingsSource,
    SnapshotEnvSettingsSource,
    anchor_paths,
    canonicalize_table,
)
from hassette.config.state import RELOADABLE_SETTINGS, ConfigState, read_file_times, setting_items
from hassette.config.web_models import CliConfig, WebApiConfig
from hassette.exceptions import ConfigError, InvalidAppConfigError
from hassette.schemas.app_config_shape import INSTANCE_NAME_KEY, configured_instance_names, normalize_app_config
from hassette.types.types import FRAMEWORK_APP_KEY_PREFIX, AppDict, is_framework_key
from hassette.utils.alias_utils import str_aliases

LOGGER = getLogger(__name__)

TOKEN_SHORT_THRESHOLD = 8
TOKEN_MEDIUM_THRESHOLD = 12
TOKEN_SHORT_PREFIX_LENGTH = 3
TOKEN_LONG_PREFIX_LENGTH = 6


@dataclass(frozen=True)
class LoadInputs:
    """What a config was built from, replayed by `HassetteConfig.reload`."""

    environ: Mapping[str, str] = field(repr=False)
    """Kept out of repr: the snapshot holds every secret in the process environment."""
    cwd: Path
    config_file: FileList | None
    env_file: FileList | None
    strict_inputs: bool
    init_kwargs: dict[str, Any]
    """Setting values passed to `__init__`, with raw secrets swapped for their validated `SecretStr`."""
    cli_flags: Mapping[str, str]


class HassetteConfig(ExcludeExtrasMixin, BaseSettings):
    """Configuration for Hassette."""

    model_config = SettingsConfigDict(
        env_prefix=SETTINGS_ENV_PREFIX,
        env_ignore_empty=True,
        extra="allow",
        env_nested_delimiter=ENV_NESTED_DELIMITER,
        coerce_numbers_to_str=True,
        validate_by_name=True,
        use_attribute_docstrings=True,
        validate_assignment=True,
        cli_parse_args=False,
        nested_model_default_partial_update=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type["BaseSettings"],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,  # noqa: ARG003 - pydantic-settings fixes the signature
        dotenv_settings: PydanticBaseSettingsSource,  # noqa: ARG003 - pydantic-settings fixes the signature
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Replace pydantic-settings' default sources with the active build's resolved locations.

        Highest priority first: the resolved ``config_dir``, init kwargs with paths anchored at the build's
        cwd, the environment snapshot, each ``.env`` file (later files first), file secrets, then TOML.

        Raises:
            RuntimeError: If called outside ``HassetteConfig.__init__``, where no build is active.
        """
        build = ACTIVE_BUILD.get()
        if build is None:
            # sources resolve only inside BaseSettings.__init__, which HassetteConfig.__init__ wraps in a build
            raise RuntimeError("HassetteConfig settings sources resolved outside HassetteConfig.__init__")

        locations = build.locations
        # read here rather than when pydantic-settings calls it: it isn't a source of ours that records itself
        if secrets := file_secret_settings():
            build.secret_layers.append(SettingLayer("other", canonicalize_table(settings_cls, secrets)))
        init_kwargs = init_settings.init_kwargs if isinstance(init_settings, InitSettingsSource) else {}
        return (
            # the resolver owns config_dir: it decided which files are read
            InitSettingsSource(settings_cls, {"config_dir": locations.config_dir}),
            InitSettingsSource(settings_cls, record_init_layer(settings_cls, init_kwargs, build)),
            SnapshotEnvSettingsSource(settings_cls, build),
            # a later .env file wins, and an earlier source has priority
            *(FileDotEnvSettingsSource(settings_cls, path, build) for path in reversed(locations.env_files)),
            file_secret_settings,
            HassetteTomlConfigSettingsSource(settings_cls, locations.toml_files, build),
        )

    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    """Database storage, retention, and operational settings."""

    websocket: WebSocketConfig = Field(default_factory=WebSocketConfig)
    """WebSocket connection and timeout settings. Reconnect pacing is fixed, not configurable."""

    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    """Logging level, format, queue, and per-service log-level settings."""

    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    """Startup, shutdown, and per-operation timeout settings."""

    web_api: WebApiConfig = Field(default_factory=WebApiConfig)
    """Web API and UI server settings."""

    apps: AppsConfig = Field(default_factory=AppsConfig)
    """App directory, unconfigured-app warning, and manifest settings."""

    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    """Scheduler threshold and job-timeout settings."""

    file_watcher: FileWatcherConfig = Field(default_factory=FileWatcherConfig)
    """File watcher enable/disable setting."""

    blocking_io: BlockingIODetectionConfig = Field(default_factory=BlockingIODetectionConfig)
    """Blocking-call detection settings for the shared event loop."""

    cli: CliConfig = Field(default_factory=CliConfig)
    """CLI client connect target, TLS, and credential settings."""

    timezone: str | None = Field(
        default=None, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Timezone", unset="The computer's own")
    )
    """The timezone for schedules and for the times your apps see.

    When ``None`` (default), the system process timezone is used. Set this when the hassette process runs in a
    different timezone than Home Assistant (e.g. a container on UTC while HA uses a local zone).
    """

    dev_mode: bool = Field(
        default_factory=get_dev_mode, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Dev mode")
    )
    """Whether Hassette runs with its development helpers, such as reloading apps when files change."""

    base_url: str = Field(
        default="http://127.0.0.1:8123", json_schema_extra=setting_ui(HassettePart.HOME_ASSISTANT, "Address")
    )
    """Where Hassette finds Home Assistant.

    A path is kept as a prefix: ``http://supervisor/core`` connects to ``http://supervisor/core/api/`` and
    ``ws://supervisor/core/api/websocket``. A trailing slash is ignored, as are a query string and fragment.
    """

    verify_ssl: bool = Field(
        default=True, json_schema_extra=setting_ui(HassettePart.HOME_ASSISTANT, "Check Home Assistant's certificate")
    )
    """Whether Hassette checks Home Assistant's SSL certificate, which you turn off for a self-signed one."""

    rest_request_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        allow_inf_nan=False,
        json_schema_extra=setting_ui(HassettePart.HOME_ASSISTANT, "Request time limit", unit="seconds"),
    )
    """How long each try of a request to Home Assistant can take.

    Passed to aiohttp as a :class:`aiohttp.ClientTimeout`. Override per call by passing a ``timeout=`` kwarg to
    :meth:`~hassette.core.api_resource.ApiResource.rest_request`. A request that runs out of time raises
    ``ResponseTimeoutError``, including one still waiting to connect or for a pooled connection.
    """

    token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("token", "hassette__token", "ha_token", "home_assistant_token"),
        json_schema_extra=setting_ui(HassettePart.HOME_ASSISTANT, "Home Assistant token", unset="Not set"),
    )
    """What Hassette signs in to Home Assistant with.

    A :class:`~pydantic.SecretStr`, so it is masked in logs and reprs. Unwrap with
    ``token.get_secret_value()`` when the plaintext is required (e.g. HTTP or WebSocket authentication).
    """

    # only used when constructed outside __init__: a build always supplies config_dir as an init source
    config_dir: Path = Field(
        default_factory=default_config_dir, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Config folder")
    )
    """The first folder searched for hassette.toml and .env, and the only one when you set it.

    Set it with ``HASSETTE__CONFIG_DIR`` or ``--config-dir``. It can't be set in ``hassette.toml`` or ``.env``,
    which are found through it, and an explicit one must exist. Unset, Hassette searches ``/config`` (if it exists)
    or the platform config directory, the working directory, then ``./config``.
    """

    # reads the active ConfigBuild's environment (see hassette.config.build); the live env outside one
    data_dir: Path = Field(
        default_factory=default_build_data_dir, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Data folder")
    )
    """The folder Hassette keeps its own data in.

    Absolute, or relative to the config file that sets it."""

    import_dot_env_files: bool = Field(
        default=True, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Share .env values with apps")
    )
    """Whether the values in your .env files are also set as environment variables your apps can read."""

    hassette_event_buffer_size: int = Field(
        default=1000, json_schema_extra=setting_ui(HassettePart.EVENTS, "Event queue size")
    )
    """How many events can wait to be delivered before whatever sends them has to wait."""

    default_store_ttl: int | None = Field(
        default=None,
        json_schema_extra=setting_ui(
            HassettePart.HASSETTE, "App data expires after", unit="seconds", unset="Never expires"
        ),
    )
    """How long values in an app's store are kept, unless the app says otherwise."""

    asyncio_debug_mode: bool = Field(
        default=False, json_schema_extra=setting_ui(HassettePart.HASSETTE, "Python asyncio debugging")
    )
    """Whether Python's extra checks for asyncio code are on."""

    state_proxy_poll_interval_seconds: int = Field(
        default=30, json_schema_extra=setting_ui(HassettePart.HOME_ASSISTANT, "State refresh interval", unit="seconds")
    )
    """How often Hassette reads every entity's state from Home Assistant again."""

    bus_excluded_domains: tuple[str, ...] = Field(
        default_factory=tuple, json_schema_extra=setting_ui(HassettePart.EVENTS, "Ignored domains", unset="None")
    )
    """Entity domains whose events no handler receives.

    Supports glob patterns, such as ``sensor`` or ``media_*``."""

    bus_excluded_entities: tuple[str, ...] = Field(
        default_factory=tuple, json_schema_extra=setting_ui(HassettePart.EVENTS, "Ignored entities", unset="None")
    )
    """Entities whose events no handler receives.

    Takes entity IDs and glob patterns."""

    allow_reload_in_prod: bool = Field(
        default=False, json_schema_extra=setting_ui(HassettePart.APPS, "Reload apps in production")
    )
    """Whether apps reload when their files change while dev mode is off.

    Starting, stopping and reloading apps through the API works whatever this is set to.
    """

    only_apps: tuple[str, ...] = Field(
        default_factory=tuple, json_schema_extra=setting_ui(HassettePart.APPS, "Only run these apps", unset="All apps")
    )
    """The only apps Hassette runs, with every other one left out.

    Set by ``hassette run --app <key>`` (repeatable, or comma-separated). Honored in dev and production.
    """

    @property
    def locations(self) -> ConfigLocations:
        """The resolved config locations this config was built from."""
        return self._locations

    @property
    def env_files(self) -> set[Path]:
        """Return the existing ``.env`` files this config reads."""
        return filter_paths_to_unique_existing(self._locations.env_files)

    @property
    def toml_files(self) -> set[Path]:
        """Return the existing TOML files that are loaded, including ``*.local.toml`` overlays."""
        return filter_paths_to_unique_existing(toml_paths(self._locations))

    def get_watchable_files(self) -> set[Path]:
        """Return a set of files to watch for changes."""
        files = self.env_files | self.toml_files
        files.add(self.apps.directory.resolve())

        # just add everything from here, since we'll filter it to only existing and remove duplicates later
        for app_manifest in self.apps.manifests.values():
            files.add(app_manifest.full_path)
            files.add(app_manifest.app_dir)

        return filter_paths_to_unique_existing(files)

    @property
    def auth_headers(self) -> dict[str, str]:
        """Return the headers required for authentication.

        Calls :meth:`~pydantic.SecretStr.get_secret_value` to unwrap the token
        so the plaintext reaches the Authorization header, not the masked repr.
        """
        if self.token is None:
            return {}
        return {"Authorization": f"Bearer {self.token.get_secret_value()}"}

    @property
    def headers(self) -> dict[str, str]:
        """Return the headers for API requests."""
        return {**self.auth_headers, "Content-Type": "application/json"}

    @property
    def truncated_token(self) -> str:
        """Return a truncated version of the token for display purposes.

        Calls :meth:`~pydantic.SecretStr.get_secret_value` to obtain the
        plaintext before slicing — ``SecretStr`` is not subscriptable.
        """
        if self.token is None:
            return "<not set>"
        raw = self.token.get_secret_value()
        if len(raw) < TOKEN_SHORT_THRESHOLD:
            return "***"
        if len(raw) <= TOKEN_MEDIUM_THRESHOLD:
            return f"{raw[:TOKEN_SHORT_PREFIX_LENGTH]}***"
        return f"{raw[:TOKEN_LONG_PREFIX_LENGTH]}...{raw[-TOKEN_LONG_PREFIX_LENGTH:]}"

    @model_validator(mode="after")
    def validate_log_retention_days(self) -> "HassetteConfig":
        """Ensure logging.log_retention_days <= database.retention_days.

        Log records reference executions; allowing log records to outlive
        the execution records that produced them would break referential
        integrity semantics even though the FK is not enforced at the DB level.
        """
        if self.logging.log_retention_days > self.database.retention_days:
            raise ValueError(
                f"logging.log_retention_days ({self.logging.log_retention_days}) must be <= "
                f"database.retention_days ({self.database.retention_days})"
            )
        return self

    @field_validator("timezone", mode="after")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        """Reject a timezone that isn't a valid IANA name; None passes through."""
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except (KeyError, ValueError):
            raise ValueError(
                f"Invalid timezone: {value!r}. Use an IANA timezone name (e.g. 'America/Chicago', 'Europe/London')."
            ) from None
        return value

    @field_validator("config_dir", "data_dir", mode="after")
    @classmethod
    def resolve_paths(cls, value: Path) -> Path:
        """Resolve paths to absolute without creating directories.

        Directory creation is deferred to server startup (``create_core()``)
        so that read-only CLI commands don't produce filesystem side effects.
        """
        return value.resolve()

    def ensure_directories(self) -> None:
        """Create data_dir, and config_dir when it was defaulted, if they don't exist.

        An explicit config_dir that doesn't exist never gets here: construction rejects it.
        """
        for directory in (self.config_dir, self.data_dir):
            if not directory.exists():
                LOGGER.debug("Creating directory %s as it does not exist", directory)
                directory.mkdir(parents=True, exist_ok=True)

    _load_inputs: LoadInputs = PrivateAttr()
    _locations: ConfigLocations = PrivateAttr()
    _state: ConfigState = PrivateAttr()

    @property
    def boot_environ(self) -> Mapping[str, str]:
        """The process environment this config was built from, before ``.env`` files were loaded into it."""
        return self._load_inputs.environ

    @property
    def state(self) -> ConfigState:
        """Where each setting came from, and which changes need a restart."""
        return self._state

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        config_file: FileList | None = None,
        env_file: FileList | None = None,
        strict_inputs: bool = True,
        cwd: Path | None = None,
        cli_flags: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Load the configuration from init kwargs, the environment, ``.env`` files and ``hassette.toml``.

        Args:
            environ: Process environment to read. Defaults to a snapshot of ``os.environ`` taken now;
                `reload` reuses the same snapshot, so variables loaded into ``os.environ`` later
                (``import_dot_env_files``) never shadow the ``.env`` files they came from.
            config_file: TOML file(s) to read instead of searching (``--config-file``). A subclass can
                pin its own with ``model_config["toml_file"]``; an empty list reads none.
            env_file: ``.env`` file(s) to read instead of searching (``--env-file``), pinned the same
                way with ``model_config["env_file"]``.
            strict_inputs: Reject explicit locations that don't exist, keys that match no setting,
                ``config_dir`` set in a file, and env vars that would replace an app's instance blocks. CLI
                client commands pass False so a typo doesn't stop ``hassette status``.
            cwd: Directory every relative input (location arguments, env and init-kwarg paths)
                resolves against. Defaults to the current directory now; `reload` reuses it.
            cli_flags: The command-line flag behind each of ``kwargs`` that came from one, so `state` can
                report where the value was set.
            **kwargs: Setting values, the highest-priority source. A ``config_dir`` here is explicit.

                Note: relative ``str``/``Path`` values of path settings resolve against `cwd`, but a
                model instance (``database=DatabaseConfig(path=Path("rel.db"))``) is used as given, without
                anchoring. An ``AppsConfig`` instance is the exception: it is converted back to input
                (`AppsConfig.as_input`), so its relative ``directory`` and app ``app_dir`` values resolve
                against `cwd` too.

        Raises:
            ConfigError: The configuration is invalid.
        """
        environ = dict(os.environ if environ is None else environ)
        cwd = (cwd or Path.cwd()).resolve()
        if isinstance(kwargs.get("apps"), AppsConfig):
            # pydantic-settings dumps model kwargs and validates the dump, which would carry `apps`/`manifests`
            kwargs["apps"] = kwargs["apps"].as_input()
        model_config = type(self).model_config
        locations = resolve_locations(
            environ,
            # read here to decide which files are searched; the field value itself then comes from
            # the build's first source (see settings_customise_sources), which outranks this kwarg
            config_dir=kwargs.get("config_dir"),
            config_file=config_file if config_file is not None else model_config.get("toml_file"),
            env_file=env_file if env_file is not None else model_config.get("env_file"),
            cwd=cwd,
        )
        # before construction, so a missing file is reported instead of the errors its absence causes
        if strict_inputs:
            check_explicit_locations(locations)
        build = ConfigBuild(environ, locations)
        # before reading, so a save that lands during the read counts as unread
        read_at = Instant.now()
        file_times = read_file_times(config_file_paths(locations))
        try:
            with open_build(build):
                super().__init__(**kwargs)
        except SettingsError as exc:  # a source couldn't parse a value, e.g. HASSETTE__DATABASE=not-json
            raise ConfigError(f"{exc}: a nested or list setting set by environment variable must be JSON") from exc
        except ValidationError as exc:
            raise ConfigError(str(exc)) from exc

        if strict_inputs:
            check_config_dir_not_in_files(build)
            check_unknown_keys(type(self), build)
            check_env_overrides_of_instance_blocks(type(self), build)

        # Swap raw secrets for their validated SecretStr so the plaintext isn't kept alive in a
        # second, unmasked place for the life of the config. SecretStr round-trips as an init kwarg.
        init_kwargs = dict(kwargs)
        for name in kwargs:
            if isinstance(validated := getattr(self, name, None), SecretStr):
                init_kwargs[name] = validated
        self._load_inputs = LoadInputs(
            environ=environ,
            cwd=cwd,
            config_file=config_file,
            env_file=env_file,
            strict_inputs=strict_inputs,
            init_kwargs=init_kwargs,
            cli_flags=dict(cli_flags or {}),
        )
        self._locations = locations
        layers = (*build.layers, *build.secret_layers, *toml_layers(type(self), build.toml_tables))
        env_names = {name: str_aliases(info) for name, info in type(self).model_fields.items() if str_aliases(info)}
        provenance = Provenance(layers, environ, env_names, self._load_inputs.cli_flags)
        self._state = ConfigState.from_load(
            dict(setting_items(self)), provenance, config_file_paths(locations), file_times, read_at=read_at
        )

    def reload(self) -> None:
        """Re-read every source and adopt the app-facing settings, only if the whole config is valid.

        Only `RELOADABLE_SETTINGS` (``apps`` and ``only_apps``) change. Every other setting keeps its running
        value, and `state` records the ones that changed on disk as needing a restart.

        A candidate is built and its app manifests validated first; if either step raises, this
        config is untouched and `state` records the rejection until a reload succeeds. Init kwargs are replayed
        because they are the highest-priority source: they carry the `hassette run` flags, and a
        file-watcher reload that dropped them would silently undo `--app` on the first save.

        Raises:
            ConfigError: The configuration on disk is invalid; the running config is unchanged.
        """
        inputs = self._load_inputs
        try:
            candidate = type(self)(
                environ=inputs.environ,
                cwd=inputs.cwd,
                config_file=inputs.config_file,
                env_file=inputs.env_file,
                strict_inputs=inputs.strict_inputs,
                cli_flags=inputs.cli_flags,
                **inputs.init_kwargs,
            )
            candidate.set_validated_app_manifests()
        except Exception as exc:
            self._state.reject(exc)
            raise
        # object.__setattr__ bypasses validate_assignment, which would rebuild the already validated groups.
        # Code still holding the previous `config.apps` object sees the old values.
        for name in RELOADABLE_SETTINGS:
            object.__setattr__(self, name, getattr(candidate, name))
        loaded = candidate.state
        self._state.accept(
            dict(setting_items(candidate)), loaded.boot_provenance, loaded.file_times, read_at=loaded.loaded_at
        )

    def model_post_init(self, *args: Any) -> None:
        """Set default values for any unset fields after initialization."""
        default_str = "default (dev)" if self.dev_mode else "default (prod)"
        defaults = get_defaults_dict(dev=self.dev_mode)

        # Apply root-level flat defaults (e.g. dev_mode, state_proxy_poll_interval_seconds)
        for fname in type(self).model_fields:
            if fname in self.model_fields_set or fname not in defaults:
                continue
            # Skip nested group names — they are handled below (NESTED_GROUPS is defined at the end of this module)
            if fname in NESTED_GROUPS:
                continue
            default_value = defaults[fname]
            LOGGER.debug("Setting %s for unset field %s: %s", default_str, fname, default_value)
            setattr(self, fname, default_value)

        # Apply nested group defaults (e.g. [hassette.websocket], [hassette.scheduler])
        for group_name in NESTED_GROUPS:
            if group_name not in defaults or group_name in self.model_fields_set:
                continue
            group_defaults = defaults[group_name]
            if not isinstance(group_defaults, dict):
                continue
            group_obj = getattr(self, group_name)
            for sub_field, sub_value in group_defaults.items():
                LOGGER.debug(
                    "Setting %s for unset nested field %s.%s: %s",
                    default_str,
                    group_name,
                    sub_field,
                    sub_value,
                )
                setattr(group_obj, sub_field, sub_value)

    @classmethod
    def get_config(cls) -> "HassetteConfig":
        """Get the global configuration instance.

        Raises:
            HassetteNotInitializedError: If the Hassette instance is not initialized.
        """
        return ctx.get_hassette().config

    def require_token(self) -> None:
        """Raise `ConfigError` when no Home Assistant token is set; the server can't start without one."""
        if not self.token:
            raise ConfigError(
                "HA token is required for server startup. "
                "Set HASSETTE__TOKEN or HA_TOKEN in your environment or .env file."
            )

    def check_explicit_app_manifests(self) -> None:
        """Validate the app entries written in the config without storing them.

        Raises:
            ConfigError: An entry has a reserved or unsafe key, or fails `AppManifest` validation.
        """
        validate_app_manifests(clean_explicit_apps(self.apps))

    def set_validated_app_manifests(self) -> None:
        """Cleans up and validates the app entries written in the config, and stores them as manifests."""
        cleaned_apps_dict = clean_explicit_apps(self.apps)
        app_manifest_dict = validate_app_manifests(cleaned_apps_dict)
        self.apps.manifests = app_manifest_dict

        warn_on_store_key_collisions(app_manifest_dict)


def record_init_layer(
    settings_cls: type[BaseSettings], init_kwargs: dict[str, Any], build: ConfigBuild
) -> dict[str, Any]:
    """Return the init kwargs with paths anchored at the build's cwd, recorded as the highest-priority layer."""
    values = anchor_paths(settings_cls, init_kwargs, build.locations.cwd)
    build.layers.append(SettingLayer("argument", canonicalize_table(settings_cls, values)))
    return values


def config_file_paths(locations: ConfigLocations) -> list[Path]:
    """Every file a load reads if it exists: the TOML files, their local overlays and the ``.env`` files."""
    return [*toml_paths(locations), *locations.env_files]


def toml_paths(locations: ConfigLocations) -> list[Path]:
    """The TOML files a load reads if they exist: the base files, then their local overlays."""
    toml_files = list(locations.toml_files)
    return [*toml_files, *local_overlay_paths(toml_files)]


def toml_layers(settings_cls: type[BaseSettings], tables: list[TomlTable]) -> list[SettingLayer]:
    """One layer per TOML file, highest priority first, following `HassetteTomlConfigSettingsSource`'s merge.

    A later base file replaces whole top-level keys of an earlier one, so an earlier file's layer drops the keys
    a later base file holds. An overlay merges, so it hides only what it actually holds.
    """
    # anchored as the TOML source anchors them, which drops an empty path: that leaves the setting unset
    tables = [replace(t, data=anchor_paths(settings_cls, t.data, t.path.parent)) for t in tables]
    layers: list[SettingLayer] = []
    replaced: set[str] = set()
    for table in reversed([t for t in tables if not t.overlay]):
        data = {key: value for key, value in table.data.items() if key not in replaced}
        layers.append(SettingLayer("config_file", data, name=str(table.path)))
        replaced.update(table.data)
    overlays = [SettingLayer("config_file", t.data, name=str(t.path)) for t in tables if t.overlay]
    return [*reversed(overlays), *layers]


def clean_explicit_apps(apps: AppsConfig) -> dict[str, AppDict]:
    """Return the app entries written in the config, cleaned; entries missing required keys are skipped."""
    cleaned: dict[str, AppDict] = {}
    for k, v in apps.apps.items():
        if not isinstance(v, dict):
            continue
        try:
            cleaned[k] = clean_app(k, v, apps.directory)
        except (KeyError, TypeError):
            LOGGER.warning("Skipping app %r: missing required keys (filename or class_name)", k)
        except ValueError as exc:  # a path pathlib can't use, e.g. filename = ""
            paths = {"filename": v.get("filename"), "app_dir": v.get("app_dir")}
            raise ConfigError(f"Invalid app {k!r}: unusable path {paths} ({exc})") from exc
    return cleaned


def validate_app_manifests(cleaned_apps: dict[str, AppDict]) -> dict[str, AppManifest]:
    """Validate cleaned app entries into manifests, rejecting reserved and unsafe app keys.

    Raises:
        ConfigError: An entry has a reserved or unsafe key, or fails `AppManifest` validation.
    """
    manifests: dict[str, AppManifest] = {}
    for k, v in cleaned_apps.items():
        if is_framework_key(k):
            raise ConfigError(
                f"App key {k!r} is reserved for framework internals "
                f"(reserved prefix: '{FRAMEWORK_APP_KEY_PREFIX}'). "
                f"Rename the app in your configuration (source: {v.get('full_path', 'unknown')})."
            )
        if reason := unsafe_app_key_reason(k):
            raise ConfigError(
                f"App key {k!r} {reason}; app keys are used as store directory names. "
                f"Rename the app in your configuration (source: {v.get('full_path', 'unknown')})."
            )
        try:
            manifests[k] = AppManifest.model_validate(v)
        except ValidationError as exc:
            raise InvalidAppConfigError(k, exc) from exc
    check_unique_instance_names(manifests)
    return manifests


def check_unique_instance_names(manifests: Mapping[str, AppManifest]) -> None:
    """Reject an instance name used by more than one app instance anywhere in the config.

    Covers every manifest, enabled or not and autostarting or not, so a clash is caught at load rather than
    when a dormant app is switched on. Reads the names `AppManifest` validation resolved.

    Raises:
        ConfigError: Two or more instances share a name; the message names each of them.
    """
    holders: dict[str, list[str]] = {}
    for app_key, manifest in manifests.items():
        for idx, item in enumerate(normalize_app_config(manifest.app_config)):
            holders.setdefault(item[INSTANCE_NAME_KEY], []).append(f"app {app_key!r} instance {idx}")

    duplicates = {name: where for name, where in holders.items() if len(where) > 1}
    if duplicates:
        lines = [f"  {name!r}: {', '.join(where)}" for name, where in sorted(duplicates.items())]
        raise ConfigError(
            "Instance names must be unique across the config; these are used more than once:\n" + "\n".join(lines)
        )


def unsafe_app_key_reason(app_key: str) -> str | None:
    r"""Return why *app_key* can't be used as a store directory name, or None if it is safe.

    The default store key is ``{app_key}/{instance_name}``, so an app key must be a single path segment
    (no ``/`` or ``\``) and must also pass the same checks as an explicit ``store_key``.
    """
    if "/" in app_key or "\\" in app_key:
        return "must not contain path separators ('/' or '\\')"
    return unsafe_store_path_reason(app_key)


def resolve_store_keys(app_key: str, manifest: AppManifest) -> list[str]:
    """Return the resolved store_key(s) for every instance of *manifest*.

    When ``manifest.store_key`` is explicitly set, all instances share that single value
    (the instance name is not appended). When unset, each instance gets its own default key
    ``{app_key}/{instance_name}`` from ``default_store_key``, the same function ``App.store_key`` uses.
    """
    if manifest.store_key:
        return [manifest.store_key]

    return [default_store_key(app_key, name) for name in configured_instance_names(manifest.app_config)]


def warn_on_store_key_collisions(manifests: dict[str, AppManifest]) -> None:
    """Log a WARNING when different apps resolve to the same store_key.

    Sharing a resolved store_key across apps is usually a configuration mistake, so this surfaces
    it at config-load time rather than as silent cross-app store contamination. Intentional sharing
    is opted into per app with ``store_shared = true``. The warning is skipped only when every app
    sharing the key opts in; otherwise it names the apps missing the flag.
    """
    owners_by_resolved_key: dict[str, set[str]] = {}
    for app_key, manifest in manifests.items():
        for resolved_key in resolve_store_keys(app_key, manifest):
            owners_by_resolved_key.setdefault(resolved_key, set()).add(app_key)

    for resolved_key, owners in owners_by_resolved_key.items():
        if len(owners) <= 1:
            continue
        not_opted_in = sorted(owner for owner in owners if not manifests[owner].store_shared)
        if not not_opted_in:
            continue
        LOGGER.warning(
            "Multiple apps resolve to the same store_key %r: %s. Apps without `store_shared = true`: %s. "
            "If sharing is intentional, set `store_shared = true` on every app sharing this key; otherwise "
            "set an explicit, unique `store_key` on each app to avoid store cross-contamination.",
            resolved_key,
            sorted(owners),
            not_opted_in,
        )


NESTED_GROUPS: dict[str, type] = {
    name: info.annotation
    for name, info in HassetteConfig.model_fields.items()
    if isinstance(info.annotation, type) and issubclass(info.annotation, ExcludeExtrasMixin)
}
