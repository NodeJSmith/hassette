"""Which source each setting's value came from.

Every settings source of a config build leaves one `SettingLayer` holding what it provided. A setting's value
comes from the highest-priority layer that holds it, and is a default when none does.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hassette_wire import SettingSource, SettingSourceKind
from pydantic import BaseModel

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

    def source_of(self, path: Sequence[str]) -> SettingSource:
        """Where the value of the setting at ``path`` (``("logging", "log_level")``) came from."""
        for layer in self.layers:
            if layer.holds(path):
                return SettingSource(kind=layer.kind, name=layer.name)
        return DEFAULT_SOURCE
