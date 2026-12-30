"""Where each setting of one app instance's config came from.

Worked out when the instance is created, from the same sources pydantic-settings read to build its `AppConfig`.
"""

import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from dotenv import dotenv_values
from hassette_wire import SettingSource
from pydantic_settings import (
    DotEnvSettingsSource,
    EnvSettingsSource,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SecretsSettingsSource,
)

from hassette.app.app_config import AppConfig
from hassette.config.provenance import DEFAULT_SOURCE
from hassette.utils.alias_utils import str_aliases


def app_setting_sources(
    config: AppConfig,
    entry: Mapping[str, object],
    entry_source: Callable[[str], SettingSource],
    environ: Mapping[str, str],
) -> dict[str, SettingSource]:
    """Return the source of each declared field of ``config`` and each key of its config entry.

    Args:
        config: The validated config of one instance.
        entry: The instance's table in the app's config entry, which outranks every other source.
        entry_source: Where a key of that entry was written.
        environ: The process environment as Hassette started with it, before ``.env`` files were loaded into it.
    """
    cls = type(config)
    layers = env_layers(cls)
    env_files = dotenv_paths(layers)
    sources: dict[str, SettingSource] = {}
    for name in [*cls.model_fields, *(key for key in entry if key not in cls.model_fields)]:
        field = cls.model_fields.get(name)
        keys = (*str_aliases(field), name) if field is not None else (name,)
        if (written := next((key for key in keys if key in entry), None)) is not None:
            sources[name] = entry_source(written)
            continue
        for source, data in layers:
            if (key := next((key for key in keys if key in data), None)) is not None:
                sources[name] = name_source(source, key, environ, env_files)
                break
        else:
            # set, but by a source that isn't the environment: a custom settings source or a validator
            sources[name] = SettingSource(kind="other") if name in config.model_fields_set else DEFAULT_SOURCE
    return sources


def env_layers(cls: type[AppConfig]) -> list[tuple[EnvSettingsSource, Mapping[str, object]]]:
    """What the environment and ``.env`` sources of ``cls`` provide, highest priority first."""
    sources: tuple[PydanticBaseSettingsSource, ...] = cls.settings_customise_sources(
        cls,
        InitSettingsSource(cls, {}),
        EnvSettingsSource(cls),
        DotEnvSettingsSource(cls),
        SecretsSettingsSource(cls),
    )
    return [(source, source()) for source in sources if isinstance(source, EnvSettingsSource)]


def name_source(
    source: EnvSettingsSource, key: str, environ: Mapping[str, str], env_files: Sequence[Path]
) -> SettingSource:
    """Name the variable or file behind the value ``source`` provided for ``key``."""
    # an alias is read as written, without the class's env_prefix
    names = {f"{source.env_prefix}{key}".lower(), key.lower()}
    delimiter = source.env_nested_delimiter

    def matches(variable: str) -> bool:
        lowered = variable.lower()
        return lowered in names or (bool(delimiter) and any(lowered.startswith(f"{n}{delimiter}") for n in names))

    # a later file wins
    for path in reversed(env_files):
        if path.is_file() and any(matches(name) for name in dotenv_values(path)):
            in_file: SettingSource | None = SettingSource(kind="env_file", name=str(path))
            break
    else:
        in_file = None

    if isinstance(source, DotEnvSettingsSource):
        return in_file or SettingSource(kind="env_file")
    # Hassette copies .env files into os.environ at startup, so a variable it didn't start with came from one
    if in_file is not None and not any(matches(name) for name in environ):
        return in_file
    return SettingSource(kind="env_var", name=next((name for name in os.environ if matches(name)), None))


def dotenv_paths(layers: Sequence[tuple[EnvSettingsSource, Mapping[str, object]]]) -> list[Path]:
    """The ``.env`` files the dotenv sources among ``layers`` read, lowest priority first."""
    paths: list[Path] = []
    for source, _ in layers:
        if isinstance(source, DotEnvSettingsSource) and (files := source.env_file):
            paths += [Path(f).expanduser() for f in ([files] if isinstance(files, str | Path) else files)]
    return paths
