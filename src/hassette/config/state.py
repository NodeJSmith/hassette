"""What the config sources last said, what Hassette runs with, and how the two differ.

A reload adopts only the app-facing settings (`RELOADABLE_SETTINGS`). Every other setting keeps the value
Hassette started with, and one that changed on disk since then is recorded here as waiting for a restart.
"""

import logging
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hassette_wire import SettingSource
from pydantic import BaseModel, SecretStr
from whenever import Instant

from hassette.config.classes import ExcludeExtrasMixin
from hassette.config.provenance import DEFAULT_SOURCE, Provenance

if TYPE_CHECKING:
    from hassette.config.config import HassetteConfig

LOGGER = logging.getLogger(__name__)

MTIME_SLACK_SECONDS = 1
"""How far a file's modification time can trail the clock: filesystems stamp it from a coarser one."""

RELOADABLE_SETTINGS = ("apps", "only_apps")
"""The settings a reload adopts: which apps there are, where their code is, their config, and which of them run.

Everything else configures the process itself. Services read it once when they start, so adopting it would leave
``hassette.config`` describing settings the process isn't using; those changes wait for a restart.
"""

DERIVED_APPS_FIELDS = frozenset({"apps", "manifests"})
"""The `AppsConfig` fields built from the app tables, which aren't settings of their own."""


@dataclass(frozen=True)
class PendingRestart:
    """A setting whose value on disk differs from the running one."""

    key: str
    old: Any
    new: Any
    changed_at: Instant
    source: SettingSource
    """Where the new value comes from."""

    @property
    def secret(self) -> bool:
        """Whether either value is a secret."""
        return isinstance(self.old, SecretStr) or isinstance(self.new, SecretStr)


@dataclass
class ConfigState:
    """The record of one running config. `HassetteConfig` creates it and updates it on every reload."""

    boot_values: Mapping[str, Any] = field(repr=False)
    """Each setting as loaded at startup, keyed by dotted name."""
    boot_provenance: Provenance = field(repr=False)
    latest_provenance: Provenance = field(repr=False)
    """The provenance of the last successful load."""
    loaded_at: Instant
    """When the last successful load started reading."""
    pending: dict[str, PendingRestart] = field(default_factory=dict)
    """Settings that need a restart to take effect, keyed by dotted name."""

    @classmethod
    def from_load(cls, values: Mapping[str, Any], provenance: Provenance) -> "ConfigState":
        """The state of a config that was just built."""
        return cls(values, provenance, provenance, Instant.now())

    def source_of(self, key: str) -> SettingSource:
        """Where the running value of the setting ``key`` came from."""
        path = key.split(".")
        provenance = self.latest_provenance if path[0] in RELOADABLE_SETTINGS else self.boot_provenance
        return provenance.source_of(path)

    def accept(self, values: Mapping[str, Any], provenance: Provenance, *, read_at: Instant) -> None:
        """Record a successful reload that started reading ``values`` at ``read_at``."""
        saved_since = self.loaded_at.subtract(seconds=MTIME_SLACK_SECONDS)
        self.latest_provenance = provenance
        self.loaded_at = read_at

        previous = self.pending
        self.pending = {}
        for key, new in values.items():
            old = self.boot_values[key]
            if key.split(".")[0] in RELOADABLE_SETTINGS or old == new:
                continue
            path = key.split(".")
            source = provenance.source_of(path)
            # A default that moved because another setting did (each service's log level) isn't a change of its own.
            if source == DEFAULT_SOURCE and self.boot_provenance.source_of(path) == DEFAULT_SOURCE:
                continue
            seen = previous.get(key)
            changed_at = seen.changed_at if seen is not None and seen.new == new else saved_at(source, saved_since)
            self.pending[key] = PendingRestart(key, old, new, changed_at, source)

        new_changes = {key: change.new for key, change in self.pending.items()}
        if new_changes and new_changes != {key: change.new for key, change in previous.items()}:
            LOGGER.warning(
                "Settings changed on disk that need a Hassette restart; the running values stay in use: %s",
                ", ".join(sorted(new_changes)),
            )


def saved_at(source: SettingSource, saved_since: Instant) -> Instant:
    """When the file a new value came from was saved.

    Now, when the value didn't come from a readable file, or its file wasn't saved after ``saved_since``: an edit
    that removes an override leaves the value to a file nobody touched.
    """
    if source.kind in ("config_file", "env_file") and source.name is not None:
        try:
            saved = Instant.from_timestamp(Path(source.name).stat().st_mtime)
        except OSError:
            LOGGER.debug("Can't stat %s", source.name, exc_info=True)
        else:
            if saved >= saved_since:
                return saved
    return Instant.now()


def setting_items(config: "HassetteConfig") -> Iterator[tuple[str, Any]]:
    """Every setting of ``config`` as ``(dotted name, value)``, with each group's settings listed separately."""
    for name in type(config).model_fields:
        value = getattr(config, name)
        if isinstance(value, ExcludeExtrasMixin) and isinstance(value, BaseModel):
            for sub_name in type(value).model_fields:
                if name == "apps" and sub_name in DERIVED_APPS_FIELDS:
                    continue
                yield f"{name}.{sub_name}", getattr(value, sub_name)
        else:
            yield name, value
