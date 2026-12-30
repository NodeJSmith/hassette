"""Telemetry queries over recorded API writes by what they targeted (``api_write_targets``)."""

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from hassette_wire import DeviceCall

from hassette.core.database.telemetry.execution_queries import (
    API_WRITE_COLUMNS,
    EXECUTION_SELECT_COLUMNS,
    api_write_from_row,
    execution_from_row,
)
from hassette.core.database.telemetry.helpers import (
    SQL_HANDLER_REF_COLUMNS,
    SQL_NO_FILTER,
    fetch_all_as_dicts,
    handler_ref,
    since_clause,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    import aiosqlite

_TARGETS_IN = """(target_kind, target_id) IN (
    SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(:targets)
)"""
"""Matches the ``(kind, id)`` pairs bound to ``:targets`` as a JSON array, through the table's primary key."""


def called_targets_query(since_sql: str) -> str:
    """One row per target with a call in range: how many calls, and when the latest was sent."""
    return f"""
        SELECT target_kind, target_id, COUNT(*) AS call_count, MAX(sent_ts) AS last_called_ts
        FROM api_write_targets
        WHERE {SQL_NO_FILTER} {since_sql}
        GROUP BY target_kind, target_id
        ORDER BY last_called_ts DESC, target_id
    """


def target_call_count_query(since_sql: str) -> str:
    """How many calls named any of ``:targets``."""
    # Not COUNT(DISTINCT write_rowid): the unary + makes SQLite group with its sorter, several times faster when
    # many targets match.
    return f"""
        SELECT COUNT(*) FROM (
            SELECT 1 FROM api_write_targets WHERE {_TARGETS_IN} {since_sql} GROUP BY +write_rowid
        )
    """


def target_calls_query(since_sql: str) -> str:
    """The newest ``:limit`` calls that named any of ``:targets``."""
    return f"""
        WITH matched AS (
            SELECT DISTINCT sent_ts, write_rowid
            FROM api_write_targets
            WHERE {_TARGETS_IN} {since_sql}
            ORDER BY sent_ts DESC, write_rowid DESC
            LIMIT :limit
        )
        SELECT {API_WRITE_COLUMNS}
        FROM api_writes
        WHERE id IN (SELECT write_rowid FROM matched)
        ORDER BY sent_ts DESC, id DESC
    """


class CallQueriesMixin:
    """By-target call queries, mixed into TelemetryQueryService."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"

    async def get_called_targets(self, *, since: float | None) -> list[dict[str, Any]]:
        """Return everything a call targeted, most recently called first.

        Args:
            since: Only calls sent at or after this Unix epoch time; ``None`` for all kept history.

        Returns:
            Dicts of ``target_kind``, ``target_id``, ``call_count`` and ``last_called_ts``.
        """
        since_sql, params = since_clause(since, "sent_ts")
        return await fetch_all_as_dicts(self.execute(called_targets_query(since_sql), params))

    async def get_calls_by_target(
        self, targets: Sequence[tuple[str, str]], *, since: float | None, limit: int
    ) -> tuple[list[DeviceCall], int]:
        """Return the newest calls that named any of ``targets``, and how many such calls there are.

        Args:
            targets: ``(kind, id)`` pairs, as ``get_called_targets`` reports them.
            since: Only calls sent at or after this Unix epoch time; ``None`` for all kept history.
            limit: The most calls to return.
        """
        if not targets:
            return [], 0
        since_sql, since_params = since_clause(since, "sent_ts")
        params: dict[str, Any] = {"targets": json.dumps(targets), **since_params}

        async with self.execute(target_call_count_query(since_sql), params) as cursor:
            count_row = await cursor.fetchone()
        total = count_row[0] if count_row is not None else 0

        query = target_calls_query(since_sql)
        rows = await fetch_all_as_dicts(self.execute(query, {**params, "limit": limit}))
        runs = await self.fetch_calling_runs([row["execution_id"] for row in rows if row["execution_id"] is not None])
        return [device_call_from_row(row, runs) for row in rows], total

    async def fetch_calling_runs(self, execution_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Return each run's row with its app, handler or job, keyed by execution id. Unrecorded runs are absent."""
        query = f"""
            SELECT {EXECUTION_SELECT_COLUMNS},
                   COALESCE(l.app_key, sj.app_key) AS app_key,
                   COALESCE(l.instance_name, sj.instance_name) AS instance_name,
                   {SQL_HANDLER_REF_COLUMNS},
                   sj.trigger_type AS job_trigger_type, sj.trigger_label AS job_trigger_label
            FROM executions e
            LEFT JOIN listeners l ON l.id = e.listener_id
            LEFT JOIN scheduled_jobs sj ON sj.id = e.job_id
            WHERE e.execution_id IN (SELECT value FROM json_each(:execution_ids))
        """
        params = {"execution_ids": json.dumps(execution_ids)}
        rows = await fetch_all_as_dicts(self.execute(query, params))
        return {row["execution_id"]: row for row in rows}


def device_call_from_row(row: dict[str, Any], runs: dict[str, dict[str, Any]]) -> DeviceCall:
    """Pair an ``api_writes`` row with its run from ``fetch_calling_runs``.

    A run that called through another app's ``Api`` is left off: the call is stored under that other app, whose
    handler it isn't.
    """
    call = api_write_from_row(row)
    run = runs.get(call.execution_id) if call.execution_id is not None else None
    if run is None or run["app_key"] != call.app_key:
        return DeviceCall(call=call, execution=None, handler=None)
    return DeviceCall(
        call=call,
        execution=execution_from_row(run),
        handler=handler_ref(run),
        trigger_type=run["job_trigger_type"],
        trigger_label=run["job_trigger_label"],
    )
