"""Integration tests for the paged, counted log view (log_queries.py)."""

import itertools
import time
from typing import Any

import pytest
from hassette_wire import LogAuthor, LogCountGroup, LogEntry, QueryLogSort

from hassette.core.database.queries.log_queries import encode_log_cursor
from hassette.core.database.queries.query_service import DatabaseQueryService
from hassette.core.database.service import DatabaseService
from hassette.exceptions import InvalidLogCursorError

from .helpers import DbFixture, insert_execution, insert_job, insert_listener

SEQ_COUNTER = itertools.count(1)
BASE_TS = 1_000_000.0


async def insert_line(
    db_svc: DatabaseService,
    message: str,
    *,
    ts: float = BASE_TS,
    level: str = "INFO",
    app_key: str | None = "test_app",
    author: LogAuthor = "app",
    execution_id: str | None = None,
    exc_info: str | None = None,
    stack: str | None = None,
    file_name: str | None = None,
    seq: int | None = None,
) -> None:
    await db_svc.db.execute(
        """INSERT INTO log_records
               (seq, timestamp, level, logger_name, func_name, file_name, lineno, message,
                exc_info, stack, app_key, instance_name, execution_id, author)
           VALUES (?, ?, ?, 'hassette.test', 'write_line', ?, 1, ?, ?, ?, ?, 'instance_0', ?, ?)""",
        (
            next(SEQ_COUNTER) if seq is None else seq,
            ts,
            level,
            file_name,
            message,
            exc_info,
            stack,
            app_key,
            execution_id,
            author,
        ),
    )
    await db_svc.db.commit()


async def read_all_pages(query_service: DatabaseQueryService, **filters: Any) -> list[str]:
    """Follow ``next_cursor`` to the end and return every message in the order served."""
    messages: list[str] = []
    cursor = None
    while True:
        rows, cursor, _ = await query_service.get_log_page(cursor=cursor, **filters)
        messages.extend(row["message"] for row in rows)
        if cursor is None:
            return messages


async def add_job_run(db: DbFixture, execution_id: str, *, app_key: str = "test_app", method: str) -> int:
    db_svc, session_id = db
    job_id = await insert_job(db_svc, app_key=app_key, job_name=method, handler_method=method)
    await insert_execution(db_svc, job_id, session_id, execution_id=execution_id)
    return job_id


async def insert_mixed_lines(db_svc: DatabaseService) -> None:
    """Seven lines with shared timestamps and levels, so paging has ties to get through."""
    await insert_line(db_svc, "a-info-1", ts=BASE_TS + 1, app_key="alpha")
    await insert_line(db_svc, "b-error-1", ts=BASE_TS + 1, level="ERROR", app_key="beta")
    await insert_line(db_svc, "none-info-2", ts=BASE_TS + 2, app_key=None, author="framework")
    await insert_line(db_svc, "a-warn-3", ts=BASE_TS + 3, level="WARNING", app_key="alpha")
    await insert_line(db_svc, "b-info-3", ts=BASE_TS + 3, app_key="beta")
    await insert_line(db_svc, "a-error-4", ts=BASE_TS + 4, level="ERROR", app_key="alpha")
    await insert_line(db_svc, "b-info-5", ts=BASE_TS + 5, app_key="beta")


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("newest", "b-info-5 a-error-4 b-info-3 a-warn-3 none-info-2 b-error-1 a-info-1"),
        ("oldest", "a-info-1 b-error-1 none-info-2 a-warn-3 b-info-3 a-error-4 b-info-5"),
        ("level", "a-error-4 b-error-1 a-warn-3 b-info-5 b-info-3 none-info-2 a-info-1"),
        # Lines no app owns sort as "Hassette".
        ("app", "a-error-4 a-warn-3 a-info-1 b-info-5 b-info-3 b-error-1 none-info-2"),
    ],
)
@pytest.mark.parametrize("limit", [1, 2, 3, 100])
async def test_pages_reach_every_line_in_sort_order(
    db: DbFixture, query_service: DatabaseQueryService, sort: QueryLogSort, expected: str, limit: int
) -> None:
    await insert_mixed_lines(db[0])

    assert await read_all_pages(query_service, sort=sort, limit=limit, author="all") == expected.split()


@pytest.mark.parametrize("limit", [1, 2, 100])
async def test_handler_sort_orders_by_method_name_and_puts_unattributed_last(
    db: DbFixture, query_service: DatabaseQueryService, limit: int
) -> None:
    db_svc, _ = db
    # "aaa.Zed.alpha" must sort as "alpha", ahead of "Zed.beta".
    await add_job_run(db, "run-beta", method="Zed.beta")
    await add_job_run(db, "run-alpha", method="zzz.Zed.alpha")
    await insert_line(db_svc, "outside-a run", ts=BASE_TS + 9)
    await insert_line(db_svc, "beta", ts=BASE_TS + 2, execution_id="run-beta")
    await insert_line(db_svc, "alpha-old", ts=BASE_TS + 1, execution_id="run-alpha")
    await insert_line(db_svc, "alpha-new", ts=BASE_TS + 3, execution_id="run-alpha")

    messages = await read_all_pages(query_service, sort="handler", limit=limit)

    assert messages == ["alpha-new", "alpha-old", "beta", "outside-a run"]


@pytest.mark.parametrize("sort", ["newest", "oldest", "level", "app", "handler"])
async def test_lines_written_while_paging_stay_off_later_pages(
    db: DbFixture, query_service: DatabaseQueryService, sort: QueryLogSort
) -> None:
    db_svc, _ = db
    await insert_mixed_lines(db_svc)
    before = await read_all_pages(query_service, sort=sort, limit=100, author="all")
    first, cursor, snapshot_id = await query_service.get_log_page(sort=sort, limit=3, author="all")

    # One line that would sort ahead of everything, and one behind it.
    await insert_line(db_svc, "late-new", ts=BASE_TS + 100, level="CRITICAL", app_key="aaa")
    await insert_line(db_svc, "late-old", ts=BASE_TS - 100, level="DEBUG", app_key="zzz")

    rest: list[str] = []
    while cursor is not None:
        rows, cursor, later_snapshot_id = await query_service.get_log_page(
            sort=sort, limit=3, author="all", cursor=cursor
        )
        assert later_snapshot_id == snapshot_id
        rest.extend(row["message"] for row in rows)
    assert [row["message"] for row in first] + rest == before
    groups, _ = await query_service.get_log_counts(after_id=snapshot_id)
    assert sum(group["count"] for group in groups) == 2


@pytest.mark.parametrize("cursor", ["not base64!", "bm90IGpzb24=", "WyJuZXdlc3QiXQ=="])
async def test_rejects_a_cursor_it_did_not_issue(query_service: DatabaseQueryService, cursor: str) -> None:
    with pytest.raises(InvalidLogCursorError):
        await query_service.get_log_page(cursor=cursor)


@pytest.mark.parametrize("oversized", [2**63, -(2**70), 1e300])
@pytest.mark.parametrize("position", [0, 1, 2, 3], ids=["snapshot-id", "timestamp", "seq", "id"])
async def test_rejects_a_cursor_with_a_number_past_64_bits(
    query_service: DatabaseQueryService, position: int, oversized: int | float
) -> None:
    numbers: list[Any] = [1, BASE_TS, 1, 1]
    numbers[position] = oversized

    with pytest.raises(InvalidLogCursorError):
        await query_service.get_log_page(cursor=encode_log_cursor("newest", numbers[0], numbers[1:]))


async def test_accepts_a_cursor_holding_the_largest_sqlite_integer(query_service: DatabaseQueryService) -> None:
    largest = 2**63 - 1

    rows, _, snapshot_id = await query_service.get_log_page(
        cursor=encode_log_cursor("newest", largest, [BASE_TS, largest, largest])
    )

    assert (rows, snapshot_id) == ([], largest)


async def test_rejects_a_cursor_from_another_sort(db: DbFixture, query_service: DatabaseQueryService) -> None:
    await insert_mixed_lines(db[0])
    _, cursor, _ = await query_service.get_log_page(sort="level", limit=1)

    with pytest.raises(InvalidLogCursorError, match="sorted by 'level'"):
        await query_service.get_log_page(sort="newest", cursor=cursor)


async def test_filters_by_time_window_levels_and_owner(db: DbFixture, query_service: DatabaseQueryService) -> None:
    await insert_mixed_lines(db[0])

    window = await read_all_pages(query_service, since=BASE_TS + 2, until=BASE_TS + 3, author="all")
    severe = await read_all_pages(query_service, levels=["ERROR", "WARNING"])
    unowned = await read_all_pages(query_service, app_key="__hassette__", author="all")

    assert window == ["b-info-3", "a-warn-3", "none-info-2"]
    assert severe == ["a-error-4", "a-warn-3", "b-error-1"]
    assert unowned == ["none-info-2"]


async def test_filters_by_handler_method(db: DbFixture, query_service: DatabaseQueryService) -> None:
    db_svc, _ = db
    await add_job_run(db, "run-one", method="App.one")
    await add_job_run(db, "run-two", method="App.two")
    await add_job_run(db, "run-three", method="App.three")
    for execution_id in ("run-one", "run-two", "run-three", None):
        await insert_line(db_svc, str(execution_id), execution_id=execution_id)

    messages = await read_all_pages(query_service, handlers=["App.one", "App.two"])

    assert messages == ["run-two", "run-one"]


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("KITCHEN", ["Turned on the kitchen light"]),
        ("zerodivision", ["boom"]),
        ("dim_the_hall", ["from a run"]),
        ("100%", ["battery at 100%"]),
        ("a_b", ["a_b"]),
        ("stair_lights.py", ["from a file"]),
        ("in on_door", ["stalled"]),
    ],
)
async def test_search_covers_message_stack_traceback_and_handler_literally(
    db: DbFixture, query_service: DatabaseQueryService, search: str, expected: list[str]
) -> None:
    db_svc, _ = db
    await add_job_run(db, "run-dim", method="App.dim_the_hall")
    await insert_line(db_svc, "Turned on the kitchen light")
    await insert_line(db_svc, "boom", exc_info="Traceback\nZeroDivisionError: division by zero")
    await insert_line(db_svc, "from a run", execution_id="run-dim")
    await insert_line(db_svc, "battery at 100%")
    await insert_line(db_svc, "battery at 1000")
    await insert_line(db_svc, "a_b")
    await insert_line(db_svc, "aXb")
    await insert_line(db_svc, "from a file", file_name="stair_lights.py")
    await insert_line(db_svc, "stalled", stack='  File "apps/door.py", line 3, in on_door')

    assert await read_all_pages(query_service, search=search) == expected


async def test_line_names_its_handler_after_the_handler_is_removed(
    db: DbFixture, query_service: DatabaseQueryService
) -> None:
    db_svc, session_id = db
    listener_id = await insert_listener(db_svc, name="hall motion", handler_method="app.App.on_motion")
    await db_svc.db.execute(
        "INSERT INTO executions (kind, listener_id, session_id, execution_start_ts, duration_ms, status, execution_id) "
        "VALUES ('handler', ?, ?, ?, 1.0, 'success', 'run-gone')",
        (listener_id, session_id, time.time()),
    )
    await db_svc.db.execute("UPDATE listeners SET retired_at = ? WHERE id = ?", (time.time(), listener_id))
    await insert_line(db_svc, "from a removed handler", execution_id="run-gone")
    await insert_line(db_svc, "outside any run")

    rows, _, _ = await query_service.get_log_page(sort="oldest")

    entries = [LogEntry.model_validate(row) for row in rows]
    assert entries[0].handler is not None
    assert (entries[0].handler.kind, entries[0].handler.name, entries[0].handler.handler_method) == (
        "handler",
        "hall motion",
        "app.App.on_motion",
    )
    assert entries[1].handler is None


async def test_counts_group_by_every_filter_dimension(db: DbFixture, query_service: DatabaseQueryService) -> None:
    db_svc, _ = db
    await add_job_run(db, "run-one", method="App.one")
    await insert_line(db_svc, "first", ts=BASE_TS + 1, execution_id="run-one")
    await insert_line(db_svc, "second", ts=BASE_TS + 2, execution_id="run-one")
    await insert_line(db_svc, "outside", ts=BASE_TS + 3, level="DEBUG")
    await insert_line(db_svc, "framework", ts=BASE_TS + 4, app_key=None, author="framework")
    await insert_line(db_svc, "too old", ts=BASE_TS - 50)

    groups, snapshot_id = await query_service.get_log_counts(since=BASE_TS)

    counts = {
        (g.app_key, g.handler_method, g.handler_kind, g.level, g.author): (g.count, g.latest_timestamp)
        for g in (LogCountGroup.model_validate(row) for row in groups)
    }
    assert counts == {
        ("test_app", "App.one", "job", "INFO", "app"): (2, BASE_TS + 2),
        ("test_app", None, None, "DEBUG", "app"): (1, BASE_TS + 3),
        (None, None, None, "INFO", "framework"): (1, BASE_TS + 4),
    }
    assert snapshot_id == 5


async def test_counts_stop_at_up_to_id_and_follow_search(db: DbFixture, query_service: DatabaseQueryService) -> None:
    db_svc, _ = db
    await insert_line(db_svc, "kitchen one")
    await insert_line(db_svc, "hall")
    await insert_line(db_svc, "kitchen two")

    groups, snapshot_id = await query_service.get_log_counts(search="kitchen", up_to_id=2)

    assert [group["count"] for group in groups] == [1]
    assert snapshot_id == 2
