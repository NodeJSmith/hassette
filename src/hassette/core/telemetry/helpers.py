"""Constants and helpers for telemetry storage and queries."""

import asyncio
import contextlib
import sqlite3
from collections.abc import Coroutine, Iterable
from contextlib import AbstractAsyncContextManager
from typing import Any, assert_never

import aiosqlite
from hassette_wire import QueryAuthor, QuerySourceTier

from hassette.schemas.summary_models import AppHealthAggregates, AppHealthSummary
from hassette.types.types import APP_SOURCE_TIER, ERROR_AND_ABOVE_LEVEL_NAMES, is_framework_key

# Storage-layer exceptions translated to TelemetryUnavailableError at the read boundary.
# Named once here so both the execute() chokepoint and the get_all_app_summaries bypass
# (which runs a manual BEGIN DEFERRED transaction) catch the identical set.
STORAGE_ERRORS = (sqlite3.Error, OSError, ValueError, TimeoutError)

DEFAULT_LOG_RECORDS_LIMIT = 100
"""Default row cap for get_log_records."""

DEFAULT_EXECUTION_LOG_LIMIT = 500
"""Default row cap for log records of a single execution (get_log_records_by_execution)."""

# SQL literals for the ``executions`` columns the query mixins filter and label on. Each value
# is pre-quoted (``SQL_KIND_JOB == "'job'"``) so it interpolates straight into f-string SQL.
SQL_STATUS_SUCCESS = "'success'"
SQL_STATUS_ERROR = "'error'"
SQL_STATUS_CANCELLED = "'cancelled'"
SQL_STATUS_TIMED_OUT = "'timed_out'"
SQL_STATUS_SKIPPED = "'skipped'"

SQL_FAILED_STATUSES = f"({SQL_STATUS_ERROR}, {SQL_STATUS_TIMED_OUT})"
"""``IN`` list of ``executions.status`` values counted as failures."""

SQL_KIND_HANDLER = "'handler'"
SQL_KIND_JOB = "'job'"

SQL_SOURCE_TIER_APP = f"'{APP_SOURCE_TIER}'"
SQL_SOURCE_TIER_FRAMEWORK = "'framework'"

SQL_HANDLER_ROW_ID_PREFIX = "'h-'"
"""Synthetic activity-feed ``row_id`` prefix for handler rows with no ``execution_id``."""

SQL_JOB_ROW_ID_PREFIX = "'j-'"
"""Synthetic activity-feed ``row_id`` prefix for job rows with no ``execution_id``."""

SQL_NO_FILTER = "1=1"
"""Always-true ``WHERE`` body used when a query has no optional filter clauses."""

LISTENER_MISS_NO_FILTER = ""
"""The stored ``listener_misses.filter`` of a row whose reason isn't ``filter``. Not NULL, because the upsert's
unique key includes the column and SQLite treats NULLs as distinct there; reads map it back to None."""

SQL_DEFAULT_LOG_VIEW = (
    "(lr.author = 'app' OR lr.level IN (" + ", ".join(f"'{name}'" for name in ERROR_AND_ABOVE_LEVEL_NAMES) + "))"
)
"""``log_records`` filter for the default log view: app lines plus framework lines at ERROR and above.

The levels are inlined as literals, not bound, because SQLite only uses a partial index when the
query's ``WHERE`` provably implies the index's, and a bound parameter never does. The partial index
``idx_lr_default_view`` (migration 016) repeats this predicate, so the two must change together;
``test_default_log_view_uses_partial_index`` fails if they drift.
"""


def row_to_dict(row: aiosqlite.Row) -> dict[str, Any]:
    """Convert an aiosqlite Row to a plain dict."""
    return dict(zip(row.keys(), tuple(row), strict=False))


async def run_read_cleanup(cleanup: Coroutine[Any, Any, Any], deadline: asyncio.Timeout) -> None:
    """Run a read's cleanup statement inside the read's own timeout.

    Once ``deadline`` has expired the worker thread may be stuck on a stalled statement, so the cleanup
    is only queued, not waited for. The worker runs its queue in order and a cancelled waiter doesn't
    dequeue, so anything queued after this call still runs after the cleanup.
    """
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(0 if deadline.expired() else None):
            await cleanup


async def fetch_all_as_dicts(execute_cm: AbstractAsyncContextManager[aiosqlite.Cursor]) -> list[dict[str, Any]]:
    """Run a query's ``execute()`` context manager, fetch every row, and convert to dicts.

    Args:
        execute_cm: A not-yet-entered async context manager yielding a cursor, e.g.
            ``self.execute(query, params)``. Entered and exited once by this helper.
    """
    async with execute_cm as cursor:
        rows = await cursor.fetchall()
    return [row_to_dict(row) for row in rows]


def log_record_filter_clauses(
    *,
    since: float | None,
    app_key: str | None,
    level: str | None,
    execution_id: str | None,
    author: QueryAuthor | None,
    instance_name: str | None,
) -> tuple[list[str], dict[str, Any]]:
    """Return a (clauses, params) tuple for the log_records filter set.

    Used by ``get_log_records`` (the recency-first ``/logs/recent`` fetch) and
    ``get_log_records_by_execution`` to build the ``WHERE`` clause and bind params for the shared
    ``log_records`` filter columns.

    Args:
        since: When provided, adds ``lr.timestamp >= :since``.
        app_key: When provided, adds ``lr.app_key = :app_key``.
        level: When provided, adds ``lr.level = :level``.
        execution_id: When provided, adds ``lr.execution_id = :execution_id``.
        author: The author filter; see ``log_author_clause``. ``None`` is the default view, not "no filter":
            only ``'all'`` returns every line.
        instance_name: When provided, adds ``lr.instance_name = :instance_name``. ``None`` matches
            every instance.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if since is not None:
        clauses.append("lr.timestamp >= :since")
        params["since"] = since
    if app_key is not None:
        clauses.append("lr.app_key = :app_key")
        params["app_key"] = app_key
    if level is not None:
        clauses.append("lr.level = :level")
        params["level"] = level
    if execution_id is not None:
        clauses.append("lr.execution_id = :execution_id")
        params["execution_id"] = execution_id
    author_sql, author_params = log_author_clause(author)
    if author_sql is not None:
        clauses.append(author_sql)
        params.update(author_params)
    if instance_name is not None:
        clauses.append("lr.instance_name = :instance_name")
        params["instance_name"] = instance_name
    return clauses, params


def log_author_clause(author: QueryAuthor | None) -> tuple[str | None, dict[str, Any]]:
    """Return a ``(clause, params)`` tuple filtering ``log_records`` (alias ``lr``) by author.

    Every log query applies this one default, so the web UI, the CLI and the client agree on what a
    log view shows unless the caller opts in to more.

    Args:
        author: ``None`` keeps app-authored lines plus framework lines at ERROR and above (the default
            view). ``'app'`` or ``'framework'`` keeps only that author's lines. ``'all'`` applies no
            filter, and the clause is ``None``.
    """
    match author:
        case None:
            return SQL_DEFAULT_LOG_VIEW, {}
        case "app" | "framework":
            return "lr.author = :author", {"author": author}
        case "all":
            return None, {}
        case _ as unreachable:
            assert_never(unreachable)


def source_tier_clause(source_tier: QuerySourceTier, alias: str) -> tuple[str, dict[str, str]]:
    """Return a (fragment, params) tuple for source_tier filtering.

    When ``source_tier`` is ``'all'``, returns ``("", {})`` (no filter).
    Otherwise returns a parameterised fragment and the value as a bind param.

    Args:
        source_tier: One of ``'app'``, ``'framework'``, or ``'all'``.
        alias: The SQL table alias to qualify the ``source_tier`` column.
    """
    # alias is an internal SQL table alias; no user data flows through this parameter
    match source_tier:
        case "all":
            return ("", {})
        case "app" | "framework":
            return (f"AND {alias}.source_tier = :source_tier", {"source_tier": source_tier})
        case _ as unreachable:
            assert_never(unreachable)


def active_registration_views(source_tier: QuerySourceTier) -> tuple[str, str]:
    """Return the ``(listener_view, job_view)`` pair of ``active_*`` views for a source tier.

    The views, created in ``migrations_sql/``, define which listener and job rows count as live for telemetry
    reads. Query them instead of repeating their filter.
    """
    match source_tier:
        case "app":
            return "active_app_listeners", "active_app_scheduled_jobs"
        case "framework":
            return "active_framework_listeners", "active_framework_scheduled_jobs"
        case "all":
            return "active_listeners", "active_scheduled_jobs"
        case _ as unreachable:
            assert_never(unreachable)


def since_clause(since: float | None, timestamp_col: str) -> tuple[str, dict[str, float]]:
    """Return a (fragment, params) tuple for timestamp lower-bound filtering.

    When ``since`` is not None, returns a parameterised ``AND`` fragment that
    restricts rows to those with ``timestamp_col >= :since``.  When absent,
    returns ``("", {})`` (no filter).

    Args:
        since: Unix epoch float lower bound, or ``None`` for no filter.
        timestamp_col: The SQL column expression to filter on.
    """
    if since is None:
        return ("", {})
    # timestamp_col is an internal SQL column reference; no user data flows here
    return (f"AND {timestamp_col} >= :since", {"since": since})


def instance_clause(instance_name: str | None, column: str) -> tuple[str, dict[str, str]]:
    """Return a (fragment, params) tuple for instance_name filtering.

    When ``instance_name`` is not None, returns a parameterised ``AND`` fragment that
    restricts rows to that instance.  When absent, returns ``("", {})`` (no filter).

    Args:
        instance_name: The instance to filter by, or ``None`` for no filter.
        column: The SQL column expression to filter on.
    """
    if instance_name is None:
        return ("", {})
    # column is an internal SQL column reference; no user data flows here
    return (f"AND {column} = :instance_name", {"instance_name": instance_name})


def ran_duration_sql(alias: str) -> str:
    """Return a SQL expression for a job run's duration that is NULL when the run was skipped.

    A skipped job run did no work, so its duration would drag the average and minimum down. SQL
    aggregates ignore NULLs, so wrapping this in ``AVG``, ``MIN`` or ``MAX`` covers only runs that ran.

    Args:
        alias: The SQL alias of the ``executions`` table.
    """
    # alias is an internal SQL table alias; no user data flows through this parameter
    return f"CASE WHEN {alias}.status != {SQL_STATUS_SKIPPED} THEN {alias}.duration_ms END"


def handler_job_union_arms(
    handler_select: str,
    job_select: str,
    *,
    extra_handler_where: str = "",
    extra_job_where: str = "",
    since: float | None = None,
    source_tier: QuerySourceTier = APP_SOURCE_TIER,
    instance_name: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build handler UNION ALL job SQL fragment with merged params.

    Both arms query the unified ``executions`` table: the handler arm (aliased ``e_h``)
    joins ``listeners`` as ``l``, and the job arm (aliased ``e_j``) joins ``scheduled_jobs``
    as ``sj``. Callers supply the SELECT column list for each arm (``handler_select`` /
    ``job_select``, including the leading ``SELECT`` keyword) and any arm-specific WHERE
    fragments (``extra_handler_where`` / ``extra_job_where``, e.g. an ``app_key`` filter).

    ``since_clause``, ``source_tier_clause`` and ``instance_clause`` are called once per alias
    so each arm's fragment references the correct column, but both arms bind the same parameter
    names (``:since``, ``:source_tier``, ``:instance_name``) - the second call's params dict is a
    duplicate and is intentionally discarded.

    Args:
        handler_select: Full ``SELECT ...`` column list for the handler arm.
        job_select: Full ``SELECT ...`` column list for the job arm.
        extra_handler_where: Additional ``AND ...`` fragment appended to the handler arm's
            WHERE clause (e.g. an ``app_key`` or ``status`` filter). Caller supplies any
            bind params this fragment references.
        extra_job_where: Additional ``AND ...`` fragment appended to the job arm's WHERE
            clause. Caller supplies any bind params this fragment references.
        since: Unix epoch float lower bound for ``execution_start_ts``, or ``None`` to skip
            the ``since_clause`` filter (e.g. when the caller expresses time bounds itself
            via ``extra_handler_where``/``extra_job_where``).
        source_tier: Filter by source tier.
        instance_name: When provided, restricts each arm to that instance only.

    Returns:
        A ``(sql_fragment, params)`` tuple. ``sql_fragment`` is the two-arm ``UNION ALL``
        body (no enclosing ``SELECT ... FROM (`` wrapper); ``params`` merges the
        deduplicated ``since``/``source_tier`` bind values with the ``instance_name`` value
        when applicable.
    """
    tier_handler_clause, tier_params = source_tier_clause(source_tier, "e_h")
    tier_job_clause, _ = source_tier_clause(source_tier, "e_j")
    since_handler_clause, since_params = since_clause(since, "e_h.execution_start_ts")
    since_job_clause, _ = since_clause(since, "e_j.execution_start_ts")
    instance_handler_clause, instance_params = instance_clause(instance_name, "l.instance_name")
    instance_job_clause, _ = instance_clause(instance_name, "sj.instance_name")

    fragment = f"""
        {handler_select}
        FROM executions e_h
        JOIN listeners l ON l.id = e_h.listener_id
        WHERE e_h.kind = {SQL_KIND_HANDLER}
          {extra_handler_where}
          {instance_handler_clause}
          {since_handler_clause}
          {tier_handler_clause}

        UNION ALL

        {job_select}
        FROM executions e_j
        JOIN scheduled_jobs sj ON sj.id = e_j.job_id
        WHERE e_j.kind = {SQL_KIND_JOB}
          {extra_job_where}
          {instance_job_clause}
          {since_job_clause}
          {tier_job_clause}
    """

    params: dict[str, Any] = {**since_params, **tier_params, **instance_params}
    return (fragment, params)


def build_app_summaries(
    *,
    listener_reg_rows: Iterable[aiosqlite.Row],
    listener_act_rows: Iterable[aiosqlite.Row],
    job_reg_rows: Iterable[aiosqlite.Row],
    job_act_rows: Iterable[aiosqlite.Row],
    source_tier: QuerySourceTier,
) -> dict[str, AppHealthSummary]:
    """Aggregate raw query rows from ``get_all_app_summaries`` into per-app summaries.

    ``source_tier`` controls whether framework app keys are filtered from the result.
    """

    def index_by_app_key(rows: Iterable[aiosqlite.Row]) -> dict[str, dict[str, Any]]:
        row_dicts = [row_to_dict(row) for row in rows]
        return {row_dict["app_key"]: row_dict for row_dict in row_dicts}

    listener_reg = index_by_app_key(listener_reg_rows)
    listener_act = index_by_app_key(listener_act_rows)
    job_reg = index_by_app_key(job_reg_rows)
    job_act = index_by_app_key(job_act_rows)

    all_keys = {
        key
        for key in set(listener_reg.keys()) | set(listener_act.keys()) | set(job_reg.keys()) | set(job_act.keys())
        if source_tier in ("framework", "all") or not is_framework_key(key)
    }
    result: dict[str, AppHealthSummary] = {}
    for app_key in all_keys:
        app_listener_reg = listener_reg.get(app_key, {})
        app_listener_act = listener_act.get(app_key, {})
        app_job_reg = job_reg.get(app_key, {})
        app_job_act = job_act.get(app_key, {})
        last_listener_ts = app_listener_act.get("last_listener_activity_ts")
        last_job_ts = app_job_act.get("last_job_activity_ts")
        last_times = [t for t in (last_listener_ts, last_job_ts) if t is not None]
        result[app_key] = AppHealthSummary(
            handler_count=app_listener_reg.get("handler_count", 0),
            job_count=app_job_reg.get("job_count", 0),
            aggregates=AppHealthAggregates(
                total_invocations=app_listener_act.get("total_invocations", 0),
                handler_errors=app_listener_act.get("handler_errors", 0),
                handler_timed_out=app_listener_act.get("handler_timed_out", 0),
                handler_avg_duration_ms=app_listener_act.get("handler_avg_duration_ms"),
                total_executions=app_job_act.get("total_executions", 0),
                job_errors=app_job_act.get("job_errors", 0),
                job_timed_out=app_job_act.get("job_timed_out", 0),
                job_avg_duration_ms=app_job_act.get("job_avg_duration_ms"),
                last_activity_ts=max(last_times) if last_times else None,
            ),
        )
    return result
