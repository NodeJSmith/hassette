import os
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from hassette_wire import LogLevel, SettingSource
from pydantic import PrivateAttr, model_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources.utils import parse_env_vars

from hassette import context
from hassette.config.dotenv_copy import environ_without_copies
from hassette.config.locations import resolve_locations
from hassette.exceptions import HassetteNotInitializedError
from hassette.types.enums import BlockingIOBehavior

INHERIT_HASSETTE_ENV_FILES = "<inherit the running Hassette config's .env files>"
"""Marker `AppConfig` sets as its ``env_file`` default, meaning "read the running Hassette config's ``.env`` files".

It is never read as a path: `AppConfig.settings_customise_sources` replaces the dotenv source while
``env_file`` still holds it. A subclass that sets ``env_file`` itself, ``None`` included, overwrites
the marker and gets pydantic-settings' own meaning (``None`` reads no ``.env`` file). pydantic-settings'
default is already ``None``, which is why ``None`` can't be the marker.
"""


class AppEnvSettingsSource(EnvSettingsSource):
    """The process environment without the values Hassette copied there from ``.env`` files.

    Those files are a source of their own, read again for each new instance. The copies would outrank them.
    """

    # overrides a private pydantic-settings hook: the env mapping every env source reads.
    # test_app_pass_env.py fails if pydantic-settings stops calling it.
    def _load_env_vars(self) -> Mapping[str, str | None]:
        return parse_env_vars(
            environ_without_copies(), self.case_sensitive, self.env_ignore_empty, self.env_parse_none_str
        )


def env_options(source: PydanticBaseSettingsSource) -> dict[str, Any]:
    """The options ``source`` reads variables with, which can come from the config's constructor (``_env_prefix``)."""
    if not isinstance(source, EnvSettingsSource):
        return {}
    options = (
        "case_sensitive",
        "env_prefix",
        "env_nested_delimiter",
        "env_nested_max_split",
        "env_ignore_empty",
        "env_parse_none_str",
        "env_parse_enums",
    )
    return {option: getattr(source, option) for option in options}


class AppConfig(BaseSettings):
    """Base configuration class for applications in the Hassette framework.

    This default class allows all extras, so arbitrary additional configuration data
    can be passed without needing to define a custom subclass, at the cost of type safety.

    Fields can be set on subclasses and extra can be overridden by assigning a new value to `model_config`.
    """

    model_config = SettingsConfigDict(
        extra="allow",
        arbitrary_types_allowed=True,
        env_ignore_empty=True,
        use_attribute_docstrings=True,
        env_file=INHERIT_HASSETTE_ENV_FILES,
        # A validation error's text is logged and served as the app's error message, and the rejected
        # input can be a secret written under the wrong key.
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Read the same ``.env`` files as the running Hassette config, unless the subclass sets ``env_file``.

        A subclass that does set it still sees Hassette's ``.env`` values as startup copied them into ``os.environ``.
        """
        if cls.model_config.get("env_file") == INHERIT_HASSETTE_ENV_FILES:
            return (
                init_settings,
                AppEnvSettingsSource(settings_cls, **env_options(env_settings)),
                DotEnvSettingsSource(settings_cls, env_file=list(hassette_env_files()), **env_options(dotenv_settings)),
                file_secret_settings,
            )
        # the subclass set env_file itself: pydantic-settings reads it as usual
        return (init_settings, env_settings, dotenv_settings, file_secret_settings)

    _setting_sources: dict[str, SettingSource] = PrivateAttr(default_factory=dict)
    """Where each setting came from, filled in when Hassette creates the instance."""

    instance_name: str = ""
    """Name for the instance of the app, unique across the config.

    Config loading always sets it, and constructing an `App` checks it with
    `hassette.config.classes.resolve_instance_name`, so an App built directly must set it too. The empty default
    only lets a bare config object be built without an App."""

    # An app's Config tab shows the first paragraph of each field's docstring below.
    log_level: LogLevel | None = None
    """How much this app logs.

    When ``None`` (default), the global ``logging.apps`` level from ``hassette.toml`` is used."""

    framework_log_level: LogLevel | None = None
    """How much Hassette logs about this app.

    Covers every framework logger this instance owns (its lifecycle logger and the loggers of its Bus,
    Scheduler, Api, StateManager and other children) but not the app's own logger. When ``None``
    (default), those loggers keep their ``logging.*`` levels from ``hassette.toml`` (``logging.bus_service``,
    ``logging.app_handler`` and so on)."""

    blocking_io_behavior: BlockingIOBehavior | None = None
    """What happens when this app's code holds everything else up.

    When ``None`` (default), the global ``HassetteConfig.blocking_io.behavior`` is used,
    which itself defaults to ``"warn"``. Set to ``"ignore"`` to suppress detection for this app,
    or ``"error"`` to escalate via ``filterwarnings("error")``."""

    @model_validator(mode="before")
    @classmethod
    def read_framework_fields_by_name(cls, data: Any) -> Any:
        """Accept the framework's fields by name even when a subclass's ``alias_generator`` renamed them.

        Config loading and the docs always spell `AppConfig`'s own fields by field name. Without this,
        ``instance_name`` written by config loading would land in extras under an alias generator, and the
        app would run with an empty name. The loop reads ``AppConfig.model_fields``, not ``cls``'s, so a
        subclass's own fields keep following its alias generator.
        """
        if not isinstance(data, dict):
            return data
        renamed = dict(data)
        for name in AppConfig.model_fields:
            alias = cls.model_fields[name].alias
            if alias and alias != name and name in renamed:
                # the by-name value wins: it's the one manifest validation checked
                renamed[alias] = renamed.pop(name)
        return renamed


def hassette_env_files() -> tuple[Path, ...]:
    """The ``.env`` files of the running Hassette config, or the default search outside of one."""
    with suppress(HassetteNotInitializedError):
        return context.get_hassette().config.locations.env_files
    return resolve_locations(os.environ).env_files
