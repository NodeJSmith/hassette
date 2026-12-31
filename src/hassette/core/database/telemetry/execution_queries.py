"""Execution-level telemetry query methods against the unified executions table."""

import json
from typing import TYPE_CHECKING, Any, NamedTuple

from hassette_wire import (
    ActivityFeedEntry,
    ApiWrite,
    AppRun,
    AppRunResult,
    CausingWrite,
    Execution,
    ExecutionTrigger,
    LastError,
    LastErrorResult,
    QuerySourceTier,
    RefusedCall,
    RefusedCalls,
)

from hassette.core.database.telemetry.helpers import (
    SQL_FAILED_STATUSES,
    SQL_HANDLER_REF_COLUMNS,
    SQL_HANDLER_ROW_ID_PREFIX,
    SQL_JOB_ROW_ID_PREFIX,
    SQL_KIND_HANDLER,
    SQL_KIND_JOB,
    SQL_NO_FILTER,
    SQL_REFUSED_OUTCOMES,
    SQL_REGISTRATION_JOINS,
    SQL_SOURCE_TIER_APP,
    SQL_STATUS_SKIPPED,
    SQL_STATUS_SUCCESS,
    counts_as_run,
    fetch_all_as_dicts,
    handler_job_union_arms,
    handler_ref,
    row_to_dict,
    since_clause,
    source_tier_clause,
)
from hassette.schemas.query_constants import APP_RUN_CALL_LIMIT, DEFAULT_QUERY_LIMIT, DEFAULT_SPARKLINE_BUCKETS
from hassette.types.types import APP_SOURCE_TIER

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    import aiosqlite


# executions column → ExecutionTrigger field: the handler-only columns nested under Execution.trigger.
# The SELECT list below is built from it, so a column added here is always read back.
TRIGGER_COLUMNS: dict[str, str] = {
    "trigger_topic": "topic",
    "trigger_entity_id": "entity_id",
    "trigger_old_value": "old_value",
    "trigger_new_value": "new_value",
    "trigger_context_id": "context_id",
    "trigger_parent_id": "parent_id",
    "trigger_origin": "origin",
}


CAUSED_BY_SUBQUERY = """(
    SELECT json_object(
        'app_key', w.app_key, 'instance_name', w.instance_name, 'execution_id', w.execution_id,
        'kind', w.kind, 'operation', w.operation
    )
    FROM api_writes w
    WHERE w.context_id = {alias}.trigger_context_id
    ORDER BY w.sent_ts
    LIMIT 1
) AS caused_by"""
"""The ``caused_by`` column, formatted with ``alias``: the table alias of rows carrying ``trigger_context_id``.

The write whose context the row's event carries: at most one (the earliest sent), so a repeated context id
never duplicates rows. Uses idx_aw_context. A row with no trigger_context_id reads NULL.
"""

CALL_COUNT_SUBQUERIES = f"""
    (SELECT COUNT(*) FROM api_writes c WHERE c.execution_id = e.execution_id) AS call_count,
    (SELECT COUNT(*) FROM api_writes c
        WHERE c.execution_id = e.execution_id AND c.outcome IN {SQL_REFUSED_OUTCOMES}) AS refused_call_count"""
"""A run's ``call_count`` and ``refused_call_count``, over ``executions e``. Both use idx_aw_execution."""

EXECUTION_SELECT_COLUMNS = (
    "e.kind, e.listener_id, e.job_id, e.execution_start_ts, e.duration_ms, "
    "e.status, e.source_tier, e.error_type, e.error_message, e.error_traceback, "
    "e.execution_id, e.trigger_mode, e.retry_count, e.attempt_number, e.args_json, e.kwargs_json, "
    "e.thread_leaked, "
    + ", ".join(f"e.{column}" for column in TRIGGER_COLUMNS)
    + ", "
    + CAUSED_BY_SUBQUERY.format(alias="e")
    + ", "
    + CALL_COUNT_SUBQUERIES
)

API_WRITE_COLUMNS = (
    "write_id, app_key, instance_name, execution_id, kind, operation, target, data, outcome, "
    "error_code, error_message, context_id, sent_ts, resolved_ts"
)

RUN_REGISTRATION_COLUMNS = f"""
    {EXECUTION_SELECT_COLUMNS},
    COALESCE(l.instance_name, sj.instance_name) AS instance_name,
    {SQL_HANDLER_REF_COLUMNS},
    sj.trigger_type AS job_trigger_type, sj.trigger_label AS job_trigger_label,
    sj.trigger_detail AS job_trigger_detail"""
"""A run with the handler or job registration it came from; select it over ``RUN_REGISTRATION_JOINS``."""

RUN_REGISTRATION_JOINS = """
    LEFT JOIN listeners l ON l.id = e.listener_id
    LEFT JOIN scheduled_jobs sj ON sj.id = e.job_id"""
"""The joins ``RUN_REGISTRATION_COLUMNS`` reads, against ``executions e``."""

_FAILED_EXECUTIONS_FROM = f"""
    FROM executions e INDEXED BY idx_exec_status_time
    {SQL_REGISTRATION_JOINS}
    WHERE e.status IN {SQL_FAILED_STATUSES}
"""
"""Failed runs with their registrations. Left alone, SQLite picks the source-tier index and reads every run in the
window; failures are few, so the status index reads almost nothing."""


_NEWEST_RUN_CANDIDATES = f"""
    SELECT l.app_key, l.instance_name, e.id AS run_id, e.execution_start_ts AS start_ts
    FROM listeners l
    JOIN executions e ON e.id = (
        SELECT x.id FROM executions x
        WHERE x.listener_id = l.id AND x.status != {SQL_STATUS_SKIPPED}
          AND {counts_as_run("x")}
        ORDER BY x.execution_start_ts DESC LIMIT 1
    )
    WHERE l.source_tier = {SQL_SOURCE_TIER_APP}

    UNION ALL

    SELECT sj.app_key, sj.instance_name, e.id, e.execution_start_ts
    FROM scheduled_jobs sj
    JOIN executions e ON e.id = (
        SELECT x.id FROM executions x
        WHERE x.job_id = sj.id AND x.status != {SQL_STATUS_SKIPPED}
        ORDER BY x.execution_start_ts DESC LIMIT 1
    )
    WHERE sj.source_tier = {SQL_SOURCE_TIER_APP}
"""
"""The newest run of each handler and job, removed ones included: one index lookup each."""

_INSTANCE_CALLS_WITH_RUNS = """
    FROM api_writes w
    CROSS JOIN executions x ON x.execution_id = w.execution_id
    LEFT JOIN listeners l ON l.id = x.listener_id
    LEFT JOIN scheduled_jobs sj ON sj.id = x.job_id
    WHERE w.app_key = {instance}.app_key AND w.instance_name = {instance}.instance_name
      AND COALESCE(l.app_key, sj.app_key) = w.app_key
      AND COALESCE(l.instance_name, sj.instance_name) = w.instance_name
"""
"""An instance's calls joined to the runs that made them, formatted with ``instance``: the alias of the row naming it.

CROSS JOIN makes SQLite walk the calls first, so it can stop at the newest. A run calling through the ``Api`` of
another app or instance stores its call under that one, whose run it isn't; the last conditions leave it out."""

_LAST_ACTION_CANDIDATES = f"""
    SELECT caller.app_key, caller.instance_name, e.id AS run_id, e.execution_start_ts AS start_ts
    FROM (
        SELECT i.app_key, i.instance_name, (
            SELECT x.execution_start_ts {_INSTANCE_CALLS_WITH_RUNS.format(instance="i")}
            ORDER BY w.sent_ts DESC LIMIT 1
        ) AS newest_call_run_start_ts
        FROM (
            SELECT app_key, instance_name FROM listeners WHERE source_tier = {SQL_SOURCE_TIER_APP}
            UNION
            SELECT app_key, instance_name FROM scheduled_jobs WHERE source_tier = {SQL_SOURCE_TIER_APP}
        ) i
    ) caller
    JOIN executions e ON e.id = (
        SELECT x.id {_INSTANCE_CALLS_WITH_RUNS.format(instance="caller")}
            AND w.sent_ts >= caller.newest_call_run_start_ts
        ORDER BY x.execution_start_ts DESC LIMIT 1
    )

    UNION ALL

    SELECT COALESCE(l.app_key, sj.app_key), COALESCE(l.instance_name, sj.instance_name), e.id, e.execution_start_ts
    {_FAILED_EXECUTIONS_FROM} AND e.source_tier = {SQL_SOURCE_TIER_APP}
"""
"""Each instance's latest-started run that made a call, and every failed run.

Runs overlap, so the run behind an instance's newest call may not be the one that started last. A run that started later
can only have sent calls after its own start, so checking the calls sent since the first run's start finds it. An
instance with no recorded call has a NULL ``newest_call_run_start_ts``, which matches no call and drops it."""


class RunCalls(NamedTuple):
    """The calls listed for one run, and how many it made in all."""

    listed: list[ApiWrite]
    total: int


class ExecutionQueriesMixin:
    """Execution-table query methods, mixed into TelemetryQueryService."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"

    async def get_executions(
        self,
        *,
        listener_id: int | None = None,
        job_id: int | None = None,
        kind: str | None = None,
        limit: int = DEFAULT_QUERY_LIMIT,
        since: float | None = None,
    ) -> list[Execution]:
        """Return recent execution records from the unified executions table.

        Each supplied filter narrows the query (combined with AND); supplying none returns
        all executions up to ``limit``.

        Args:
            listener_id: When provided, restrict to handler executions for this listener.
            job_id: When provided, restrict to job executions for this job.
            kind: When provided, restrict to ``'handler'`` or ``'job'`` executions.
            limit: Maximum number of records to return.
            since: When provided, restrict to records with ``execution_start_ts >= since``.
        """
        since_sql, since_params = since_clause(since, "e.execution_start_ts")
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": limit, **since_params}

        if listener_id is not None:
            clauses.append("e.listener_id = :listener_id")
            params["listener_id"] = listener_id
        if job_id is not None:
            clauses.append("e.job_id = :job_id")
            params["job_id"] = job_id
        if kind is not None:
            clauses.append("e.kind = :kind")
            params["kind"] = kind

        where = " AND ".join(clauses) if clauses else SQL_NO_FILTER
        query = f"""
            SELECT {EXECUTION_SELECT_COLUMNS}
            FROM executions e
            WHERE {where} {since_sql}
            ORDER BY e.execution_start_ts DESC
            LIMIT :limit
        """
        rows = await fetch_all_as_dicts(self.execute(query, params))
        return [execution_from_row(row) for row in rows]

    async def get_execution_by_id(self, execution_id: str) -> Execution | None:
        """Return a single execution record by its UUID, or None if not found."""
        query = f"""
            SELECT {EXECUTION_SELECT_COLUMNS}
            FROM executions e
            WHERE e.execution_id = :execution_id
            LIMIT 1
        """
        async with self.execute(query, {"execution_id": execution_id}) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return execution_from_row(row_to_dict(row))

    async def get_api_writes_by_execution(self, execution_id: str, *, limit: int) -> tuple[list[ApiWrite], bool]:
        """Return one execution's API writes, oldest first, and whether more than ``limit`` exist."""
        query = f"""
            SELECT {API_WRITE_COLUMNS}
            FROM api_writes
            WHERE execution_id = :execution_id
            ORDER BY sent_ts, id
            LIMIT :limit
        """
        async with self.execute(query, {"execution_id": execution_id, "limit": limit + 1}) as cursor:
            rows = list(await cursor.fetchall())
        writes = [api_write_from_row(row_to_dict(row)) for row in rows[:limit]]
        return writes, len(rows) > limit

    async def get_app_recent_activity(
        self,
        app_key: str,
        instance_name: str | None,
        limit: int,
        since: float | None,
        source_tier: QuerySourceTier,
    ) -> list[ActivityFeedEntry]:
        """Return recent handler invocations and job executions for a single app, merged by time.

        Uses a single query against ``executions`` joined through ``listeners`` /
        ``scheduled_jobs`` to resolve ``app_key``.  The ``since`` parameter bounds the
        scan; UNION ALL merges the two kinds into one sorted result.

        Args:
            app_key: The app to query.
            instance_name: When provided, restrict to that instance only.
            limit: Maximum number of entries to return (1-500).
            since: Unix epoch float lower bound for ``execution_start_ts``, or ``None``.
            source_tier: Filter by source tier.

        Returns:
            List of :class:`ActivityFeedEntry` sorted by ``timestamp`` descending.
        """
        # row_id carries the execution_id UUID, falling back to 'h-'/'j-' + rowid for older rows.
        handler_select = f"""
            SELECT
                COALESCE(e_h.execution_id, {SQL_HANDLER_ROW_ID_PREFIX} || CAST(e_h.rowid AS TEXT)) AS row_id,
                e_h.status,
                e_h.execution_start_ts AS timestamp,
                l.app_key,
                l.id AS handler_id,
                l.handler_method AS handler_name,
                e_h.duration_ms,
                e_h.error_type,
                {SQL_KIND_HANDLER} AS kind
        """
        job_select = f"""
            SELECT
                COALESCE(e_j.execution_id, {SQL_JOB_ROW_ID_PREFIX} || CAST(e_j.rowid AS TEXT)) AS row_id,
                e_j.status,
                e_j.execution_start_ts AS timestamp,
                sj.app_key,
                sj.id AS handler_id,
                sj.handler_method AS handler_name,
                e_j.duration_ms,
                e_j.error_type,
                {SQL_KIND_JOB} AS kind
        """
        union_fragment, union_params = handler_job_union_arms(
            handler_select,
            job_select,
            extra_handler_where="AND l.app_key = :app_key",
            extra_job_where="AND sj.app_key = :app_key",
            since=since,
            source_tier=source_tier,
            instance_name=instance_name,
        )

        query = f"""
            SELECT row_id, status, timestamp, app_key, handler_id, handler_name, duration_ms, error_type, kind
            FROM (
                {union_fragment}
            ) combined
            ORDER BY timestamp DESC
            LIMIT :limit
        """

        params: dict[str, Any] = {
            "app_key": app_key,
            "limit": limit,
            **union_params,
        }

        rows = await fetch_all_as_dicts(self.execute(query, params))

        return [ActivityFeedEntry.model_validate(row) for row in rows]

    async def get_per_app_activity_buckets(
        self,
        since: float,
        now: float,
        num_buckets: int = DEFAULT_SPARKLINE_BUCKETS,
        source_tier: QuerySourceTier = APP_SOURCE_TIER,
    ) -> dict[str, list[tuple[int, int]]]:
        """Return bucketed ok/err counts per app_key for sparkline charts.

        Queries the unified ``executions`` table and joins through
        ``listeners``/``scheduled_jobs`` to resolve ``app_key``.

        Returns:
            Dict mapping app_key to a list of ``(ok, err)`` tuples per bucket.
        """
        if now <= since or num_buckets <= 0:
            return {}

        bucket_width = (now - since) / num_buckets

        handler_select = """
            SELECT l.app_key, e_h.status,
                CAST((e_h.execution_start_ts - :since) / :bucket_width AS INTEGER) AS bucket_idx
        """
        job_select = """
            SELECT sj.app_key, e_j.status,
                CAST((e_j.execution_start_ts - :since) / :bucket_width AS INTEGER) AS bucket_idx
        """
        union_fragment, union_params = handler_job_union_arms(
            handler_select,
            job_select,
            extra_handler_where="AND e_h.execution_start_ts >= :since AND e_h.execution_start_ts < :now",
            extra_job_where="AND e_j.execution_start_ts >= :since AND e_j.execution_start_ts < :now",
            since=None,
            source_tier=source_tier,
        )

        query = f"""
            SELECT app_key, bucket_idx,
                SUM(CASE WHEN status = {SQL_STATUS_SUCCESS} THEN 1 ELSE 0 END) AS ok,
                SUM(CASE WHEN status IN {SQL_FAILED_STATUSES} THEN 1 ELSE 0 END) AS err
            FROM (
                {union_fragment}
            ) combined
            WHERE bucket_idx >= 0 AND bucket_idx < :num_buckets
            GROUP BY app_key, bucket_idx
        """

        params: dict[str, Any] = {
            "since": since,
            "now": now,
            "bucket_width": bucket_width,
            "num_buckets": num_buckets,
            **union_params,
        }

        async with self.execute(query, params) as cursor:
            rows = await cursor.fetchall()

        result: dict[str, list[tuple[int, int]]] = {}
        for row in rows:
            buckets = result.setdefault(row["app_key"], [(0, 0)] * num_buckets)
            buckets[row["bucket_idx"]] = (row["ok"], row["err"])

        return result

    async def get_per_app_last_errors(
        self,
        since: float | None = None,
        source_tier: QuerySourceTier = APP_SOURCE_TIER,
    ) -> dict[str, LastErrorResult]:
        """Return each app's most recent failure, with the handler or job it came from, and its failing instances.

        Returns:
            Dict mapping app_key to ``LastErrorResult``.
            Only apps with at least one failure in the window are included.
        """
        tier_sql, tier_params = source_tier_clause(source_tier, "e")
        since_sql, since_params = since_clause(since, "e.execution_start_ts")
        # One row per instance. MAX() is the only MIN/MAX aggregate, so SQLite reads the other columns from the
        # row holding it: that instance's latest failure. group_by_app orders the instances by latest_ts.
        query = f"""
            SELECT COALESCE(l.app_key, sj.app_key) AS app_key,
                   COALESCE(l.instance_name, sj.instance_name) AS instance_name,
                   MAX(e.execution_start_ts) AS latest_ts,
                   COUNT(*) AS failure_count,
                   e.error_message, e.error_type, {SQL_HANDLER_REF_COLUMNS}
            {_FAILED_EXECUTIONS_FROM} {tier_sql} {since_sql}
            GROUP BY 1, 2
        """
        rows = await fetch_all_as_dicts(self.execute(query, {**tier_params, **since_params}))
        return {app_key: last_error_result_from_rows(app_rows) for app_key, app_rows in group_by_app(rows).items()}

    async def get_per_app_newest_runs(self) -> dict[str, AppRunResult]:
        """Return each app's run that started last, skipped ones aside, then each other instance's.

        Apps with no run on record are absent.
        """
        return await self.fetch_app_runs(_NEWEST_RUN_CANDIDATES)

    async def get_per_app_last_actions(self) -> dict[str, AppRunResult]:
        """Return each app's run that started last among those that made a call or failed, then each other instance's.

        Apps with no such run on record are absent.
        """
        return await self.fetch_app_runs(_LAST_ACTION_CANDIDATES)

    async def get_last_runs(self, app_key: str, *, instance_name: str | None, since: float | None) -> list[AppRun]:
        """Return the newest run of each of an app's handler and job methods on each instance, skipped ones aside."""
        since_sql, since_params = since_clause(since, "x.execution_start_ts")
        instance_sql = "" if instance_name is None else "AND {alias}.instance_name = :instance_name"
        candidates = " UNION ALL ".join(
            f"""
            SELECT {alias}.instance_name, {alias}.handler_method, {kind} AS kind, e.id AS run_id,
                   e.execution_start_ts AS start_ts
            FROM {table} {alias}
            JOIN executions e ON e.id = (
                SELECT x.id FROM executions x
                WHERE x.{column} = {alias}.id AND x.status != {SQL_STATUS_SKIPPED} {condition} {since_sql}
                ORDER BY x.execution_start_ts DESC LIMIT 1
            )
            WHERE {alias}.app_key = :app_key {instance_sql.format(alias=alias)}
            """
            for table, alias, column, kind, condition in (
                ("listeners", "l", "listener_id", SQL_KIND_HANDLER, f"AND {counts_as_run('x')}"),
                ("scheduled_jobs", "sj", "job_id", SQL_KIND_JOB, ""),
            )
        )
        # MAX() is the only aggregate, so SQLite reads run_id from the row holding it.
        query = f"""
            WITH picked AS (
                SELECT run_id, MAX(start_ts) FROM ({candidates}) GROUP BY instance_name, handler_method, kind
            )
            SELECT {RUN_REGISTRATION_COLUMNS}
            FROM picked p
            JOIN executions e ON e.id = p.run_id
            {RUN_REGISTRATION_JOINS}
            ORDER BY e.execution_start_ts DESC, e.id DESC
        """
        params = {"app_key": app_key, **since_params}
        if instance_name is not None:
            params["instance_name"] = instance_name
        rows = await fetch_all_as_dicts(self.execute(query, params))
        calls = await self.fetch_run_calls([row["execution_id"] for row in rows if row["execution_id"] is not None])
        return [app_run_from_row(row, calls) for row in rows]

    async def fetch_app_runs(self, candidates: str) -> dict[str, AppRunResult]:
        """Load the latest-started candidate run of each app's instances, with the calls it made.

        Args:
            candidates: A SELECT of ``app_key``, ``instance_name``, ``run_id`` (an ``executions`` row id) and
                ``start_ts``.
        """
        # MAX() is the only aggregate, so SQLite reads run_id from the row holding it.
        query = f"""
            WITH picked AS (
                SELECT app_key, run_id, MAX(start_ts) AS latest_ts FROM ({candidates}) GROUP BY app_key, instance_name
            )
            SELECT {RUN_REGISTRATION_COLUMNS}, p.app_key, p.latest_ts
            FROM picked p
            JOIN executions e ON e.id = p.run_id
            {RUN_REGISTRATION_JOINS}
        """
        rows = await fetch_all_as_dicts(self.execute(query))
        calls = await self.fetch_run_calls([row["execution_id"] for row in rows if row["execution_id"] is not None])
        results: dict[str, AppRunResult] = {}
        for app_key, app_rows in group_by_app(rows).items():
            latest, *others = [app_run_from_row(row, calls) for row in app_rows]
            results[app_key] = AppRunResult(run=latest, other_instances=others)
        return results

    async def fetch_run_calls(self, execution_ids: list[str]) -> dict[str, RunCalls]:
        """Return up to ``APP_RUN_CALL_LIMIT`` of each run's calls, oldest first, and how many it made in all.

        A run over the limit keeps its refused calls ahead of its other ones, so what went wrong stays listed.

        Runs with no recorded call are absent.
        """
        query = f"""
            SELECT * FROM (
                SELECT {API_WRITE_COLUMNS},
                       id AS row_id,
                       ROW_NUMBER() OVER (
                           PARTITION BY execution_id ORDER BY outcome IN {SQL_REFUSED_OUTCOMES} DESC, sent_ts, id
                       ) AS position,
                       COUNT(*) OVER (PARTITION BY execution_id) AS call_count
                FROM api_writes
                WHERE execution_id IN (SELECT value FROM json_each(:execution_ids))
            )
            WHERE position <= :limit
            ORDER BY execution_id, sent_ts, row_id
        """
        params = {"execution_ids": json.dumps(execution_ids), "limit": APP_RUN_CALL_LIMIT}
        rows = await fetch_all_as_dicts(self.execute(query, params))
        calls: dict[str, RunCalls] = {}
        for row in rows:
            run_calls = calls.setdefault(row["execution_id"], RunCalls(listed=[], total=row["call_count"]))
            run_calls.listed.append(api_write_from_row(row))
        return calls

    async def get_per_app_refused_calls(self, *, since: float | None) -> dict[str, RefusedCalls]:
        """Return each app's refused calls: how many, the latest one, and the instances that made them.

        Apps with no refused call in the window are absent.

        Args:
            since: Only calls sent at or after this Unix epoch time; ``None`` for all kept history.
        """
        since_sql, since_params = since_clause(since, "sent_ts")
        # One row per instance. MAX() is the only MIN/MAX aggregate, so SQLite reads the other columns from the
        # row holding it: that instance's latest refused call. group_by_app orders the instances by latest_ts.
        # A call counts for the app whose Api sent it. When another app's run made it, the app_key conditions keep
        # that run's handler from being reported as this app's.
        query = f"""
            WITH refused AS (
                SELECT {API_WRITE_COLUMNS}, COUNT(*) AS refused_count, MAX(sent_ts) AS latest_ts
                FROM api_writes
                WHERE outcome IN {SQL_REFUSED_OUTCOMES} {since_sql}
                GROUP BY app_key, instance_name
            )
            SELECT refused.*, {SQL_HANDLER_REF_COLUMNS},
                   COALESCE(l.instance_name, sj.instance_name) AS handler_instance_name
            FROM refused
            LEFT JOIN executions e ON e.execution_id = refused.execution_id
            LEFT JOIN listeners l ON l.id = e.listener_id AND l.app_key = refused.app_key
            LEFT JOIN scheduled_jobs sj ON sj.id = e.job_id AND sj.app_key = refused.app_key
        """
        rows = await fetch_all_as_dicts(self.execute(query, since_params))
        return {app_key: refused_calls_from_rows(app_rows) for app_key, app_rows in group_by_app(rows).items()}

    async def check_execution_predates_retention_cutoff(self, execution_id: str, cutoff: float) -> bool:
        """Check if an execution predates the retention cutoff.

        A single lookup against the unified ``executions`` table by ``execution_id``.
        """
        async with self.execute(
            "SELECT execution_start_ts FROM executions WHERE execution_id = :execution_id LIMIT 1",
            {"execution_id": execution_id},
        ) as cursor:
            row = await cursor.fetchone()
        if row is not None:
            return float(row[0]) < cutoff
        return False


def execution_from_row(row: dict[str, Any]) -> Execution:
    """Build the wire ``Execution`` from an executions row, nesting the ``trigger_*`` columns.

    ``trigger`` is None for job rows; every handler row gets an object, with any column the row has
    no value for left None, and ``caused_by`` from the row's ``caused_by`` JSON object.
    """
    base = {key: value for key, value in row.items() if key not in TRIGGER_COLUMNS and key != "caused_by"}
    trigger = trigger_from_row(row) if row["kind"] == "handler" else None
    return Execution.model_validate({**base, "trigger": trigger})


def trigger_from_row(row: dict[str, Any]) -> ExecutionTrigger:
    """Build the wire ``ExecutionTrigger`` from a row's ``trigger_*`` columns and its ``caused_by`` JSON object."""
    caused_by = row.get("caused_by")
    return ExecutionTrigger(
        **{field: row[column] for column, field in TRIGGER_COLUMNS.items()},
        caused_by=CausingWrite.model_validate_json(caused_by) if caused_by is not None else None,
    )


def api_write_from_row(row: dict[str, Any]) -> ApiWrite:
    """Build the wire ``ApiWrite`` from an ``api_writes`` row, decoding the JSON ``target``."""
    target = row["target"]
    return ApiWrite.model_validate({**row, "target": json.loads(target) if target is not None else None})


def group_by_app(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group per-instance rows by ``app_key``, each app's rows latest first (by ``latest_ts``)."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda row: row["latest_ts"], reverse=True):
        grouped.setdefault(row["app_key"], []).append(row)
    return grouped


def last_error_result_from_rows(rows: list[dict[str, Any]]) -> LastErrorResult:
    """Build one app's last-error result from its failing instances' rows, latest first."""
    latest, *others = [
        LastError(
            error_message=row["error_message"] or "",
            error_type=row["error_type"],
            ts=row["latest_ts"],
            handler=handler_ref(row),
            failure_count=row["failure_count"],
        )
        for row in rows
    ]
    return LastErrorResult(
        error=latest, failed_instances=sorted(row["instance_name"] for row in rows), other_instances=others
    )


def refused_calls_from_rows(rows: list[dict[str, Any]]) -> RefusedCalls:
    """Build one app's refused calls from the rows of the instances that made them, latest first."""
    latest, *others = [
        RefusedCall(
            call=api_write_from_row(row),
            handler=handler_ref({**row, "instance_name": row["handler_instance_name"]}),
            count=row["refused_count"],
        )
        for row in rows
    ]
    return RefusedCalls(
        count=sum(row["refused_count"] for row in rows),
        latest=latest,
        instances=sorted(row["instance_name"] for row in rows),
        other_instances=others,
    )


def app_run_from_row(row: dict[str, Any], calls: dict[str, RunCalls]) -> AppRun:
    """Build the wire ``AppRun`` from a run's row and the calls ``fetch_run_calls`` found, keyed by execution id."""
    handler = handler_ref(row)
    if handler is None:
        # Unreachable while the executions table requires every run to have a listener or a job.
        raise RuntimeError(f"Run {row['execution_id']} has no listener or job")
    run_calls = calls.get(row["execution_id"], RunCalls(listed=[], total=0))
    return AppRun(
        execution=execution_from_row(row),
        handler=handler,
        trigger_type=row["job_trigger_type"],
        trigger_label=row["job_trigger_label"],
        trigger_detail=row["job_trigger_detail"],
        calls=run_calls.listed,
        call_count=run_calls.total,
    )
