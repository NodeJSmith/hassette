"""Declarative registry of the tables managed by retention cleanup and the size failsafe.

Two lists live here, and they differ only by :attr:`RetentionTarget.failsafe_exempt`:
:data:`_RETENTION_TABLES` is the full set that age-based retention walks, and
:data:`_FAILSAFE_TABLES` is the subset the size failsafe is allowed to delete from.

Targets may overlap: ``debug log records`` selects the DEBUG rows of ``log_records``, which the
exempt ``log records`` target also covers. Both share ``log_retention_days``, so the overlap changes
nothing about which rows expire by age. It matters to the failsafe, where the exempt target
protects INFO and above and the DEBUG target makes persisted DEBUG lines the first thing deleted.
The age pass walks targets by ``priority`` too, so it reaches the DEBUG target first and ``log
records`` finds no expired DEBUG rows unless the DEBUG target hit its per-cycle batch cap.

:data:`TABLE_CLASSES` classifies every table the ``migrations_sql/`` chain leaves in ``hassette.db``,
and only telemetry tables may be retention or failsafe targets.

:data:`TELEMETRY_REFERENCES` records which tables reference a session or an app manifest, so retention
keeps both while any row still points at them.

The WHERE-clause builders live here too, since they read nothing but these definitions.
"""

import typing
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from hassette_wire import SourceTier

if typing.TYPE_CHECKING:
    from hassette.config.config import HassetteConfig


RUNS_AND_CALLS_PRIORITY = 4
"""The tier holding app runs and their calls to Home Assistant.

The size failsafe deletes a run and its calls together (``delete_runs_and_calls`` in ``failsafe.py``), since a run kept
without them would read as having made none. The age pass deletes each table in a step of its own, in list order, so
``executions`` is listed first: stopping between the two leaves calls without a run, never a run without its calls."""


class TableClass(StrEnum):
    """What a ``hassette.db`` table holds, which decides how its rows may be deleted.

    Every class is observed state: regenerable from the running process, its app code or its config, so
    deleting ``hassette.db`` costs history and nothing else. Owned state (data that originates in storage,
    such as app-declared entity values) never goes in ``hassette.db``; it lives in ``hassette-state.db``.
    See ``design/research/2026-11-19-persistence-model/research.md``.
    """

    TELEMETRY = "telemetry"
    """Append-only records of what the process did. The only class retention and the size failsafe
    may target."""
    REGISTRATION = "registration"
    """Identity rows upserted from app code or config (listeners, jobs, manifests). Pruned by the
    parent guard or reconcile once nothing references them, never by age or size."""
    PROJECTION = "projection"
    """Current status projected from process memory, rewritten on each projection run and deleted
    with its session."""


TABLE_CLASSES: dict[str, TableClass] = {
    "sessions": TableClass.TELEMETRY,
    "executions": TableClass.TELEMETRY,
    "log_records": TableClass.TELEMETRY,
    "blocking_events": TableClass.TELEMETRY,
    "api_writes": TableClass.TELEMETRY,
    "api_write_targets": TableClass.TELEMETRY,
    "listener_misses": TableClass.TELEMETRY,
    "lifecycle_events": TableClass.TELEMETRY,
    "counter_slices": TableClass.TELEMETRY,
    "listeners": TableClass.REGISTRATION,
    "scheduled_jobs": TableClass.REGISTRATION,
    "app_manifests": TableClass.REGISTRATION,
}
"""Class of every table the ``migrations_sql/`` chain leaves in ``hassette.db``.

A migration that adds a table must add it here; ``tests/unit/core/test_table_classes.py`` fails
otherwise. Owned state never goes in ``hassette.db`` (see :class:`TableClass`), so there is no
class for it."""


@dataclass(frozen=True)
class TelemetryReference:
    """The parent rows a ``hassette.db`` table's rows point at."""

    table: str
    references_session: bool = False
    """Whether the table's ``session_id`` column references ``sessions.id``."""
    app_key_column: str | None = None
    """The column that references ``app_manifests.app_key``, or ``None`` if the table has none."""


TELEMETRY_REFERENCES: tuple[TelemetryReference, ...] = (
    TelemetryReference("listeners", app_key_column="app_key"),
    TelemetryReference("scheduled_jobs", app_key_column="app_key"),
    TelemetryReference("executions", references_session=True),
    TelemetryReference("log_records", app_key_column="app_key"),
    TelemetryReference("blocking_events", references_session=True, app_key_column="app_key"),
    TelemetryReference("api_writes", references_session=True, app_key_column="app_key"),
    TelemetryReference("lifecycle_events", references_session=True, app_key_column="app_key"),
    TelemetryReference("counter_slices", references_session=True),
)
"""Every table that references ``sessions.id`` or ``app_manifests.app_key``, registration tables included.

A migration that adds a ``session_id`` or ``app_key`` column must record it here;
``tests/unit/core/test_table_classes.py`` fails otherwise."""


@dataclass(frozen=True)
class RetentionTarget:
    """Declarative specification for a table managed by retention cleanup and size failsafe."""

    table: str
    timestamp_col: str
    priority: int
    """Processing order, lower number first: the size failsafe's deletion chain and the age pass
    both walk targets by it. ``failsafe_exempt`` targets only use it for the age pass."""
    retention_days_getter: Callable[["HassetteConfig"], int]
    failsafe_label: str
    source_tier: SourceTier | None = None
    """Restrict this target to rows of one source tier. ``None`` means no tier filter (the
    target's table has no ``source_tier`` column, or every row in it should be managed together)."""
    level: Literal["DEBUG"] | None = None
    """Restrict this target to rows at one log ``level`` (``log_records`` only). ``None`` means no
    level filter. Only ``DEBUG`` is allowed: migration 022's partial index serves ``level = 'DEBUG'``,
    and a filter on another level would scan ``idx_lr_time`` instead."""
    failsafe_exempt: bool = False
    """Exclude this target from the size failsafe's emergency deletion, leaving it managed by
    age-based retention alone. Set for tables that are structurally small relative to the size
    limit — deleting them reclaims almost nothing while destroying the data most needed to
    diagnose whatever caused the overage. ``log records`` carries it, so INFO and above are never
    deleted by size; its DEBUG rows are still deleted by size through the ``debug log records``
    target."""


_RETENTION_TABLES: list[RetentionTarget] = [
    RetentionTarget(
        table="log_records",
        timestamp_col="timestamp",
        priority=0,
        retention_days_getter=lambda cfg: cfg.logging.log_retention_days,
        failsafe_label="debug log records",
        level="DEBUG",
    ),
    RetentionTarget(
        table="listener_misses",
        timestamp_col="last_ts",
        priority=1,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="listener misses",
    ),
    RetentionTarget(
        table="executions",
        timestamp_col="execution_start_ts",
        priority=2,
        retention_days_getter=lambda cfg: cfg.database.framework_retention_days,
        failsafe_label="framework executions",
        source_tier="framework",
    ),
    RetentionTarget(
        table="blocking_events",
        timestamp_col="detected_ts",
        priority=3,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="blocking events",
    ),
    RetentionTarget(
        table="executions",
        timestamp_col="execution_start_ts",
        priority=RUNS_AND_CALLS_PRIORITY,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="app executions",
        source_tier="app",
    ),
    RetentionTarget(
        table="api_writes",
        timestamp_col="sent_ts",
        priority=RUNS_AND_CALLS_PRIORITY,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="api writes",
    ),
    RetentionTarget(
        table="log_records",
        timestamp_col="timestamp",
        priority=5,
        retention_days_getter=lambda cfg: cfg.logging.log_retention_days,
        failsafe_label="log records",
        failsafe_exempt=True,
    ),
    RetentionTarget(
        table="lifecycle_events",
        timestamp_col="ts",
        priority=6,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="lifecycle events",
        failsafe_exempt=True,
    ),
    RetentionTarget(
        table="counter_slices",
        timestamp_col="last_ts",
        priority=7,
        retention_days_getter=lambda cfg: cfg.database.retention_days,
        failsafe_label="counter slices",
        failsafe_exempt=True,
    ),
]

_FAILSAFE_TABLES: list[RetentionTarget] = [t for t in _RETENTION_TABLES if not t.failsafe_exempt]
"""Subset of :data:`_RETENTION_TABLES` the size failsafe may delete from, in the same order.

``sessions`` is in neither list: age-based retention deletes it in the parent-guard phase
(``DatabaseRetentionMixin._run_parent_guard_deletes``), and the size failsafe never reclaims it,
since the table is small relative to the size limit."""


def session_unreferenced_sql() -> str:
    """Build the condition that no row in :data:`TELEMETRY_REFERENCES` references the ``sessions`` row."""
    return " AND ".join(
        f"NOT EXISTS (SELECT 1 FROM {ref.table} WHERE session_id = sessions.id)"
        for ref in TELEMETRY_REFERENCES
        if ref.references_session
    )


def app_manifest_unreferenced_sql() -> str:
    """Build the condition that no row in :data:`TELEMETRY_REFERENCES` references the ``app_manifests`` row."""
    return " AND ".join(
        f"NOT EXISTS (SELECT 1 FROM {ref.table} WHERE {ref.table}.{ref.app_key_column} = app_manifests.app_key)"
        for ref in TELEMETRY_REFERENCES
        if ref.app_key_column is not None
    )


def row_filter_terms(target: RetentionTarget) -> tuple[list[str], list[Any]]:
    """Return ``target``'s row-filter terms (``source_tier``, ``level``) and their parameters."""
    terms: list[str] = []
    params: list[Any] = []
    if target.source_tier:
        terms.append("source_tier = ?")
        params.append(target.source_tier)
    if target.level is not None:
        terms.append("level = ?")
        params.append(target.level)
    return terms, params


def build_filter_where(target: RetentionTarget) -> tuple[str, list[Any]]:
    """Build a ``WHERE`` clause (with trailing space) from ``target``'s row filters.

    Returns an empty clause when ``target`` carries no filter. Shared by the size failsafe's
    delete and its stale-row probe, which filter by target alone (no age cutoff).
    """
    terms, params = row_filter_terms(target)
    if not terms:
        return "", []
    return f"WHERE {' AND '.join(terms)} ", params


def build_age_where(target: RetentionTarget, cutoff: float) -> tuple[str, list[Any]]:
    """Build the age-cutoff condition (plus the target's row filters) for ``target``.

    Returns the conditions without the ``WHERE`` keyword, which the caller writes. Shared by the
    age-based retention delete and its stale-row probe.
    """
    terms, params = row_filter_terms(target)
    terms.append(f"{target.timestamp_col} < ?")
    params.append(cutoff)
    return " AND ".join(terms), params
