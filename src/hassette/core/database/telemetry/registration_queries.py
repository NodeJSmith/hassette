"""Registration-level telemetry query methods: listener and job summaries, listener near-misses, slow handlers."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hassette_wire import JobSummary, ListenerMiss, QuerySourceTier

from hassette.core.database.telemetry.helpers import (
    CAUSED_BY_SUBQUERY,
    LISTENER_MISS_NO_FILTER,
    SQL_FAILED_STATUSES,
    SQL_KIND_HANDLER,
    SQL_KIND_JOB,
    SQL_NO_FILTER,
    SQL_REFUSED_OUTCOMES,
    SQL_STATUS_CANCELLED,
    SQL_STATUS_ERROR,
    SQL_STATUS_SKIPPED,
    SQL_STATUS_SUCCESS,
    SQL_STATUS_TIMED_OUT,
    active_registration_views,
    fetch_all_as_dicts,
    instance_clause,
    ran_duration_sql,
    since_clause,
    source_tier_clause,
    trigger_from_row,
)
from hassette.core.database.telemetry.insert_params import TRIGGER_COLUMNS
from hassette.schemas.listener_models import ListenerSummaryRow, SlowHandlerRecord
from hassette.schemas.query_constants import DEFAULT_QUERY_LIMIT
from hassette.types.types import APP_SOURCE_TIER

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

    import aiosqlite

LISTENER_MISS_SELECT_COLUMNS = (
    "m.hour_ts, m.reason, m.filter, m.count, m.first_ts, m.last_ts, "
    + ", ".join(f"m.{column}" for column in TRIGGER_COLUMNS)
    + ", "
    + CAUSED_BY_SUBQUERY.format(alias="m")
)


@dataclass(frozen=True)
class RegistrationSummarySource:
    """The per-kind pieces of a registration summary query; see ``build_registration_summary_query``."""

    view_for_tier: Callable[[QuerySourceTier], str]
    """Returns the ``active_*`` view holding this registration type's live rows for a source tier."""

    alias: str
    """SQL alias for the view; ``select_columns`` must reference the view through it."""

    fk_column: str
    """Column on ``executions`` holding the registration row's ``id``."""

    kind: str
    """SQL literal for the ``executions.kind`` value belonging to this registration type."""

    select_columns: str
    """Registration columns and execution aggregates, with no trailing comma; ``e`` is the executions row."""


LISTENER_SUMMARY_SOURCE = RegistrationSummarySource(
    view_for_tier=lambda source_tier: active_registration_views(source_tier)[0],
    alias="l",
    fk_column="listener_id",
    kind=SQL_KIND_HANDLER,
    select_columns=f"""
                l.id AS listener_id,
                l.app_key,
                l.instance_name,
                l.handler_method,
                l.topic,
                l.debounce,
                l.throttle,
                l.once,
                l.predicate_description,
                l.human_description,
                l.filters,
                l.source_location,
                l.registration_source,
                l.source_tier,
                l.immediate,
                l.duration,
                l.entity_id,
                l.mode,
                l.backpressure,
                COUNT(e.rowid) AS total_invocations,
                SUM(CASE WHEN e.status = {SQL_STATUS_SUCCESS} THEN 1 ELSE 0 END) AS successful,
                SUM(CASE WHEN e.status = {SQL_STATUS_ERROR} THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN e.is_di_failure = 1 THEN 1 ELSE 0 END) AS di_failures,
                SUM(CASE WHEN e.status = {SQL_STATUS_CANCELLED} THEN 1 ELSE 0 END) AS cancelled,
                SUM(CASE WHEN e.status = {SQL_STATUS_TIMED_OUT} THEN 1 ELSE 0 END) AS timed_out,
                SUM(CASE WHEN e.thread_leaked = 1 THEN 1 ELSE 0 END) AS thread_leaked,
                COALESCE(SUM(e.duration_ms), 0.0) AS total_duration_ms,
                COALESCE(AVG(e.duration_ms), 0.0) AS avg_duration_ms,
                MIN(e.duration_ms) AS min_duration_ms,
                MAX(e.duration_ms) AS max_duration_ms,
                MAX(e.execution_start_ts) AS last_invoked_at""",
)

JOB_SUMMARY_SOURCE = RegistrationSummarySource(
    view_for_tier=lambda source_tier: active_registration_views(source_tier)[1],
    alias="sj",
    fk_column="job_id",
    kind=SQL_KIND_JOB,
    select_columns=f"""
                sj.id AS job_id,
                sj.app_key,
                sj.instance_name,
                sj.job_name,
                sj.handler_method,
                sj.trigger_type,
                sj.trigger_label,
                sj.trigger_detail,
                sj.args_json,
                sj.kwargs_json,
                sj.source_location,
                sj.registration_source,
                sj.source_tier,
                sj."group" AS "group",
                sj.mode,
                sj.predicate_description,
                sj.human_description,
                sj.schedule_status,
                sj.schedule_status_reason,
                COUNT(e.rowid) AS total_executions,
                SUM(CASE WHEN e.status = {SQL_STATUS_SUCCESS} THEN 1 ELSE 0 END) AS successful,
                SUM(CASE WHEN e.status = {SQL_STATUS_ERROR} THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN e.status = {SQL_STATUS_CANCELLED} THEN 1 ELSE 0 END) AS cancelled,
                SUM(CASE WHEN e.status = {SQL_STATUS_TIMED_OUT} THEN 1 ELSE 0 END) AS timed_out,
                SUM(CASE WHEN e.status = {SQL_STATUS_SKIPPED} THEN 1 ELSE 0 END) AS skipped,
                SUM(CASE WHEN e.thread_leaked = 1 THEN 1 ELSE 0 END) AS thread_leaked,
                MAX(e.execution_start_ts) AS last_executed_at,
                COALESCE(SUM(e.duration_ms), 0.0) AS total_duration_ms,
                COALESCE(AVG({ran_duration_sql("e")}), 0.0) AS avg_duration_ms,
                MIN({ran_duration_sql("e")}) AS min_duration_ms,
                MAX({ran_duration_sql("e")}) AS max_duration_ms""",
)


class RegistrationQueriesMixin:
    """Listener/job registration-summary query methods, mixed into TelemetryQueryService."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"

    async def get_listener_summary(
        self,
        app_key: str | None = None,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier = APP_SOURCE_TIER,
    ) -> list[ListenerSummaryRow]:
        """Return per-listener summaries, optionally filtered to a specific app instance.

        When ``app_key`` is ``None``, returns all listeners across all apps. When ``app_key`` is
        provided, returns only listeners for that app, narrowed to ``instance_name`` when given.

        Args:
            app_key: The app key to filter by. ``None`` returns all apps.
            instance_name: The instance to filter by, or ``None`` for every instance of the app.
                Ignored when ``app_key`` is ``None``.
            since: When provided, restrict invocation counts to records with
                ``execution_start_ts >= since`` (Unix epoch float).
            source_tier: Filter listeners by source tier.
        """
        query, params = build_registration_summary_query(
            LISTENER_SUMMARY_SOURCE,
            app_key=app_key,
            instance_name=instance_name,
            since=since,
            source_tier=source_tier,
        )
        rows = await fetch_all_as_dicts(self.execute(query, params))
        return [ListenerSummaryRow.model_validate(row) for row in rows]

    async def get_listener_misses(
        self, listener_id: int, *, limit: int = DEFAULT_QUERY_LIMIT, since: float | None = None
    ) -> list[ListenerMiss]:
        """Return a listener's near-miss rollups, most recent last drop first.

        Args:
            listener_id: The listener row id.
            limit: Maximum number of rows to return.
            since: When provided, restrict to rows whose last drop is at or after it (Unix epoch float).
        """
        since_sql, since_params = since_clause(since, "m.last_ts")
        query = f"""
            SELECT {LISTENER_MISS_SELECT_COLUMNS}
            FROM listener_misses m
            WHERE m.listener_id = :listener_id {since_sql}
            ORDER BY m.last_ts DESC
            LIMIT :limit
        """
        params = {"listener_id": listener_id, "limit": limit, **since_params}
        rows = await fetch_all_as_dicts(self.execute(query, params))
        return [listener_miss_from_row(row) for row in rows]

    async def get_job_summary(
        self,
        app_key: str | None = None,
        instance_name: str | None = None,
        since: float | None = None,
        source_tier: QuerySourceTier = APP_SOURCE_TIER,
    ) -> list[JobSummary]:
        """Return per-job summaries, optionally filtered to a specific app instance.

        When ``app_key`` is ``None``, returns all jobs across all apps. When ``app_key`` is
        provided, returns only jobs for that app, narrowed to ``instance_name`` when given.

        Args:
            app_key: The app key to filter by. ``None`` returns all apps.
            instance_name: The instance to filter by, or ``None`` for every instance of the app.
                Ignored when ``app_key`` is ``None``.
            since: When provided, restrict execution counts to records with
                ``execution_start_ts >= since`` (Unix epoch float).
            source_tier: Filter jobs by source tier.
        """
        query, params = build_registration_summary_query(
            JOB_SUMMARY_SOURCE,
            app_key=app_key,
            instance_name=instance_name,
            since=since,
            source_tier=source_tier,
        )
        rows = await fetch_all_as_dicts(self.execute(query, params))
        return [JobSummary.model_validate(row) for row in rows]

    async def get_slow_handlers(
        self,
        threshold_ms: float,
        limit: int = DEFAULT_QUERY_LIMIT,
        source_tier: QuerySourceTier = APP_SOURCE_TIER,
    ) -> list[SlowHandlerRecord]:
        """Return handler executions whose duration exceeds threshold_ms.

        Args:
            threshold_ms: Only return executions slower than this value.
            limit: Maximum number of records to return.
            source_tier: Filter by ``source_tier`` on executions.
        """
        tier_clause, tier_params = source_tier_clause(source_tier, "e")
        query = f"""
            SELECT
                l.app_key,
                l.handler_method,
                l.topic,
                e.execution_start_ts,
                e.duration_ms,
                e.source_tier
            FROM executions e
            JOIN listeners l ON l.id = e.listener_id
            WHERE e.kind = {SQL_KIND_HANDLER}
              AND e.duration_ms > :threshold_ms
              {tier_clause}
            ORDER BY e.duration_ms DESC
            LIMIT :limit
        """
        rows = await fetch_all_as_dicts(
            self.execute(query, {"threshold_ms": threshold_ms, "limit": limit, **tier_params})
        )
        return [SlowHandlerRecord.model_validate(row) for row in rows]


def build_registration_summary_query(
    source: RegistrationSummarySource,
    *,
    app_key: str | None,
    instance_name: str | None,
    since: float | None,
    source_tier: QuerySourceTier,
) -> tuple[str, dict[str, Any]]:
    """Build the per-registration summary query and its bind parameters.

    Every live registration row (each row of ``source``'s ``active_*`` view for the tier) is left-joined
    to its executions (restricted by ``since``) for the aggregate columns, to its most recent failed
    execution (via the ``ranked_errors`` CTE) for the ``last_err`` columns, and to the ``refused`` CTE for
    ``refused_call_count``. When ``app_key`` is ``None``
    no app/instance filter is applied; otherwise ``instance_name`` narrows to one instance, and ``None``
    covers every instance of the app.
    """
    alias = source.alias
    since_join_clause, since_params = since_clause(since, "e.execution_start_ts")
    since_err_clause, _ = since_clause(since, "e_err.execution_start_ts")
    since_sent_clause, _ = since_clause(since, "w.sent_ts")
    since_run_clause, _ = since_clause(since, "x.execution_start_ts")
    since_refused_clause = f"{since_sent_clause} {since_run_clause}"

    if app_key is not None:
        instance_sql, instance_params = instance_clause(instance_name, f"{alias}.instance_name")
        where_clause = f"{alias}.app_key = :app_key {instance_sql}"
        params: dict[str, Any] = {"app_key": app_key, **since_params, **instance_params}
    else:
        where_clause = SQL_NO_FILTER
        params = {**since_params}

    query = f"""
            WITH ranked_errors AS (
                SELECT e_err.{source.fk_column}, e_err.execution_id, e_err.error_type, e_err.error_message,
                       e_err.error_traceback, e_err.execution_start_ts,
                       ROW_NUMBER() OVER (
                           PARTITION BY e_err.{source.fk_column} ORDER BY e_err.execution_start_ts DESC
                       ) AS rn
                FROM executions e_err
                WHERE e_err.kind = {source.kind}
                  AND e_err.status IN {SQL_FAILED_STATUSES} {since_err_clause}
            ),
            refused AS (
                -- Walks the refused calls, which are few, rather than every execution: CROSS JOIN makes SQLite
                -- keep api_writes as the outer loop. A call is sent after
                -- its run starts, so the sent_ts bound drops nothing and lets idx_aw_refused narrow the walk.
                SELECT x.{source.fk_column} AS registration_id, COUNT(*) AS refused_call_count
                FROM api_writes w
                CROSS JOIN executions x ON x.execution_id = w.execution_id
                WHERE w.outcome IN {SQL_REFUSED_OUTCOMES} {since_refused_clause}
                GROUP BY x.{source.fk_column}
            )
            SELECT {source.select_columns},
                COALESCE(refused.refused_call_count, 0) AS refused_call_count,
                last_err.error_type AS last_error_type,
                last_err.error_message AS last_error_message,
                last_err.execution_start_ts AS last_error_ts,
                last_err.error_traceback AS last_error_traceback,
                last_err.execution_id AS last_error_execution_id
            FROM {source.view_for_tier(source_tier)} {alias}
            LEFT JOIN executions e ON e.{source.fk_column} = {alias}.id {since_join_clause} AND e.kind = {source.kind}
            LEFT JOIN ranked_errors last_err ON last_err.{source.fk_column} = {alias}.id AND last_err.rn = 1
            LEFT JOIN refused ON refused.registration_id = {alias}.id
            WHERE {where_clause}
            GROUP BY {alias}.id
        """
    return query, params


def listener_miss_from_row(row: dict[str, Any]) -> ListenerMiss:
    """Build the wire ``ListenerMiss`` from a ``listener_misses`` row, nesting its last event as ``trigger``."""
    return ListenerMiss(
        hour_ts=row["hour_ts"],
        reason=row["reason"],
        filter=None if row["filter"] == LISTENER_MISS_NO_FILTER else row["filter"],
        count=row["count"],
        first_ts=row["first_ts"],
        last_ts=row["last_ts"],
        trigger=trigger_from_row(row),
    )
