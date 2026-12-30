"""Which source each setting's value came from.

Each settings source of a `HassetteConfig` build leaves a `SettingLayer` holding what it provided. A setting's value
comes from the highest-priority layer that holds it, and is a default when none does.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hassette_wire import SettingSource, SettingSourceKind
from pydantic import BaseModel

from hassette.config.locations import ENV_NESTED_DELIMITER, SETTINGS_ENV_PREFIX

DEFAULT_SOURCE = SettingSource(kind="default")


@dataclass(frozen=True)
class SettingLayer:
    """What one settings source provided, keyed by setting name."""

    kind: SettingSourceKind
    data: Mapping[str, Any]
    name: str | None = None
    """The file the layer was read from, for the file kinds."""

    def holds(self, path: Sequence[str]) -> bool:
        """Whether this layer provides the setting at ``path``.

        A value that isn't a table but sits above the end of ``path`` (a list of app instances, say) provides
        everything under it.
        """
        node: Any = self.data
        for part in path:
            if isinstance(node, BaseModel):  # a model passed as an init kwarg provides only what was set on it
                node = {name: getattr(node, name) for name in node.model_fields_set}
            if not isinstance(node, Mapping):
                return True
            if part not in node:
                return False
            node = node[part]
        return True


@dataclass(frozen=True)
class Provenance:
    """The layers of one config build, highest priority first."""

    layers: tuple[SettingLayer, ...] = ()
    environ: Mapping[str, str] = field(default_factory=dict, repr=False)
    """The process environment the layers were read from, to name the variable that set a value."""
    env_names: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """For a setting with aliases, the variable names that set it."""
    cli_flags: Mapping[str, str] = field(default_factory=dict)
    """The command-line flag behind each init kwarg that came from one, keyed by setting name."""

    def source_of(self, path: Sequence[str]) -> SettingSource:
        """Where the value of the setting at ``path`` (``("logging", "log_level")``) came from."""
        for layer in self.layers:
            if not layer.holds(path):
                continue
            if layer.kind == "argument" and (flag := self.cli_flags.get(path[0])) is not None:
                return SettingSource(kind="cli_flag", name=flag)
            name = self.env_var_name(path) if layer.kind == "env_var" else layer.name
            return SettingSource(kind=layer.kind, name=name)
        return DEFAULT_SOURCE

    def env_var_name(self, path: Sequence[str]) -> str | None:
        """The variable that set the setting at ``path``: its own, or the one holding the whole group as JSON."""
        written = {name.lower(): name for name, value in self.environ.items() if value}
        for depth in range(len(path), 0, -1):
            joined = ENV_NESTED_DELIMITER.join(path[:depth])
            for candidate in self.env_names.get(joined, (f"{SETTINGS_ENV_PREFIX}{joined}",)):
                if (name := written.get(candidate.lower())) is not None:
                    return name
        return None
