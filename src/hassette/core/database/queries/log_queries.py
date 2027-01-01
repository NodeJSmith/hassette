"""Log query methods: the recent tail, one execution's lines, and the paged, counted log view."""

import base64
import binascii
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, assert_never

from hassette_wire import QueryAuthor, QueryLogSort

from hassette.core.database.queries.helpers import (
    SQL_HANDLER_REF_COLUMNS,
    SQL_KIND_HANDLER,
    SQL_KIND_JOB,
    SQL_REGISTRATION_JOINS,
    SQL_UNATTRIBUTED_APP,
    fetch_all_as_dicts,
    handler_ref,
    log_record_filter_clauses,
    row_to_dict,
)
from hassette.exceptions import InvalidLogCursorError
from hassette.schemas.query_constants import (
    EXECUTION_DETAIL_DEFAULT_LIMIT,
    LOG_PAGE_DEFAULT_LIMIT,
    RECENT_LOGS_DEFAULT_LIMIT,
)
from hassette.types.types import LOG_LEVELS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from contextlib import AbstractAsyncContextManager

    import aiosqlite

# The joins that lead from a log line to the listener or job whose execution wrote it. Retired registrations
# keep their row, so a line from a handler removed since still resolves.
LOG_HANDLER_JOINS = f"""
    LEFT JOIN executions e ON lr.execution_id = e.execution_id
    {SQL_REGISTRATION_JOINS}
"""

# Every log row, its owning execution's kind, and the columns handler_ref reads (all NULL when the line was
# written outside a run).
LOG_VIEW_COLUMNS = f"""
    lr.*, e.kind AS execution_kind, {SQL_HANDLER_REF_COLUMNS},
    COALESCE(l.instance_name, sj.instance_name) AS handler_instance_name
"""

# Callers append WHERE/ORDER/LIMIT.
LOG_RECORD_SELECT = f"SELECT {LOG_VIEW_COLUMNS} FROM log_records lr {LOG_HANDLER_JOINS}"

HANDLER_METHOD_SQL = "COALESCE(l.handler_method, sj.handler_method)"

# The method name without its module and class: listeners store "module.Class.method" and jobs "Class.method",
# so ordering the stored strings would order by module first. rtrim() strips every trailing non-dot character,
# leaving the prefix up to the last dot.
HANDLER_SHORT_NAME_SQL = (
    f"substr({HANDLER_METHOD_SQL}, length(rtrim({HANDLER_METHOD_SQL}, replace({HANDLER_METHOD_SQL}, '.', ''))) + 1)"
)

# A number that rises with severity, so "worst first" is a descending sort.
LEVEL_RANK_SQL = (
    "CASE lr.level " + " ".join(f"WHEN '{name}' THEN {value}" for name, value in LOG_LEVELS.items()) + " ELSE 0 END"
)


@dataclass(frozen=True)
class SortKey:
    """One term of a log page's ``ORDER BY``, which a cursor also records the last row's value of."""

    sql: str
    descending: bool = False


NEWEST_KEYS = (SortKey("lr.timestamp", True), SortKey("lr.seq", True), SortKey("lr.id", True))
"""Newest first. ``seq`` orders lines sharing a timestamp; ``id`` makes the order total, since ``seq`` restarts
with each server run."""


def time_floor(since: float | None) -> float:
    """``since``, or a bound that excludes nothing.

    With no lower time bound SQLite can scan the table and sort all of it to fill one page; given any bound it
    reads in time order and stops early.
    """
    return since if since is not None else 0.0


def log_sort_keys(sort: QueryLogSort) -> tuple[SortKey, ...]:
    """The ``ORDER BY`` terms for a sort. Each ends in a unique column, so no two lines ever tie."""
    match sort:
        case "newest":
            return NEWEST_KEYS
        case "oldest":
            return tuple(SortKey(key.sql) for key in NEWEST_KEYS)
        case "level":
            return (SortKey(LEVEL_RANK_SQL, True), *NEWEST_KEYS)
        case "app":
            # Lines with no app sort under the name they're shown as.
            app = f"(CASE WHEN {SQL_UNATTRIBUTED_APP} THEN 'Hassette' ELSE lr.app_key END) COLLATE NOCASE"
            return (SortKey(app), *NEWEST_KEYS)
        case "handler":
            # The first term puts lines no handler or job wrote after all the named ones. Its parentheses matter:
            # a cursor compares against it, and ">=" binds tighter than "IS".
            return (
                SortKey(f"({HANDLER_METHOD_SQL} IS NULL)"),
                SortKey(f"COALESCE({HANDLER_SHORT_NAME_SQL}, '') COLLATE NOCASE"),
                *NEWEST_KEYS,
            )
        case _ as unreachable:
            assert_never(unreachable)


def after_cursor_clause(keys: "Sequence[SortKey]", values: "Sequence[Any]") -> tuple[str, dict[str, Any]]:
    """The ``WHERE`` term keeping only the rows that sort after the row whose key values are ``values``."""
    params = {f"cursor_{i}": value for i, value in enumerate(values)}
    branches: list[str] = []
    for i, key in enumerate(keys):
        ties = [f"{earlier.sql} = :cursor_{j}" for j, earlier in enumerate(keys[:i])]
        compare = "<" if key.descending else ">"
        branches.append(" AND ".join([*ties, f"{key.sql} {compare} :cursor_{i}"]))
    # The leading bound is implied by the branches. SQLite can't use an OR as an index range, but it can use this.
    bound = f"{keys[0].sql} {'<=' if keys[0].descending else '>='} :cursor_0"
    return f"{bound} AND ({' OR '.join(f'({branch})' for branch in branches)})", params


def encode_log_cursor(sort: QueryLogSort, snapshot_id: int, values: "Sequence[Any]") -> str:
    """Pack where a page ended into the opaque string a client sends back for the next one."""
    return base64.urlsafe_b64encode(json.dumps([sort, snapshot_id, *values]).encode()).decode()


def decode_log_cursor(cursor: str, sort: QueryLogSort) -> tuple[int, list[Any]]:
    """Return ``(snapshot_id, key values)`` from a cursor.

    Raises:
        InvalidLogCursorError: The string isn't a cursor, or it came from a page in another sort order.
    """
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (binascii.Error, ValueError) as exc:
        raise InvalidLogCursorError("cursor is not one this server issued") from exc
    match payload:
        case [str(cursor_sort), int(snapshot_id), *values] if all(isinstance(v, int | float | str) for v in values):
            pass
        case _:
            raise InvalidLogCursorError("cursor is not one this server issued")
    if cursor_sort != sort:
        raise InvalidLogCursorError(f"cursor belongs to a page sorted by {cursor_sort!r}, not {sort!r}")
    if len(values) != len(log_sort_keys(sort)):
        raise InvalidLogCursorError("cursor is not one this server issued")
    # Integers past SQLite's 64 bits would fail at the query rather than here. No issued cursor holds a number that big.
    numbers = [snapshot_id, *(value for value in values if not isinstance(value, str))]
    if not all(abs(number) < 2**63 for number in numbers):
        raise InvalidLogCursorError("cursor is not one this server issued")
    return snapshot_id, values


def log_search_clause(search: str) -> tuple[str, dict[str, str]]:
    """The ``WHERE`` term for a text search, ignoring the case of ASCII letters, over a line and what wrote it.

    Covers the message, the call stack, the traceback, the writing function, logger and file, the app key, and the
    handler or job that was running. Needs ``LOG_HANDLER_JOINS``.
    """
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    columns = (
        "lr.message",
        "lr.stack",
        "lr.exc_info",
        "lr.func_name",
        "lr.logger_name",
        "lr.file_name",
        "lr.app_key",
        "l.name",
        "l.handler_method",
        "sj.job_name",
        "sj.handler_method",
    )
    clause = " OR ".join(f"{column} LIKE :search ESCAPE '\\'" for column in columns)
    return f"({clause})", {"search": f"%{escaped}%"}


def with_handler_ref(row: dict[str, Any]) -> dict[str, Any]:
    """Add the ``handler`` entry a log row's wire model reads to ``row``, and return it."""
    # The row's own instance_name is the line's; the handler's ref carries its registration's.
    row["handler"] = handler_ref({**row, "instance_name": row["handler_instance_name"]})
    return row


class LogQueriesMixin:
    """Log query methods, mixed into DatabaseQueryService."""

    if TYPE_CHECKING:
        # Provided by DatabaseQueryService; declared for type narrowing within the mixin.
        execute: "Callable[..., AbstractAsyncContextManager[aiosqlite.Cursor]]"

    # The e2e test double in tests/e2e/conftest.py stands in for this method, so its filter params must
    # match these: drift would silently break e2e log filtering.
    async def get_log_records(
        self,
        *,
        limit: int = RECENT_LOGS_DEFAULT_LIMIT,
        since: float | None = None,
        until: float | None = None,
        app_key: str | None = None,
        level: str | None = None,
        execution_id: str | None = None,
        author: QueryAuthor | None = None,
        instance_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch log records with optional filters, ordered by timestamp DESC.

        ``author=None`` applies the default view (see ``log_author_clause``) before the ``LIMIT``, so
        hidden framework lines never use up the row cap.
        """
        clauses, params = log_record_filter_clauses(
            # One execution's lines come from its own index, which a time bound would draw SQLite away from.
            since=since if execution_id is not None else time_floor(since),
            until=until,
            app_key=app_key,
            levels=None if level is None else [level],
            execution_id=execution_id,
            author=author,
            instance_name=instance_name,
        )

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params["limit"] = limit

        query = f"""
            {LOG_RECORD_SELECT}
            {where}
            ORDER BY lr.timestamp DESC, lr.seq DESC, lr.id DESC
            LIMIT :limit
        """
        return [with_handler_ref(row) for row in await fetch_all_as_dicts(self.execute(query, params))]

    async def get_log_records_by_execution(
        self,
        execution_id: str,
        *,
        limit: int = EXECUTION_DETAIL_DEFAULT_LIMIT,
        author: QueryAuthor | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch a single execution's log records, ordered by seq ASC.

        ``author`` filters as in ``get_log_records``; ``None`` applies the default view.
        """
        clauses, params = log_record_filter_clauses(execution_id=execution_id, author=author)
        params["limit"] = limit + 1
        query = f"""
            {LOG_RECORD_SELECT}
            WHERE {" AND ".join(clauses)}
            ORDER BY lr.seq ASC
            LIMIT :limit
        """
        async with self.execute(query, params) as cursor:
            rows = list(await cursor.fetchall())
        truncated = len(rows) > limit
        return [with_handler_ref(row_to_dict(row)) for row in rows[:limit]], truncated

    async def get_newest_log_id(self) -> int:
        """The highest stored log record id, or 0 with none. Ids only ever rise, so it marks "stored by now"."""
        async with self.execute("SELECT COALESCE(MAX(id), 0) FROM log_records") as cursor:
            row = await cursor.fetchone()
        return row[0] if row else 0

    async def get_log_page(
        self,
        *,
        sort: QueryLogSort = "newest",
        cursor: str | None = None,
        limit: int = LOG_PAGE_DEFAULT_LIMIT,
        since: float | None = None,
        until: float | None = None,
        app_key: str | None = None,
        instance_name: str | None = None,
        levels: "Sequence[str] | None" = None,
        handlers: "Sequence[str] | None" = None,
        search: str | None = None,
        author: QueryAuthor | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, int]:
        """Fetch one page of log records, as ``(rows, next_cursor, snapshot_id)``.

        The first page fixes ``snapshot_id``, the newest record stored at that moment, and the cursor carries it, so
        later pages hold nothing written since. The filters aren't in the cursor, so a caller sends the same ones
        with every page.

        One gap: a run's record is written after the run ends, so its lines gain their handler then. Under the
        handler sort, a handler filter or a search on a handler name, lines of a run that ends between two pages
        can be missed until the listing is read again.

        Raises:
            InvalidLogCursorError: ``cursor`` isn't one issued for this ``sort``.
        """
        after: list[Any] | None = None
        if cursor is None:
            snapshot_id = await self.get_newest_log_id()
        else:
            snapshot_id, after = decode_log_cursor(cursor, sort)

        clauses, params = log_record_filter_clauses(
            since=time_floor(since),
            until=until,
            app_key=app_key,
            instance_name=instance_name,
            levels=levels,
            author=author,
            up_to_id=snapshot_id,
        )
        if handlers:
            names = {f"handler_{i}": name for i, name in enumerate(handlers)}
            clauses.append(f"{HANDLER_METHOD_SQL} IN ({', '.join(f':{key}' for key in names)})")
            params.update(names)
        if search:
            clause, search_params = log_search_clause(search)
            clauses.append(clause)
            params.update(search_params)

        keys = log_sort_keys(sort)
        if after is not None:
            clause, cursor_params = after_cursor_clause(keys, after)
            clauses.append(clause)
            params.update(cursor_params)
        # One row past the page says whether there is a next one.
        params["limit"] = limit + 1

        key_columns = ", ".join(f"{key.sql} AS sort_key_{i}" for i, key in enumerate(keys))
        order_by = ", ".join(f"{key.sql} {'DESC' if key.descending else 'ASC'}" for key in keys)
        query = f"""
            SELECT {LOG_VIEW_COLUMNS}, {key_columns}
            FROM log_records lr {LOG_HANDLER_JOINS}
            WHERE {" AND ".join(clauses)}
            ORDER BY {order_by}
            LIMIT :limit
        """
        rows = await fetch_all_as_dicts(self.execute(query, params))
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            next_cursor = encode_log_cursor(sort, snapshot_id, [rows[-1][f"sort_key_{i}"] for i in range(len(keys))])
        return [with_handler_ref(row) for row in rows], next_cursor, snapshot_id

    async def get_log_counts(
        self,
        *,
        since: float | None = None,
        until: float | None = None,
        app_key: str | None = None,
        instance_name: str | None = None,
        search: str | None = None,
        after_id: int | None = None,
        up_to_id: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Count log records by every dimension a log view filters on, as ``(groups, snapshot_id)``.

        One group per app, handler method, level and author, so a caller can total any combination itself and
        apply its own rules for what a filter option covers. ``snapshot_id`` is ``up_to_id``, or the newest record
        stored now.
        """
        snapshot_id = up_to_id if up_to_id is not None else await self.get_newest_log_id()
        clauses, params = log_record_filter_clauses(
            since=since,
            until=until,
            app_key=app_key,
            instance_name=instance_name,
            author="all",
            after_id=after_id,
            up_to_id=snapshot_id,
        )
        if search:
            clause, search_params = log_search_clause(search)
            clauses.append(clause)
            params.update(search_params)

        # The group_ aliases keep GROUP BY off the raw columns of the same name, which would split the
        # lines no app owns back out by their stored app_key.
        query = f"""
            SELECT
                CASE WHEN {SQL_UNATTRIBUTED_APP} THEN NULL ELSE lr.app_key END AS group_app_key,
                {HANDLER_METHOD_SQL} AS group_handler_method,
                CASE WHEN l.id IS NOT NULL THEN {SQL_KIND_HANDLER}
                     WHEN sj.id IS NOT NULL THEN {SQL_KIND_JOB} END AS handler_kind,
                lr.level, lr.author,
                COUNT(*) AS count,
                MAX(lr.timestamp) AS latest_timestamp
            FROM log_records lr {LOG_HANDLER_JOINS}
            WHERE {" AND ".join(clauses)}
            GROUP BY group_app_key, group_handler_method, handler_kind, lr.level, lr.author
        """
        rows = await fetch_all_as_dicts(self.execute(query, params))
        for row in rows:
            row["app_key"] = row.pop("group_app_key")
            row["handler_method"] = row.pop("group_handler_method")
        return rows, snapshot_id
