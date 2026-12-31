"""Where each setting of one app instance's config came from.

Worked out when the instance is created, from the same sources pydantic-settings read to build its `AppConfig`.
"""

import os
from collections.abc import Callable, Mapping, Sequence
from logging import getLogger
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

from hassette.app.app_config import AppConfig, AppEnvSettingsSource
from hassette.config.dotenv_copy import environ_without_copies
from hassette.config.provenance import DEFAULT_SOURCE, find_variable
from hassette.utils.alias_utils import accepted_field_keys, str_aliases

LOGGER = getLogger(__name__)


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
    spellings = {name: (name, *str_aliases(field)) for name, field in cls.model_fields.items()}
    aliases = {spelling for keys in spellings.values() for spelling in keys}
    sources: dict[str, SettingSource] = {}
    for name in [*cls.model_fields, *(key for key in entry if key not in aliases)]:
        keys = spellings.get(name, (name,))
        if (written := next((key for key in keys if key in entry), None)) is not None:
            sources[name] = entry_source(written)
            continue
        for source, data in layers:
            if any(key in data for key in keys):
                sources[name] = name_source(source, variable_names(cls, source, name), environ, env_files)
                break
        else:
            # set, but not by the entry or the environment: a custom settings source, a secrets directory or a validator
            sources[name] = SettingSource(kind="other") if name in config.model_fields_set else DEFAULT_SOURCE
    return sources


def variable_names(cls: type[AppConfig], source: EnvSettingsSource, name: str) -> list[str]:
    """The variable names ``source`` reads the field ``name`` of ``cls`` from, in the order it tries them.

    An alias is read as written; the class's ``env_prefix`` goes before the field's own name, which a field with an
    alias is read by only when the class validates by name.
    """
    prefixed = f"{source.env_prefix}{name}"
    aliases = list(str_aliases(cls.model_fields[name]))
    if not aliases:
        return [prefixed]
    by_name = cls.model_config.get("validate_by_name") or cls.model_config.get("populate_by_name")
    return [*aliases, prefixed] if by_name else aliases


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


def env_snapshot(cls: type[AppConfig], entry: Mapping[str, object]) -> dict[str, object] | None:
    """The raw value ``entry``, the environment and ``.env`` files now give each declared field of ``cls``, by name.

    Two readings that differ mean an instance built from the first is out of date.

    Returns:
        ``None`` when the values can't be read, as when a variable doesn't hold the JSON its field needs.
    """
    try:
        layers = env_layers(cls)
    except Exception:
        LOGGER.debug("Can't read the environment values of %s", cls.__name__, exc_info=True)
        return None
    given: Mapping[str, object] = entry
    for _, data in layers:
        given = overlay(given, data)
    values: dict[str, object] = {}
    for name in cls.model_fields:
        keys = accepted_field_keys(cls, name)
        if name in AppConfig.model_fields:
            keys = [name, *keys]  # AppConfig reads its own fields by name first, whatever the subclass's aliases
        if (found := next((key for key in keys if key in given), None)) is not None:
            values[name] = given[found]
    return values


def overlay(top: Mapping[str, object], under: Mapping[str, object]) -> dict[str, object]:
    """Lay ``top`` over ``under`` as pydantic-settings does its sources: tables merge, any other value replaces."""
    merged = {**under, **top}
    for key in top.keys() & under.keys():
        above, below = top[key], under[key]
        if isinstance(above, Mapping) and isinstance(below, Mapping):
            merged[key] = overlay(above, below)
    return merged


def name_source(
    source: EnvSettingsSource, names: Sequence[str], environ: Mapping[str, str], env_files: Sequence[Path]
) -> SettingSource:
    """Name the variable or file behind a value ``source`` provided, read from one of the variables ``names``."""
    delimiter = source.env_nested_delimiter
    if isinstance(source, DotEnvSettingsSource):
        return env_file_holding(env_files, names, delimiter) or SettingSource(kind="env_file")
    # the app reads the live environment, so that decides which variable won
    live = environ_without_copies() if isinstance(source, AppEnvSettingsSource) else os.environ
    variable = find_variable(live, names, delimiter)
    # Hassette copies .env files into os.environ at startup, so a variable it didn't start with may have come from one
    if variable is not None and find_variable(environ, [variable]) is None:
        if (in_file := env_file_holding(env_files, [variable], delimiter, value=live[variable])) is not None:
            return in_file
    return SettingSource(kind="env_var", name=variable)


def env_file_holding(
    env_files: Sequence[Path], names: Sequence[str], delimiter: str | None, *, value: str | None = None
) -> SettingSource | None:
    """The source naming the ``.env`` file that sets one of ``names``.

    A later file wins. With ``value``, a file holding that value beats one holding another: the files copied into
    the environment at startup don't follow that order, so the value is what tells which one supplied it.
    """
    holders: list[tuple[Path, str]] = []
    for path in reversed(env_files):
        if not path.is_file():
            continue
        values = {name: text or "" for name, text in dotenv_values(path).items()}
        if (name := find_variable(values, names, delimiter)) is not None:
            holders.append((path, values[name]))
    if not holders:
        return None
    path = next((path for path, text in holders if text == value), holders[0][0])
    return SettingSource(kind="env_file", name=str(path.resolve()))


def dotenv_paths(layers: Sequence[tuple[EnvSettingsSource, Mapping[str, object]]]) -> list[Path]:
    """The ``.env`` files the dotenv sources among ``layers`` read, lowest priority first."""
    paths: list[Path] = []
    for source, _ in layers:
        if isinstance(source, DotEnvSettingsSource) and (files := source.env_file):
            paths += [Path(f).expanduser() for f in ([files] if isinstance(files, str | Path) else files)]
    return paths
