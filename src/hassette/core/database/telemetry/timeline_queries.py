"""The framework timeline: lifecycle rows, sessions, runs, near misses and API writes merged newest first.

Each source is one query, ordered and limited on its own, and the pages are merged here. Every row has the sort
key ``(ts, rank, row id)``, where ``rank`` is its source's place in ``SOURCE_RANKS``, so a cursor holding the last
listed row's key selects exactly the older rows of every source. Most rows written after a page was read are newer than
it, so they don't shift later pages. A run is stored when it ends but placed where it started, and a near-miss rollup
moves up when its hour gets another drop, so either can be missed until the first page is read again.
"""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hassette_wire import (
    FailureRepeatResponse,
    HandlerRef,
    RepeatedFailure,
    TimelineAppStatus,
    TimelineBlock,
    TimelineConnection,
    TimelineEntry,
    TimelineHandlerCounts,
    TimelineNearMiss,
    TimelineRun,
    TimelineService,
    TimelineSessionEnd,
    TimelineSessionStart,
    TimelineShow,
    TimelineWrite,
)

from hassette.bus.bus import WAIT_FOR_HANDLER_METHOD
from hassette.core.database.session_manager import (
    SESSION_STATUS_FAILURE,
    SESSION_STATUS_SUCCESS,
    SESSION_STATUS_UNKNOWN,
)
from hassette.core.database.telemetry.execution_queries import (
    API_WRITE_COLUMNS,
    RUN_REGISTRATION_COLUMNS,
    RUN_REGISTRATION_JOINS,
    RunCalls,
    api_write_from_row,
    app_run_from_row,
)
from hassette.core.database.telemetry.helpers import (
    SQL_FAILED_STATUSES,
    SQL_KIND_HANDLER,
    SQL_KIND_JOB,
    SQL_NO_FILTER,
    SQL_REFUSED_OUTCOMES,
    SQL_SOURCE_TIER_APP,
    SQL_STATUS_CANCELLED,
    SQL_STATUS_ERROR,
    SQL_STATUS_SKIPPED,
    SQL_STATUS_SUCCESS,
    SQL_STATUS_TIMED_OUT,
    counts_as_run,
    fetch_all_as_dicts,
)
from hassette.core.database.telemetry.registration_queries import LISTENER_MISS_SELECT_COLUMNS, listener_miss_from_row
from hassette.exceptions import InvalidTimelineCursorError
from hassette.pipeline_counters import CounterKind
from hassette.schemas.timeline_filters import SOURCE_RANKS, TimelineFilters

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    import aiosqlite

    from hassette import Hassette

_HAS_REFUSED_CALL = f"""EXISTS (
    SELECT 1 FROM api_writes r WHERE r.execution_id = e.execution_id AND r.outcome IN {SQL_REFUSED_OUTCOMES}
)"""
_HAS_CALL = "EXISTS (SELECT 1 FROM api_writes r WHERE r.execution_id = e.execution_id)"

_RUN_SHOW_SQL: dict[TimelineShow, str] = {
    "failed": f"e.status = {SQL_STATUS_ERROR}",
    "timed_out": f"e.status = {SQL_STATUS_TIMED_OUT}",
    "refused": _HAS_REFUSED_CALL,
    "called": _HAS_CALL,
    "no_calls": f"(e.status = {SQL_STATUS_SUCCESS} AND NOT {_HAS_CALL})",
    "cancelled": f"e.status IN ({SQL_STATUS_CANCELLED}, {SQL_STATUS_SKIPPED})",
}
"""The ``show`` values a run can match, each as a condition on ``executions e``. The names double as the counts
query's column names, so they match ``TimelineHandlerCounts``' fields."""

_ROUTINE_RUN = f"""(
    COALESCE(sj.trigger_type, '') = 'interval' AND e.status = {SQL_STATUS_SUCCESS}
    AND COALESCE(e.trigger_mode, '') != 'manual' AND NOT {_HAS_REFUSED_CALL}
)"""
"""An interval job's successful run with no refused call: what ``routine=False`` leaves out, since there are too
many to be worth reading. A run started by hand is never routine, since someone is looking for it."""

_RUNS_FROM = f"FROM executions e {RUN_REGISTRATION_JOINS}"
_RUN_APP_KEY = "COALESCE(l.app_key, sj.app_key)"
_RUN_INSTANCE = "COALESCE(l.instance_name, sj.instance_name)"
_RUN_METHOD = "COALESCE(l.handler_method, sj.handler_method)"

_FAILURE_GROUP = (_RUN_APP_KEY, _RUN_INSTANCE, _RUN_METHOD, "e.kind", "e.status", "e.error_type", "e.error_message")
"""What identical failures share."""

_FAILURES_FROM = f"FROM executions e INDEXED BY idx_exec_status_time {RUN_REGISTRATION_JOINS}"
"""``_RUNS_FROM`` for a query that reads only failed runs: they're few, and SQLite's own pick reads every run."""

_REFUSED_RUNS_FROM = f"""FROM (
    SELECT DISTINCT execution_id FROM api_writes INDEXED BY idx_aw_refused WHERE outcome IN {SQL_REFUSED_OUTCOMES}
) refused
CROSS JOIN executions e ON e.execution_id = refused.execution_id {RUN_REGISTRATION_JOINS}"""
"""``_RUNS_FROM`` for a query that reads only runs with a refused call: such calls are few, and the ``CROSS JOIN`` makes
SQLite start from them instead of looking for one in every run."""

_NOT_WAIT_FOR = counts_as_run("e")
_NOT_WAIT_FOR_MISS = f"l.handler_method IS NOT '{WAIT_FOR_HANDLER_METHOD}'"


def timeline_run_from_row(
    row: dict[str, Any], calls: dict[str, RunCalls], repeats: RepeatedFailure | None = None
) -> TimelineRun:
    """Build a run's entry from its ``RUN_REGISTRATION_COLUMNS`` and ``app_key``."""
    return TimelineRun(
        ts=row["execution_start_ts"],
        app_key=row["app_key"],
        instance_name=row["instance_name"],
        run=app_run_from_row(row, calls),
        repeats=repeats,
    )


class Where:
    """A source query's conditions and bind parameters."""

    def __init__(self) -> None:
        self.clauses: list[str] = []
        self.params: dict[str, Any] = {}

    def add(self, clause: str, **params: Any) -> None:
        """Require ``clause``, which reads ``params``."""
        self.clauses.append(clause)
        self.params.update(params)

    def add_in(self, column: str, name: str, values: Sequence[str]) -> None:
        """Require ``column`` to be one of ``values``; adds nothing for an empty list."""
        if values:
            self.add(f"{column} IN (SELECT value FROM json_each(:{name}))", **{name: json.dumps(list(values))})

    def add_equal(self, column: str, name: str, value: str | None) -> None:
        """Require ``column`` to equal ``value``; adds nothing for ``None``."""
        if value is not None:
            self.add(f"{column} = :{name}", **{name: value})

    def add_search(self, needle: str | None, columns: Sequence[str], *extra: str, **params: Any) -> None:
        """Require one of ``columns`` to contain ``needle``, or one of the ``extra`` conditions to hold."""
        if needle is None:
            return
        matches = [f"instr(lower(COALESCE({column}, '')), :needle) > 0" for column in columns]
        self.add(f"({' OR '.join([*matches, *extra])})", needle=needle, **params)

    def sql(self) -> str:
        """The conditions as one ``WHERE`` body."""
        return " AND ".join(self.clauses) or SQL_NO_FILTER


def bounded(filters: TimelineFilters, after: tuple[float, int, int] | None, rank: int, ts: str, row_id: str) -> Where:
    """Start a source's conditions with its time range and, after a cursor, the rows older than the cursor's."""
    where = Where()
    if filters.since is not None:
        where.add(f"{ts} >= :since", since=filters.since)
    if filters.until is not None:
        where.add(f"{ts} <= :until", until=filters.until)
    if after is None:
        return where
    cursor_ts, cursor_rank, cursor_id = after
    if rank < cursor_rank:
        where.add(f"{ts} <= :cursor_ts", cursor_ts=cursor_ts)
    elif rank > cursor_rank:
        where.add(f"{ts} < :cursor_ts", cursor_ts=cursor_ts)
    else:
        where.add(
            f"{ts} <= :cursor_ts AND ({ts} < :cursor_ts OR {row_id} < :cursor_id)",
            cursor_ts=cursor_ts,
            cursor_id=cursor_id,
        )
    return where


def run_scope(filters: TimelineFilters, after: tuple[float, int, int] | None) -> Where:
    """The runs in the range, app, instance and handlers asked for, whatever their result."""
    where = bounded(filters, after, SOURCE_RANKS["run"], "e.execution_start_ts", "e.id")
    where.add(_NOT_WAIT_FOR)
    if filters.app_key is None:
        where.add(f"e.source_tier = {SQL_SOURCE_TIER_APP}")
    where.add_equal(_RUN_APP_KEY, "app_key", filters.app_key)
    where.add_equal(_RUN_INSTANCE, "instance_name", filters.instance_name)
    where.add_in(_RUN_METHOD, "handlers", filters.handlers)
    return where


def folded_statuses(filters: TimelineFilters) -> list[str]:
    """The run statuses to fold, as SQL literals. With ``show``, only the ones it picks.

    When ``show`` also picks refused calls, a failed run that had one isn't folded: the calls show only in its own row.
    """
    if not filters.fold_failures or filters.needle is not None:
        return []
    statuses: dict[TimelineShow, str] = {"failed": SQL_STATUS_ERROR, "timed_out": SQL_STATUS_TIMED_OUT}
    return [sql for show, sql in statuses.items() if not filters.show or show in filters.show]


def encode_timeline_cursor(key: tuple[float, int, int]) -> str:
    """Encode the sort key of a page's last row."""
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode()


def decode_timeline_cursor(cursor: str) -> tuple[float, int, int]:
    """Return the ``(ts, rank, row id)`` a cursor holds.

    Raises:
        InvalidTimelineCursorError: The string isn't a cursor.
    """
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise InvalidTimelineCursorError("cursor is not one this server issued") from exc
    match payload:
        # Numbers past SQLite's 64 bits would fail at the query rather than here.
        case [int() | float() as ts, int(rank), int(row_id)] if abs(ts) < 2**63 and abs(row_id) < 2**63:
            return float(ts), rank, row_id
        case _:
            raise InvalidTimelineCursorError("cursor is not one this server issued")


def session_end_kind(status: str | None) -> str | None:
    """How a session with this ``sessions.status`` ended, or ``None`` for one that hasn't."""
    # "stopped" and "crashed" are allowed by the schema and written by no current code.
    return {
        SESSION_STATUS_SUCCESS: "clean",
        "stopped": "clean",
        SESSION_STATUS_FAILURE: "fatal",
        SESSION_STATUS_UNKNOWN: "unclean",
        "crashed": "unclean",
    }.get(status or "")


class TimelineQueriesMixin:
    """Framework timeline queries, mixed into TelemetryQueryService."""

    if TYPE_CHECKING:
        # Provided by TelemetryQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"
        fetch_run_calls: "Callable[..., Any]"
        hassette: "Hassette"

    def live_losses(self) -> dict[str, int]:
        """Records this process dropped, by ``stage.reason``, nonzero counters only."""
        return {
            f"{counter.stage}.{counter.reason}": count
            for counter, count in self.hassette.pipeline_counters.snapshot().items()
            if count and counter.kind == CounterKind.LOSS
        }

    async def get_timeline(
        self, filters: TimelineFilters, *, limit: int, cursor: str | None = None
    ) -> tuple[list[TimelineEntry], str | None]:
        """Return the newest ``limit`` matching rows, newest first, and the cursor for the next older page.

        Args:
            filters: What to select.
            limit: The most entries to return; at least 1.
            cursor: A previous page's cursor; send the same filters with it.

        Raises:
            InvalidTimelineCursorError: ``cursor`` isn't one this method issued.
        """
        after = None if cursor is None else decode_timeline_cursor(cursor)
        fetchers = {
            "run": self.timeline_runs,
            "near_miss": self.timeline_near_misses,
            "write": self.timeline_writes,
            "app": self.timeline_app_rows,
            "connection": self.timeline_connection_rows,
            "block": self.timeline_block_rows,
            "service": self.timeline_service_rows,
            "session_start": self.timeline_session_starts,
            "session_end": self.timeline_session_ends,
        }
        keyed: list[tuple[tuple[float, int, int], TimelineEntry]] = []
        for kind in filters.sources():
            rank = SOURCE_RANKS[kind]
            # One row over the limit tells whether an older page exists.
            for row_id, entry in await fetchers[kind](filters, after, limit + 1):
                keyed.append(((entry.ts, rank, row_id), entry))
        keyed.sort(key=lambda item: item[0], reverse=True)
        page = keyed[:limit]
        next_cursor = encode_timeline_cursor(page[-1][0]) if len(keyed) > limit else None
        return [entry for _, entry in page], next_cursor

    async def timeline_rows(self, select: str, where: Where, ts: str, row_id: str, limit: int) -> list[dict[str, Any]]:
        """Run a source query: the newest ``limit`` rows meeting ``where``."""
        query = f"{select} WHERE {where.sql()} ORDER BY {ts} DESC, {row_id} DESC LIMIT :limit"
        return await fetch_all_as_dicts(self.execute(query, {**where.params, "limit": limit}))

    async def timeline_runs(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineRun]]:
        """The newest matching runs, each with its row id."""
        where = run_scope(filters, after)
        # Picked by the FROM (_REFUSED_RUNS_FROM), so it adds no condition here.
        only_refused = set(filters.show) == {"refused"}
        if filters.show and not only_refused:
            picked = [sql for show, sql in _RUN_SHOW_SQL.items() if show in filters.show]
            where.add(f"({' OR '.join(picked)})")
        elif not filters.show and not filters.routine and filters.needle is None:
            where.add(f"NOT {_ROUTINE_RUN}")
        where.add_search(
            filters.needle,
            (
                "l.name",
                "sj.job_name",
                _RUN_METHOD,
                "e.error_type",
                "e.error_message",
                "e.trigger_topic",
                "e.trigger_entity_id",
                "e.trigger_old_value",
                "e.trigger_new_value",
            ),
            "e.trigger_entity_id IN (SELECT value FROM json_each(:named))",
            """EXISTS (
                SELECT 1 FROM api_writes w
                WHERE w.execution_id = e.execution_id AND (
                    instr(lower(COALESCE(w.operation, '')), :needle) > 0
                    OR instr(lower(COALESCE(w.target, '')), :needle) > 0
                    OR instr(lower(COALESCE(w.error_message, '')), :needle) > 0
                    OR EXISTS (SELECT 1 FROM json_each(:named) n WHERE instr(w.target, '"' || n.value || '"') > 0)
                )
            )""",
            """EXISTS (
                SELECT 1 FROM log_records g
                WHERE g.execution_id = e.execution_id AND (
                    instr(lower(g.message), :needle) > 0
                    OR instr(lower(COALESCE(g.stack, '')), :needle) > 0
                )
            )""",
            named=json.dumps(list(filters.named_entities)),
        )
        select = f"""
            SELECT {RUN_REGISTRATION_COLUMNS}, {_RUN_APP_KEY} AS app_key, e.id AS entry_id
            {_REFUSED_RUNS_FROM if only_refused else _RUNS_FROM}
        """
        newest: dict[int, RepeatedFailure] = {}
        folded = folded_statuses(filters)
        if folded:
            newest = await self.newest_failures(filters, folded)
            unfolded = [f"e.status NOT IN ({', '.join(folded)})", "e.id IN (SELECT value FROM json_each(:newest))"]
            if "refused" in filters.show:
                # Its calls are listed only through its own row, so it can't be left to the newest one's.
                unfolded.append(_HAS_REFUSED_CALL)
            where.add(f"({' OR '.join(unfolded)})", newest=json.dumps(list(newest)))
        rows = await self.timeline_rows(select, where, "e.execution_start_ts", "e.id", limit)
        calls: dict[str, RunCalls] = await self.fetch_run_calls(
            [row["execution_id"] for row in rows if row["execution_id"] is not None]
        )
        entries: list[tuple[int, TimelineRun]] = []
        for row in rows:
            repeats = newest.get(row["entry_id"])
            if repeats is not None and repeats.count == 1:
                repeats = None
            entries.append((row["entry_id"], timeline_run_from_row(row, calls, repeats)))
        return entries

    async def newest_failures(self, filters: TimelineFilters, statuses: Sequence[str]) -> dict[int, RepeatedFailure]:
        """The newest of each group of identical failures, by row id, with how many there were.

        Counted over the whole range, so a row's count is the same on whichever page it lands. It's a query of its
        own because SQLite doesn't always index a CTE: joined to the listing, every run could scan every failure.
        """
        where = run_scope(filters, None)
        where.add(f"e.status IN ({', '.join(statuses)})")
        group = f"PARTITION BY {', '.join(_FAILURE_GROUP)}"
        query = f"""
            WITH failures AS (
                SELECT e.id,
                       ROW_NUMBER() OVER ({group} ORDER BY e.execution_start_ts DESC, e.id DESC) AS from_newest,
                       COUNT(*) OVER ({group}) AS count,
                       MIN(e.execution_start_ts) OVER ({group}) AS first_ts
                {_FAILURES_FROM}
                WHERE {where.sql()}
            )
            SELECT id, count, first_ts FROM failures WHERE from_newest = 1
        """
        rows = await fetch_all_as_dicts(self.execute(query, where.params))
        return {row["id"]: RepeatedFailure(count=row["count"], first_ts=row["first_ts"]) for row in rows}

    async def get_failure_repeat(
        self, execution_id: str, *, nth: int | None, since: float | None
    ) -> FailureRepeatResponse | None:
        """Return one of the failures identical to ``execution_id``'s, as ``fold_failures`` groups them.

        Args:
            execution_id: Any one of them.
            nth: Which one, counted from the oldest as 1; past the end or ``None`` for the newest.
            since: Count only the ones that started at or after this Unix epoch time.

        Returns:
            ``None`` when the run isn't on record, didn't fail, or started before ``since`` with none after it.
        """
        scope = bounded(TimelineFilters(since=since), None, SOURCE_RANKS["run"], "e.execution_start_ts", "e.id")
        scope.add(f"e.status IN {SQL_FAILED_STATUSES}")
        columns = ", ".join(f"{column} AS part_{index}" for index, column in enumerate(_FAILURE_GROUP))
        same = " AND ".join(f"{column} IS wanted.part_{index}" for index, column in enumerate(_FAILURE_GROUP))
        query = f"""
            WITH wanted AS (SELECT {columns} {_RUNS_FROM} WHERE e.execution_id = :execution_id LIMIT 1),
            repeats AS (
                SELECT e.id, ROW_NUMBER() OVER (ORDER BY e.execution_start_ts, e.id) AS nth, COUNT(*) OVER () AS total
                {_FAILURES_FROM} JOIN wanted ON {same}
                WHERE {scope.sql()}
            )
            SELECT {RUN_REGISTRATION_COLUMNS}, {_RUN_APP_KEY} AS app_key, repeats.nth, repeats.total
            {_RUNS_FROM}
            JOIN repeats ON repeats.id = e.id
            WHERE repeats.nth = MIN(COALESCE(:nth, repeats.total), repeats.total)
        """
        params = {**scope.params, "execution_id": execution_id, "nth": nth}
        rows = await fetch_all_as_dicts(self.execute(query, params))
        if not rows:
            return None
        [row] = rows
        calls = await self.fetch_run_calls([row["execution_id"]] if row["execution_id"] is not None else [])
        return FailureRepeatResponse(entry=timeline_run_from_row(row, calls), nth=row["nth"], count=row["total"])

    async def timeline_near_misses(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineNearMiss]]:
        """The newest matching near-miss rollups, each with its row id."""
        # A rollup belongs to the range when its hour of drops overlaps it, and sorts by its last drop.
        where = bounded(replace(filters, until=None), after, SOURCE_RANKS["near_miss"], "m.last_ts", "m.id")
        if filters.until is not None:
            where.add("m.first_ts <= :until", until=filters.until)
        where.add(_NOT_WAIT_FOR_MISS)
        where.add_equal("l.app_key", "app_key", filters.app_key)
        where.add_equal("l.instance_name", "instance_name", filters.instance_name)
        where.add_in("l.handler_method", "handlers", filters.handlers)
        where.add_in("m.reason", "reasons", filters.miss_reasons)
        where.add_search(
            filters.needle,
            (
                "l.name",
                "l.handler_method",
                "m.filter",
                "m.trigger_topic",
                "m.trigger_entity_id",
                "m.trigger_old_value",
                "m.trigger_new_value",
            ),
            "m.trigger_entity_id IN (SELECT value FROM json_each(:named))",
            named=json.dumps(list(filters.named_entities)),
        )
        select = f"""
            SELECT m.id AS entry_id, {LISTENER_MISS_SELECT_COLUMNS},
                   l.id AS listener_id, l.name AS listener_name, l.handler_method AS listener_method,
                   l.app_key, l.instance_name
            FROM listener_misses m
            JOIN listeners l ON l.id = m.listener_id
        """
        rows = await self.timeline_rows(select, where, "m.last_ts", "m.id", limit)
        return [
            (
                row["entry_id"],
                TimelineNearMiss(
                    ts=row["last_ts"],
                    app_key=row["app_key"],
                    instance_name=row["instance_name"],
                    handler=HandlerRef(
                        kind="handler",
                        id=row["listener_id"],
                        name=row["listener_name"],
                        handler_method=row["listener_method"],
                        instance_name=row["instance_name"],
                    ),
                    miss=listener_miss_from_row(row),
                ),
            )
            for row in rows
        ]

    async def timeline_writes(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineWrite]]:
        """The newest matching API writes, each with its row id."""
        where = bounded(filters, after, SOURCE_RANKS["write"], "sent_ts", "id")
        where.add_equal("app_key", "app_key", filters.app_key)
        where.add_equal("instance_name", "instance_name", filters.instance_name)
        # A write is only listed under a filter when `show` asks for refused calls. Where runs are listed too, a
        # run's row stands for its calls, so only calls outside any run are listed: a run's many refused calls,
        # all newer than it, would otherwise push its own row off the page.
        if filters.show:
            where.add(f"outcome IN {SQL_REFUSED_OUTCOMES}")
            if "run" in filters.sources():
                # Only a run this request lists stands for its calls. One that started outside the range, or that
                # belongs to another app and called through this one's ``Api``, leaves its calls listed themselves.
                owner = Where()
                owner.add("e.execution_id = api_writes.execution_id")
                owner.add_equal(_RUN_APP_KEY, "run_app_key", filters.app_key)
                owner.add_equal(_RUN_INSTANCE, "run_instance_name", filters.instance_name)
                if filters.since is not None:
                    owner.add("e.execution_start_ts >= :run_since", run_since=filters.since)
                if filters.until is not None:
                    owner.add("e.execution_start_ts <= :run_until", run_until=filters.until)
                where.add(f"NOT EXISTS (SELECT 1 {_RUNS_FROM} WHERE {owner.sql()})", **owner.params)
        where.add_search(
            filters.needle,
            ("operation", "target", "error_message"),
            "EXISTS (SELECT 1 FROM json_each(:named) n WHERE instr(target, '\"' || n.value || '\"') > 0)",
            named=json.dumps(list(filters.named_entities)),
        )
        select = f"SELECT id AS entry_id, {API_WRITE_COLUMNS} FROM api_writes"
        rows = await self.timeline_rows(select, where, "sent_ts", "id", limit)
        return [
            (
                row["entry_id"],
                TimelineWrite(
                    ts=row["sent_ts"],
                    app_key=row["app_key"],
                    instance_name=row["instance_name"],
                    write=api_write_from_row(row),
                ),
            )
            for row in rows
        ]

    async def fetch_lifecycle_rows(
        self, kind: str, where: Where, limit: int
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Return ``lifecycle_events`` rows of one kind with their decoded ``details``."""
        where.add("kind = :kind", kind=kind)
        select = "SELECT id, app_key, instance_name, from_status, to_status, details, ts FROM lifecycle_events"
        rows = await self.timeline_rows(select, where, "ts", "id", limit)
        return [(row, json.loads(row["details"])) for row in rows]

    async def timeline_app_rows(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineAppStatus]]:
        """The newest matching app status changes, each with its row id."""
        where = bounded(filters, after, SOURCE_RANKS["app"], "ts", "id")
        where.add_equal("app_key", "app_key", filters.app_key)
        where.add_equal("instance_name", "instance_name", filters.instance_name)
        return [
            (
                row["id"],
                TimelineAppStatus.model_validate(
                    {
                        **details,
                        "ts": row["ts"],
                        "app_key": row["app_key"],
                        "instance_name": row["instance_name"],
                        "from_status": row["from_status"],
                        "to_status": row["to_status"],
                    }
                ),
            )
            for row, details in await self.fetch_lifecycle_rows("app", where, limit)
        ]

    async def timeline_connection_rows(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineConnection]]:
        """The newest connection changes, each with its row id."""
        where = bounded(filters, after, SOURCE_RANKS["connection"], "ts", "id")
        return [
            (
                row["id"],
                TimelineConnection.model_validate(
                    {**details, "ts": row["ts"], "from_status": row["from_status"], "to_status": row["to_status"]}
                ),
            )
            for row, details in await self.fetch_lifecycle_rows("connection", where, limit)
        ]

    async def timeline_block_rows(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineBlock]]:
        """The newest matching block changes, each with its row id."""
        where = bounded(filters, after, SOURCE_RANKS["block"], "ts", "id")
        where.add_equal("app_key", "app_key", filters.app_key)
        return [
            (
                row["id"],
                TimelineBlock.model_validate(
                    {**details, "ts": row["ts"], "app_key": row["app_key"], "to_status": row["to_status"]}
                ),
            )
            for row, details in await self.fetch_lifecycle_rows("block", where, limit)
        ]

    async def timeline_service_rows(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineService]]:
        """The newest service failures and recoveries, each with its row id."""
        where = bounded(filters, after, SOURCE_RANKS["service"], "ts", "id")
        return [
            (
                row["id"],
                TimelineService.model_validate(
                    {**details, "ts": row["ts"], "from_status": row["from_status"], "to_status": row["to_status"]}
                ),
            )
            for row, details in await self.fetch_lifecycle_rows("service", where, limit)
        ]

    async def timeline_session_starts(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineSessionStart]]:
        """The newest process starts, each with how the one before it ended."""
        where = bounded(filters, after, SOURCE_RANKS["session_start"], "s.started_at", "s.id")
        if "restart" in filters.show:
            where.add("p.stopped_at IS NOT NULL")
        # Only the session one id back is the previous process. A gap means retention deleted it, and an older one
        # would overstate the time down.
        select = """
            SELECT s.id, s.started_at, p.stopped_at AS previous_stopped_at, p.status AS previous_status
            FROM sessions s
            LEFT JOIN sessions p ON p.id = s.id - 1
        """
        rows = await self.timeline_rows(select, where, "s.started_at", "s.id", limit)
        entries: list[tuple[int, TimelineSessionStart]] = []
        for row in rows:
            stopped_at = row["previous_stopped_at"]
            entry = TimelineSessionStart.model_validate(
                {
                    "ts": row["started_at"],
                    "session_id": row["id"],
                    "previous_stopped_at": stopped_at,
                    "previous_end": None if stopped_at is None else session_end_kind(row["previous_status"]),
                    "down_seconds": None if stopped_at is None else max(0.0, row["started_at"] - stopped_at),
                }
            )
            entries.append((row["id"], entry))
        return entries

    async def timeline_session_ends(
        self, filters: TimelineFilters, after: tuple[float, int, int] | None, limit: int
    ) -> list[tuple[int, TimelineSessionEnd]]:
        """The newest process stops, each with its session id."""
        where = bounded(filters, after, SOURCE_RANKS["session_end"], "stopped_at", "id")
        where.add("stopped_at IS NOT NULL")
        select = "SELECT id, stopped_at, status, error_message FROM sessions"
        rows = await self.timeline_rows(select, where, "stopped_at", "id", limit)
        return [
            (
                row["id"],
                TimelineSessionEnd.model_validate(
                    {
                        "ts": row["stopped_at"],
                        "session_id": row["id"],
                        "end": session_end_kind(row["status"]) or "unclean",
                        "error_message": row["error_message"],
                    }
                ),
            )
            for row in rows
        ]

    async def get_timeline_counts(self, filters: TimelineFilters) -> tuple[list[TimelineHandlerCounts], int]:
        """Return each handler and job method's runs and near misses in the range by result, and the restarts.

        Only ``since``, ``until``, ``app_key``, ``instance_name`` and ``miss_reasons`` of ``filters`` apply.
        """
        runs = run_scope(replace(filters, handlers=()), None)
        sums = ", ".join(f"SUM({sql}) AS {name}" for name, sql in _RUN_SHOW_SQL.items())
        run_query = f"""
            SELECT {_RUN_APP_KEY} AS app_key, {_RUN_METHOD} AS handler_method,
                   CASE e.kind WHEN {SQL_KIND_JOB} THEN {SQL_KIND_JOB} ELSE {SQL_KIND_HANDLER} END AS kind,
                   COUNT(*) AS runs, SUM({_ROUTINE_RUN}) AS routine, {sums}
            {_RUNS_FROM}
            WHERE {runs.sql()}
            GROUP BY 1, 2, 3
        """
        misses = Where()
        if filters.since is not None:
            misses.add("m.last_ts >= :since", since=filters.since)
        if filters.until is not None:
            misses.add("m.first_ts <= :until", until=filters.until)
        misses.add(_NOT_WAIT_FOR_MISS)
        misses.add_equal("l.app_key", "app_key", filters.app_key)
        misses.add_equal("l.instance_name", "instance_name", filters.instance_name)
        misses.add_in("m.reason", "reasons", filters.miss_reasons)
        miss_query = f"""
            SELECT l.app_key, l.handler_method, {SQL_KIND_HANDLER} AS kind, SUM(m.count) AS near_misses
            FROM listener_misses m
            JOIN listeners l ON l.id = m.listener_id
            WHERE {misses.sql()}
            GROUP BY 1, 2
        """
        counted = ("runs", "routine", *_RUN_SHOW_SQL, "near_misses")
        totals: dict[tuple[str, str, str], dict[str, int]] = {}
        for query, params in ((run_query, runs.params), (miss_query, misses.params)):
            for row in await fetch_all_as_dicts(self.execute(query, params)):
                key = (row["app_key"], row["handler_method"], row["kind"])
                total = totals.setdefault(key, dict.fromkeys(counted, 0))
                total.update({name: row[name] for name in counted if name in row})
        handlers = [
            TimelineHandlerCounts.model_validate({"app_key": app_key, "handler_method": method, "kind": kind, **total})
            for (app_key, method, kind), total in sorted(totals.items())
        ]

        restarts = bounded(filters, None, SOURCE_RANKS["session_start"], "s.started_at", "s.id")
        restart_query = f"""
            SELECT COUNT(*) AS restarts FROM sessions s JOIN sessions p ON p.id = s.id - 1
            WHERE p.stopped_at IS NOT NULL AND {restarts.sql()}
        """
        [row] = await fetch_all_as_dicts(self.execute(restart_query, restarts.params))
        return handlers, row["restarts"]
