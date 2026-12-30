"""Reads of the saved pipeline counter slices, mixed into ``TelemetryQueryService``."""

from typing import TYPE_CHECKING

from hassette_wire import CounterSlice

from hassette.core.database.telemetry.helpers import fetch_all_as_dicts, since_clause

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    import aiosqlite


class CounterQueriesMixin:
    """Counter slice query methods."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"

    async def get_counter_slices(
        self, *, since: float | None = None, until: float | None = None, session_id: int | None = None
    ) -> list[CounterSlice]:
        """Return the saved counter slices that overlap a time range, most recently counted first.

        Args:
            since: Keep slices last counted at or after this time (Unix epoch float).
            until: Keep slices first counted at or before this time.
            session_id: Keep only this session's slices.
        """
        since_sql, params = since_clause(since, "last_ts")
        clauses = [since_sql]
        if until is not None:
            clauses.append("AND first_ts <= :until")
            params["until"] = until
        if session_id is not None:
            clauses.append("AND session_id = :session_id")
            params["session_id"] = session_id
        sql = f"""
            SELECT counter, session_id, slice_start, count, first_ts, last_ts
            FROM counter_slices
            WHERE 1 = 1 {" ".join(clauses)}
            ORDER BY last_ts DESC, id DESC
        """
        async with self.execute(sql, params) as cursor:
            rows = await fetch_all_as_dicts(cursor)
        return [CounterSlice.model_validate(row) for row in rows]
