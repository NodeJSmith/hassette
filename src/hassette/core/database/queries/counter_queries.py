"""Reads of the history Hassette lost or removed, mixed into ``DatabaseQueryService``.

What was lost is in the pipeline counter slices, saved or not. The app runs and calls the size limit removed are in the
cleanup rows; it keeps no record of the other rows it removes.
"""

from collections import Counter
from typing import TYPE_CHECKING

from hassette_wire import CounterSlice, TimelineLoss

from hassette.core.database.queries.helpers import fetch_all_as_dicts, since_clause
from hassette.pipeline_counters import TIMELINE_SUBJECTS, CounterSubject, PipelineCounter
from hassette.schemas.timeline_filters import TimelineFilters

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    import aiosqlite

    from hassette import Hassette


class CounterQueriesMixin:
    """Queries for what was lost (counter slices) and what the size limit removed (cleanup rows)."""

    if TYPE_CHECKING:
        # Provided by DatabaseQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"
        hassette: "Hassette"

    async def get_counter_slices(
        self, *, since: float | None = None, until: float | None = None, session_id: int | None = None
    ) -> list[CounterSlice]:
        """Return the counter slices that overlap a time range, most recently counted first.

        Includes what this process has counted and not saved yet, which is all there is while saving fails. Before it
        has a session, those counts have none to belong to and are left out.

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
            saved = [CounterSlice.model_validate(row) for row in await fetch_all_as_dicts(cursor)]
        # A save landing between the two reads can count a slice twice (saved, not yet marked so) or miss it. The next
        # read is right again.
        unsaved = [
            item
            for item in self.unsaved_counter_slices()
            if (since is None or item.last_ts >= since)
            and (until is None or item.first_ts <= until)
            and (session_id is None or item.session_id == session_id)
        ]
        return merge_slices(saved, unsaved) if unsaved else saved

    def unsaved_counter_slices(self) -> list[CounterSlice]:
        """What this process has counted and not saved yet."""
        session_id = self.hassette.try_session_id()
        if session_id is None:
            return []
        return [
            CounterSlice(
                counter=item.counter.id,
                session_id=session_id,
                slice_start=item.slice_start,
                count=item.count,
                first_ts=item.first_ts,
                last_ts=item.last_ts,
            )
            for item in self.hassette.pipeline_counters.unsaved()
        ]

    async def get_timeline_losses(self, filters: TimelineFilters) -> list[TimelineLoss]:
        """What was lost in the time range among the entry types ``filters`` lists, for all apps together."""
        listed = set(filters.sources())
        subjects = {counter.id: counter.description.subject for counter in PipelineCounter if counter.description}
        totals: Counter[CounterSubject] = Counter()
        for item in await self.get_counter_slices(since=filters.since, until=filters.until):
            subject = subjects.get(item.counter)
            if subject is not None and listed & TIMELINE_SUBJECTS.get(subject, frozenset()):
                totals[subject] += item.count
        return [TimelineLoss(name=subject.name, count=count) for subject, count in totals.items()]

    async def get_removed_before(self, *, since: float | None = None) -> float | None:
        """The time up to which the size limit removed app runs and calls, or ``None`` if it didn't reach ``since``."""
        # Literals, so SQLite can use idx_le_cleanup: CLEANUP_KIND, and CleanupDetails.runs_before.
        sql = (
            "SELECT MAX(json_extract(details, '$.runs_before')) AS removed_before"
            " FROM lifecycle_events WHERE kind = 'cleanup'"
        )
        [row] = await fetch_all_as_dicts(self.execute(sql, {}))
        removed_before = row["removed_before"]
        return None if removed_before is None or (since is not None and removed_before < since) else removed_before


def merge_slices(saved: list[CounterSlice], unsaved: list[CounterSlice]) -> list[CounterSlice]:
    """Add each unsaved slice to the saved one it continues, if any, most recently counted first.

    Combines them as saving does (``_COUNTER_SLICE_UPSERT_SQL`` in ``repository.py``).
    """
    merged = {(item.counter, item.session_id, item.slice_start): item for item in saved}
    for item in unsaved:
        key = (item.counter, item.session_id, item.slice_start)
        if (known := merged.get(key)) is not None:
            item = known.model_copy(update={"count": known.count + item.count, "last_ts": item.last_ts})
        merged[key] = item
    return sorted(merged.values(), key=lambda item: item.last_ts, reverse=True)
