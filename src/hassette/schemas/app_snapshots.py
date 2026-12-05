"""Snapshot dataclasses for app instance and manifest state.

These are pure-data types produced by ``core.AppRegistry`` and consumed by
``hassette.web`` response mapping. Moving them to ``schemas`` (below both)
removes the ``web → core`` import cycle.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from hassette_wire import AppStatus, NeedsRestart, ResourceStatus
from whenever import ZonedDateTime

if TYPE_CHECKING:
    # hassette.integration imports config, which imports app, which imports the events that import this module.
    from hassette.integration.declarations import CommittedEntity

APP_STATUS_KEYS = tuple(AppStatus)


@dataclass(frozen=True)
class NeedsRestartInfo:
    """Why an app instance needs a hassette restart: a teardown left work that may still be running."""

    reason: str
    flagged_at: ZonedDateTime
    pending_tasks: tuple[str, ...] = ()
    """Names of the tasks still pending when the teardown ended, from the outcome's ``still_running``. It can
    be empty when the teardown is flagged for incomplete evidence alone (its shutdown raised, for example)."""

    def to_wire(self) -> NeedsRestart:
        """The wire ``NeedsRestart``, with ``flagged_at`` in epoch seconds (sub-second precision kept).

        Lives here rather than in ``web/mappers.py`` because both the REST mappers and the WS dispatcher
        (``RuntimeQueryService``, in core) send it.
        """
        return NeedsRestart(
            reason=self.reason,
            pending_tasks=list(self.pending_tasks),
            flagged_at=self.flagged_at.timestamp(unit="nanosecond") / 1e9,
        )


@dataclass(frozen=True)
class AppInstanceInfo:
    """Snapshot of a single app instance for status queries."""

    app_key: str
    instance_name: str
    class_name: str
    status: ResourceStatus
    error: Exception | None = None
    """The live exception that failed this instance. In-process only; never serialized."""
    error_message: str | None = None
    """Serializable text form of ``error``'s message, which the web API and CLI read."""
    error_traceback: str | None = None
    """Serializable text form of ``error``'s traceback, which the web API and CLI read."""
    owner_id: str | None = None
    in_current_config: bool = True
    """False for an instance still tracked under a name outside the app's config, such as one left
    running after its config block was removed. Such an instance accepts only ``stop``; ``start``
    and ``reload`` return 404."""
    needs_restart: NeedsRestartInfo | None = None
    """Set when a teardown of this instance left work that may still be running. Such an instance reports
    FAILED until hassette restarts."""
    debug_capture: bool = False
    """Whether debug capture is on for this instance (spec 148). Held for a stopped instance too, whose levels
    apply when it starts."""
    entities: tuple["CommittedEntity", ...] | None = None
    """The instance's declared entities in key order, attached only for the app list, the one response carrying
    the revision they were read at; ``None`` everywhere else, meaning not included."""


@dataclass(frozen=True)
class AppStatusSnapshot:
    """Immutable snapshot of every tracked app instance and its per-instance ``ResourceStatus``.

    Instance-level, unlike the app-level ``AppStatus`` on ``AppManifestInfo``.
    """

    instances: tuple[AppInstanceInfo, ...] = ()
    only_apps: tuple[str, ...] = ()
    """App keys in the exclusive-app filter, sorted; empty when no filter is set."""

    def __post_init__(self) -> None:
        # frozen=True blocks attribute assignment, not mutation of a passed-in list; copy each
        # container so the caller's object can't alias into the snapshot.
        object.__setattr__(self, "instances", tuple(self.instances))
        object.__setattr__(self, "only_apps", tuple(self.only_apps))

    @property
    def total_count(self) -> int:
        """Number of tracked app instances."""
        return len(self.instances)

    @property
    def running_count(self) -> int:
        """Number of running app instances.

        Counts any status but FAILED (``is_failed_info``), so STARTING, STOPPING etc. count.
        """
        return sum(1 for i in self.instances if not is_failed_info(i))

    @property
    def failed_count(self) -> int:
        """Number of failed app instances, including ones flagged needs-restart."""
        return sum(1 for i in self.instances if is_failed_info(i))


@dataclass(frozen=True)
class AppManifestInfo:
    """Snapshot of a single app manifest with derived runtime status."""

    app_key: str
    class_name: str
    display_name: str
    filename: str
    enabled: bool
    status: AppStatus
    status_revision: int
    """The registry's ``status_revision`` when this snapshot was read; it covers ``status`` and ``instances``."""
    # Placed after `status` (not next to `enabled`, where it sits in AppManifest/AppSummary)
    # because dataclass rules forbid a defaulted field before the non-default `status`.
    autostart: bool = True
    description: str | None = None
    block_reason: str | None = None
    instance_count: int = 0
    """Number of configured instances, including ones not currently tracked (never started, or
    independently stopped) — always ``len(instances)``."""
    instances: tuple[AppInstanceInfo, ...] = ()
    """One entry per configured instance. An untracked instance (never started, or independently
    stopped) is a synthetic ``ResourceStatus.STOPPED`` placeholder, not omitted."""
    error_message: str | None = None
    error_traceback: str | None = None
    in_current_config: bool = True
    """True if the app is present in the currently-loaded config; False for an app removed from it. App lists
    return a removed app only while one of its instances is flagged needs-restart; ``GET /apps/{app_key}``
    returns it until its recorded history ages out."""
    needs_restart_count: int = 0
    """Number of ``instances`` flagged needs-restart."""

    def __post_init__(self) -> None:
        # Same defensive copy as AppStatusSnapshot.__post_init__.
        object.__setattr__(self, "instances", tuple(self.instances))


@dataclass(frozen=True)
class AppFullSnapshot:
    """Full manifest-based snapshot including all configured apps."""

    manifests: tuple[AppManifestInfo, ...] = ()
    only_apps: tuple[str, ...] = ()
    """App keys in the exclusive-app filter, sorted; empty when no filter is set."""
    total: int = 0
    status_counts: Mapping[AppStatus, int] = field(
        default_factory=lambda: dict.fromkeys(APP_STATUS_KEYS, 0), hash=False
    )
    """Manifest counts keyed by ``AppStatus``, with every member present. Read-only: stored as a
    ``MappingProxyType`` over a defensive copy of whatever mapping was passed in. Excluded from
    ``__hash__`` because ``MappingProxyType`` is unhashable; still compared by ``__eq__``."""

    def __post_init__(self) -> None:
        # Same defensive copy as AppStatusSnapshot.__post_init__.
        object.__setattr__(self, "manifests", tuple(self.manifests))
        object.__setattr__(self, "only_apps", tuple(self.only_apps))
        object.__setattr__(self, "status_counts", MappingProxyType(dict(self.status_counts)))


def is_failed_info(info: AppInstanceInfo) -> bool:
    """Whether an instance snapshot's status is FAILED (a flagged instance is always FAILED)."""
    return info.status is ResourceStatus.FAILED


def tally_app_statuses(manifests: Iterable[AppManifestInfo]) -> dict[AppStatus, int]:
    """Count manifests by status.

    Returns one count per ``AppStatus`` member.

    Unrecognized status values are silently skipped rather than raising a ``KeyError`` — this
    tallies manifests from both the in-memory registry (status always one of the known values)
    and DB-sourced rows overlaid with runtime state, where a future/drifted status value should
    degrade gracefully instead of crashing the response.
    """
    counts: dict[AppStatus, int] = dict.fromkeys(APP_STATUS_KEYS, 0)
    for m in manifests:
        if m.status in counts:
            counts[m.status] += 1
    return counts


@dataclass(frozen=True)
class AppListingSnapshot:
    """The app list's manifests with each instance's declared entities, and the revision they were read at.

    Built in one synchronous step, so ``entity_revision`` covers every entity it carries.
    """

    manifests: tuple[AppManifestInfo, ...]
    boot_id: str
    entity_revision: int


__all__ = [
    "APP_STATUS_KEYS",
    "AppFullSnapshot",
    "AppInstanceInfo",
    "AppListingSnapshot",
    "AppManifestInfo",
    "AppStatusSnapshot",
    "NeedsRestartInfo",
    "is_failed_info",
    "tally_app_statuses",
]
