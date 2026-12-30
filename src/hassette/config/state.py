"""What the config sources last said, what Hassette runs with, and how the two differ.

A reload adopts only the app-facing settings (`RELOADABLE_SETTINGS`). Every other setting keeps the value
Hassette started with, and one that changed on disk since then is recorded here as waiting for a restart.
"""

import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hassette_wire import SettingSource
from pydantic import BaseModel, SecretStr, ValidationError
from whenever import Instant

from hassette.config.classes import ExcludeExtrasMixin
from hassette.config.provenance import DEFAULT_SOURCE, Provenance
from hassette.exceptions import ConfigError, InvalidAppConfigError
from hassette.utils.exception_utils import validation_summary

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


@dataclass(frozen=True)
class RejectedLoad:
    """A reload that found the config invalid, so nothing changed."""

    message: str
    """What is wrong. Never repeats a secret; another rejected value, such as a time zone, can be quoted."""
    rejected_at: Instant
    file: Path | None
    """The file the mistake is most likely in: the one the error names, else the last one saved since the config was
    read. ``None`` when no file changed."""
    file_saved_at: Instant | None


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
    files: Sequence[Path]
    """Every file a load reads if it exists."""
    file_times: Mapping[Path, float]
    """The modification time of each config file as of the last successful load."""
    rejected: RejectedLoad | None = None
    """Set while the last reload was rejected."""
    pending: dict[str, PendingRestart] = field(default_factory=dict)
    """Settings that need a restart to take effect, keyed by dotted name."""

    @classmethod
    def from_load(
        cls,
        values: Mapping[str, Any],
        provenance: Provenance,
        files: Sequence[Path],
        file_times: Mapping[Path, float],
        *,
        read_at: Instant,
    ) -> "ConfigState":
        """The state of a config that was just built, having started reading at ``read_at``."""
        return cls(values, provenance, provenance, read_at, files, file_times)

    def setting_sources(self) -> dict[str, SettingSource]:
        """Where the running value of every setting came from, keyed by dotted name."""
        return {key: self.source_of(key) for key in self.boot_values}

    def source_of(self, key: str) -> SettingSource:
        """Where the running value of the setting ``key`` came from."""
        path = key.split(".")
        provenance = self.latest_provenance if path[0] in RELOADABLE_SETTINGS else self.boot_provenance
        return provenance.source_of(path)

    def unread_files(self) -> dict[Path, Instant | None]:
        """The config files saved, added or deleted since the last successful load, with when each was saved.

        A deleted file has no save time.
        """
        now = read_file_times(self.files)
        return {
            path: Instant.from_timestamp(now[path]) if path in now else None
            for path in sorted({*now, *self.file_times})
            if now.get(path) != self.file_times.get(path)
        }

    def reject(self, exc: Exception) -> None:
        """Record a reload that failed with ``exc``."""
        message = describe_rejection(exc)
        path = exc.path if isinstance(exc, ConfigError) else None
        if path is None and self.rejected is not None and self.rejected.message == message:
            path = self.rejected.file  # the same mistake still stands, whatever was saved since
        if path is None:
            path = latest_saved(self.unread_files())
        saved_at_time = read_file_times([path]).get(path) if path is not None else None
        self.rejected = RejectedLoad(
            message=message,
            rejected_at=Instant.now(),
            file=path,
            file_saved_at=Instant.from_timestamp(saved_at_time) if saved_at_time is not None else None,
        )

    def accept(
        self, values: Mapping[str, Any], provenance: Provenance, file_times: Mapping[Path, float], *, read_at: Instant
    ) -> None:
        """Record a successful reload that started reading ``values`` at ``read_at``."""
        self.rejected = None
        self.file_times = file_times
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


def latest_saved(changed: Mapping[Path, Instant | None]) -> Path | None:
    """The file of ``changed`` saved last; a deleted one only when nothing was saved."""
    saved = {path: at for path, at in changed.items() if at is not None}
    if saved:
        return max(saved, key=saved.__getitem__)
    return next(iter(changed), None)


def read_file_times(files: Iterable[Path]) -> dict[Path, float]:
    """The modification time of each of ``files`` that exists."""
    times: dict[Path, float] = {}
    for path in files:
        try:
            times[path] = path.stat().st_mtime
        except FileNotFoundError:
            continue  # most candidates, such as local overlays, usually don't exist
        except OSError:
            LOGGER.debug("Can't stat %s", path, exc_info=True)
    return times


def describe_rejection(exc: Exception) -> str:
    """Why the config on disk was rejected, without pydantic's copy of the rejected input: it can be a secret."""
    if not isinstance(exc, ConfigError):
        return "The configuration could not be read; see the Hassette log"
    if not isinstance(exc.__cause__, ValidationError):
        return f"The configuration is invalid: {exc}"
    app = f"app {exc.app_key!r}: " if isinstance(exc, InvalidAppConfigError) else ""
    summary = validation_summary(exc.__cause__.errors())
    return f"The configuration is invalid: {app}{summary}"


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
