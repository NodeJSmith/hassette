"""Checks on a config's inputs: missing explicit locations, unknown keys, and values set where they can't apply.

The key checks read only what the settings sources recorded (see `hassette.config.sources`), so they
see exactly the inputs the config was built from: the process-env snapshot, the ``.env`` files
actually loaded, and the TOML files actually loaded.
"""

import difflib
import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, EnvSettingsSource

from hassette.config.build import ENVIRONMENT_SOURCE, ConfigBuild, EnvKey
from hassette.config.classes import AppManifest, is_mapping_annotation, model_annotation
from hassette.config.helpers import is_json_object
from hassette.config.locations import ENV_NESTED_DELIMITER, SETTINGS_ENV_PREFIX, ConfigLocations, is_config_dir_env
from hassette.config.models import DERIVED_FIELDS, AppsConfig, is_app_entry, is_app_key
from hassette.exceptions import ConfigError
from hassette.types.types import RawAppDict
from hassette.utils.alias_utils import str_aliases

CONFIG_REFERENCE_URL = "https://hassette.readthedocs.io/en/stable/pages/core-concepts/configuration/"
"""Docs-site configuration reference: ``site_url`` in ``mkdocs.yml``, the version, then the page's path under
``docs/`` (``pages/core-concepts/configuration/index.md``)."""

APP_ENTRY_KEYS = RawAppDict.__required_keys__ | RawAppDict.__optional_keys__
"""The keys an app entry (``[apps.<key>]``, or ``HASSETTE__APPS__<KEY>``) accepts: the ones app loading reads."""

RENAMED_APP_KEYS = {
    "cache_key": "store_key",
    "cache_shared": "store_shared",
    "class": "class_name",
    "file_name": "filename",
    "module": "class_name",
    "module_name": "class_name",
}
"""Each retired app entry key, to the `APP_ENTRY_KEYS` key that replaced it. Spelling alone can't pair them all."""

APPS_SETTINGS = AppsConfig.model_fields.keys() - DERIVED_FIELDS
"""The ``[apps]`` settings a config can set, which leaves out the derived fields it rejects as input."""


@dataclass(frozen=True)
class UnknownKey:
    """A key that matches no setting, with where it was found and the closest real setting name."""

    name: str
    source: str
    suggestion: str | None


def check_explicit_locations(locations: ConfigLocations) -> None:
    """Raise `ConfigError` naming each explicitly set config location that doesn't exist.

    An explicit location replaces the search, so a typo there would otherwise run Hassette on
    defaults without a sign that its settings were never read.
    """
    missing: list[str] = []
    if locations.config_dir_explicit and not locations.config_dir.is_dir():
        missing.append(f"config directory {locations.config_dir}")
    if locations.toml_files_explicit:
        missing += [f"config file {path}" for path in locations.toml_files if not path.is_file()]
    if locations.env_files_explicit:
        missing += [f".env file {path}" for path in locations.env_files if not path.is_file()]
    if missing:
        raise ConfigError(
            "Config locations that were set explicitly don't exist:\n"
            + "\n".join(f"  - {item}" for item in missing)
            + "\nHassette reads only the locations you name, so fix the path or create it."
        )


def config_error_in(sources: Sequence[str], message: str) -> ConfigError:
    """A `ConfigError` for a mistake found in ``sources``, naming the file when they are all one file."""
    error = ConfigError(message)
    if len(set(sources)) == 1 and sources[0] != ENVIRONMENT_SOURCE:
        error.path = Path(sources[0])
    return error


def check_config_dir_not_in_files(build: ConfigBuild) -> None:
    """Raise `ConfigError` when ``config_dir`` is set in a ``.env`` or TOML file.

    Both files are found through ``config_dir``, so a value there can't change where they are found.
    """
    sources = [key.source for key in build.env_keys if key.source != ENVIRONMENT_SOURCE and is_config_dir_env(key.name)]
    sources += [str(table.path) for table in build.toml_tables if "config_dir" in table.data]
    if sources:
        raise config_error_in(
            sources,
            f"`config_dir` can't be set in a config file (found in {', '.join(dict.fromkeys(sources))}): "
            "Hassette finds hassette.toml and .env through config_dir, so the value would be read too late "
            "to take effect. Set the HASSETTE__CONFIG_DIR environment variable or pass --config-dir instead.",
        )


def check_unknown_keys(settings_cls: type[BaseSettings], build: ConfigBuild) -> None:
    """Raise `ConfigError` listing every recorded key that matches no setting."""
    unknown = find_unknown_keys(settings_cls, build)
    if unknown:
        raise config_error_in([key.source for key in unknown], format_unknown_keys(unknown))


def check_env_overrides_of_instance_blocks(settings_cls: type[BaseSettings], build: ConfigBuild) -> None:
    """Raise `ConfigError` when an env var sets a ``config`` table on an app whose TOML has a list of instance blocks.

    A table can't merge into a list, so the variable's table would replace every block.
    """
    env_names = EnvNames.for_settings(settings_cls)
    toml_apps = build.toml_data.get("apps", {})
    # Sources are read highest priority first, so a variable set in several counts only where it takes effect.
    effective_keys = {key.name.upper(): key for key in reversed(build.env_keys)}
    conflicts = [
        f"  - {key.name} (from {key.source}) would replace every [[hassette.apps.{app_key}.config]] block"
        for key in effective_keys.values()
        for app_key in env_names.apps_given_config(key.name, key.value)
        if isinstance(entry := toml_apps.get(app_key), dict) and isinstance(entry.get("config"), list)
    ]
    if conflicts:
        raise ConfigError(
            "Environment variables can't override the config of an app that is configured with instance blocks:\n"
            + "\n".join(conflicts)
            + "\nRemove the app's config from these variables and set the values in its blocks in hassette.toml."
        )


def find_unknown_keys(settings_cls: type[BaseSettings], build: ConfigBuild) -> list[UnknownKey]:
    """Return each recorded key that matches no setting, once, in the order the sources read them."""
    env_names = EnvNames.for_settings(settings_cls)
    # env names are keyed uppercased and TOML names are dotted, so the two never collide
    found: dict[str, UnknownKey] = {}

    for key in build.env_keys:
        if not env_names.is_known(key.name, key.value):
            found.setdefault(key.name.upper(), UnknownKey(key.name, key.source, env_names.suggest(key.name)))
        elif (model := env_names.models.get(key.name.lower())) is not None and is_json_object(key.value):
            # a whole group as one JSON value: check its keys as the same group in TOML is checked
            dotted_names = unknown_toml_keys(model, json.loads(key.value or ""))
            for unknown in json_key_unknowns(key, dotted_names, partial(suggest_toml_name, model)):
                found.setdefault(unknown.name.upper(), unknown)
        elif env_names.is_app_entry(key.name) and is_json_object(key.value):
            # one app as one JSON value: check its keys as the same app table in TOML is checked
            for unknown in json_key_unknowns(key, unknown_app_keys(json.loads(key.value or "")), suggest_app_key):
                found.setdefault(unknown.name.upper(), unknown)

    for table in build.toml_tables:
        for name in unknown_toml_keys(settings_cls, table.data):
            found[name] = UnknownKey(name, str(table.path), suggest_toml_name(settings_cls, name))

    return list(found.values())


def json_key_unknowns(key: EnvKey, names: Iterable[str], suggest: Callable[[str], str | None]) -> Iterator[UnknownKey]:
    """Yield an `UnknownKey` for each unknown key `names` found inside env var `key`'s JSON value.

    Each name and its suggestion are reported under the env var's name: ``<ENV_NAME>.<key>``.
    """
    for name in names:
        suggestion = suggest(name)
        yield UnknownKey(f"{key.name}.{name}", key.source, f"{key.name}.{suggestion}" if suggestion else None)


def format_unknown_keys(unknown: list[UnknownKey]) -> str:
    """Render the unknown keys as a multi-line message with sources, suggestions, and a docs link."""
    lines = ["Unknown configuration keys (they match no Hassette setting):"]
    for key in unknown:
        line = f"  - {key.name} (from {key.source})"
        if key.suggestion:
            line += f": did you mean {key.suggestion}?"
        lines.append(line)
    # a whole env var name (a key inside a JSON group value is dotted, and isn't an app's variable)
    if any(key.name.lower().startswith(SETTINGS_ENV_PREFIX) and "." not in key.name for key in unknown):
        lines.append(
            "The HASSETTE__ prefix is reserved for Hassette settings; "
            "an app's own environment variables need a different prefix."
        )
    lines.append(f"See the configuration reference: {CONFIG_REFERENCE_URL}")
    return "\n".join(lines)


class EnvNames:
    """The env names pydantic-settings maps to a setting, and the prefixes under which any name is accepted.

    The ``HASSETTE__APPS__<key>`` namespace is dynamic (app definitions), so `is_known` treats it apart.
    """

    def __init__(
        self,
        known: set[str],
        open_prefixes: set[str],
        apps_prefix: str,
        apps_fields: set[str],
        models: dict[str, type[BaseModel]],
    ):
        self.known = known
        self.models = models
        """Each known env name whose setting is a nested group, to the group's model."""
        self.open_prefixes = open_prefixes
        self.apps_prefix = apps_prefix
        self.apps_fields = apps_fields

    @classmethod
    def for_settings(cls, settings_cls: type[BaseSettings]) -> "EnvNames":
        """Build the env-name index for `settings_cls`, using pydantic-settings' own env-name computation.

        Returns:
            The known names, open-ended prefixes, nested-group models, and app-namespace details.
        """
        # pydantic-settings' own per-field env-name computation, so aliases and the prefix match it exactly
        source = EnvSettingsSource(settings_cls)
        known: set[str] = set()
        open_prefixes: set[str] = set()
        models: dict[str, type[BaseModel]] = {}
        for field_name, info in settings_cls.model_fields.items():
            # private pydantic-settings API: every unknown-key test fails if it changes
            for _, env_name, _ in source._extract_field_info(info, field_name):  # pyright: ignore[reportPrivateUsage]
                collect_env_names(env_name.lower(), info, known, open_prefixes, models)
        apps_prefix = f"{source.env_prefix}apps{ENV_NESTED_DELIMITER}"
        return cls(known, open_prefixes, apps_prefix, {n.lower() for n in field_names(AppsConfig)}, models)

    def is_known(self, name: str, value: str | None) -> bool:
        """Report whether env var `name` (any case) maps to a setting or an app definition.

        Under the ``HASSETTE__APPS__`` namespace, a name that isn't an `AppsConfig` field names an app. It counts
        when its next segment is an `APP_ENTRY_KEYS` field (anything below that, such as ``CONFIG__<FIELD>``, is
        the app's own), or when it has no sub-key and its `value` is a JSON object.

        Returns:
            True if the name is recognized, False if it looks like a typo.
        """
        lowered = name.lower()
        if lowered in self.known or any(lowered.startswith(prefix) for prefix in self.open_prefixes):
            return True
        segments = self.app_segments(lowered)
        if segments is None:
            return False
        if segments[0] in self.apps_fields:
            # a real AppsConfig field that isn't in `known`: a bad sub-key, e.g. HASSETTE__APPS__DIRECTORY__X
            return False
        # anything else under HASSETTE__APPS__ names an app: HASSETTE__APPS__<KEY>__FILENAME=... (the field must be
        # an app entry key; anything under its CONFIG__ is the app's own), or HASSETTE__APPS__<KEY>='{"filename": ...}'
        # (a scalar HASSETTE__APPS__<KEY>=x is a typo)
        if len(segments) > 1:
            return segments[1] in APP_ENTRY_KEYS
        return is_json_object(value)

    def is_app_entry(self, name: str) -> bool:
        """Report whether env var `name` (any case) names one whole app entry: ``HASSETTE__APPS__<KEY>``."""
        segments = self.app_segments(name.lower())
        return segments is not None and len(segments) == 1 and segments[0] not in self.apps_fields

    def apps_given_config(self, name: str, value: str | None) -> list[str]:
        """Return the key of each app whose ``config`` env var `name` sets, in whole or in part.

        The forms are ``HASSETTE__APPS__<KEY>__CONFIG__<FIELD>``, and a JSON object for one app
        (``HASSETTE__APPS__<KEY>``) or for all of them (``HASSETTE__APPS``). A JSON object that gives an app a list of
        instance blocks isn't included: it states every block, so replacing the ones in TOML loses nothing unsaid.
        """
        lowered = name.lower()
        segments = self.app_segments(lowered)
        if segments is not None and len(segments) > 1:
            return [segments[0]] if segments[1] == "config" else []
        if not is_json_object(value):
            return []
        if self.is_app_entry(name):
            entries = {lowered.removeprefix(self.apps_prefix): json.loads(value or "")}
        elif lowered == self.apps_prefix.removesuffix(ENV_NESTED_DELIMITER):
            entries = json.loads(value or "")
        else:
            return []
        return [
            key for key, entry in entries.items() if isinstance(entry, dict) and isinstance(entry.get("config"), dict)
        ]

    def app_segments(self, lowered: str) -> list[str] | None:
        """Return the segments of lowercased env name `lowered` after ``HASSETTE__APPS__``, or None if not under it."""
        if not lowered.startswith(self.apps_prefix):
            return None
        return lowered[len(self.apps_prefix) :].split(ENV_NESTED_DELIMITER)

    def suggest(self, name: str) -> str | None:
        """Return the accepted env name to use instead of `name`, upper-cased, or None if nothing is close.

        Only the part of `name` that can be wrong is matched, because shared text makes unrelated names look close.
        That is the unknown segment for an app's key or a misspelled ``[apps]`` setting under ``HASSETTE__APPS__``, and
        everything after ``HASSETTE__`` for any other name.
        """
        lowered = name.lower()
        segments = self.app_segments(lowered)
        if segments is not None and segments[0] not in self.apps_fields:
            suggested_path = suggest_app_env_path(segments)
            return f"{self.apps_prefix}{suggested_path}".upper() if suggested_path else None
        # `known` includes the derived fields, which are rejected as input
        accepted = self.known - {f"{self.apps_prefix}{field}" for field in DERIVED_FIELDS}
        tails = [n.removeprefix(SETTINGS_ENV_PREFIX) for n in accepted if n.startswith(SETTINGS_ENV_PREFIX)]
        tail = closest(lowered.removeprefix(SETTINGS_ENV_PREFIX), tails)
        return f"{SETTINGS_ENV_PREFIX}{tail}".upper() if tail else None


def suggest_app_env_path(segments: list[str]) -> str | None:
    """Return the closest accepted path to `segments`, the lowercased ones after ``HASSETTE__APPS__``, or None.

    One segment is a misspelled ``[apps]`` setting, or an app given a scalar value, which matches none. With more, the
    first is an app's key and the second is the unknown app entry key; ``config`` is the only entry key that takes
    further segments.
    """
    if len(segments) == 1:
        return closest(segments[0], APPS_SETTINGS)
    if (setting := "_".join(segments)) in APPS_SETTINGS:
        return setting  # an [apps] setting split by a doubled underscore, not an app
    app_key, entry_key, *rest = segments
    suggestion = suggest_app_key(entry_key)
    if suggestion is None or (rest and suggestion != "config"):
        return None
    return ENV_NESTED_DELIMITER.join([app_key, suggestion, *rest])


def collect_env_names(
    env_name: str,
    info: FieldInfo,
    known: set[str],
    open_prefixes: set[str],
    models: dict[str, type[BaseModel]],
) -> None:
    """Add `env_name` and, for a nested model, record its model and add each nested env name below it."""
    known.add(env_name)
    sub = model_annotation(info.annotation)
    if sub is None:
        if is_mapping_annotation(info.annotation):
            open_prefixes.add(env_name + ENV_NESTED_DELIMITER)
        return
    models[env_name] = sub
    for sub_name, sub_info in sub.model_fields.items():
        for name in field_spellings(sub_name, sub_info):
            collect_env_names(f"{env_name}{ENV_NESTED_DELIMITER}{name.lower()}", sub_info, known, open_prefixes, models)


def unknown_toml_keys(model: type[BaseModel], data: dict[str, Any], prefix: str = "") -> Iterator[str]:
    """Yield the dotted name of each key in `data` that matches no field of `model`.

    Table-valued keys under ``apps`` that aren't ``AppsConfig`` fields are app definitions, checked against
    `APP_ENTRY_KEYS`. An app's ``config`` table is its own and isn't checked.
    """
    names = {spelling: info for name, info in model.model_fields.items() for spelling in field_spellings(name, info)}
    for key, value in data.items():
        info = names.get(key)
        if info is None:
            if model is AppsConfig and is_app_entry(key, value):
                yield from (f"{prefix}{key}.{app_key}" for app_key in unknown_app_keys(value))
                continue
            yield f"{prefix}{key}"
            continue
        sub = model_annotation(info.annotation)
        if sub is not None and sub is not AppManifest and isinstance(value, dict):
            yield from unknown_toml_keys(sub, value, f"{prefix}{key}.")


def unknown_app_keys(data: dict[str, Any]) -> Iterator[str]:
    """Yield each key of one app entry that isn't in `APP_ENTRY_KEYS`."""
    yield from (key for key in data if key not in APP_ENTRY_KEYS)


def suggest_app_key(key: str) -> str | None:
    """Return the key that replaced `key` if it was renamed, else the closest app entry key, or None."""
    return RENAMED_APP_KEYS.get(key) or closest(key, APP_ENTRY_KEYS)


def closest(name: str, candidates: Iterable[str]) -> str | None:
    """Return the candidate spelled most like `name`, or None if nothing is close."""
    matches = difflib.get_close_matches(name, sorted(candidates), n=1)
    return matches[0] if matches else None


def suggest_toml_name(model: type[BaseModel], dotted: str) -> str | None:
    """Return the setting in the same table whose name is closest to `dotted`'s last segment.

    An app entry (``apps.<key>.<name>``) has no model to walk into, so its leaf goes through
    `suggest_app_key` instead.
    """
    *parents, leaf = dotted.split(".")
    for index, parent in enumerate(parents):
        if model is AppsConfig and is_app_key(parent):
            # `parent` is an app key, and unknown_toml_keys only reports that app's own keys, one level below it
            leaf_in_app_table = index == len(parents) - 1
            suggestion = suggest_app_key(leaf) if leaf_in_app_table else None
            return ".".join([*parents, suggestion]) if suggestion else None
        model = model_annotation(model.model_fields[parent].annotation) or model
    suggestion = closest(leaf, APPS_SETTINGS if model is AppsConfig else model.model_fields)
    return ".".join([*parents, suggestion]) if suggestion else None


def field_spellings(name: str, info: FieldInfo) -> list[str]:
    """The field name plus every string alias pydantic accepts for it."""
    return list(dict.fromkeys([name, *str_aliases(info)]))


def field_names(model: type[BaseModel]) -> Iterator[str]:
    """Yield every accepted spelling (field name and string aliases) of each field on `model`."""
    for name, info in model.model_fields.items():
        yield from field_spellings(name, info)
