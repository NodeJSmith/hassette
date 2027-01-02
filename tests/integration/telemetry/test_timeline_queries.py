"""The framework timeline: which rows each filter selects, their order, and paging across sources."""

import json
import time
from contextlib import AbstractAsyncContextManager
from typing import Any
from unittest.mock import MagicMock

import aiosqlite
import pytest
from hassette_wire import TimelineEntry, TimelineEntryType, TimelineSessionStart, TimelineShow

from hassette.bus.bus import WAIT_FOR_HANDLER_METHOD
from hassette.core.database.failsafe import record_cleanup
from hassette.core.database.queries.lifecycle_rows import CleanupDetails
from hassette.core.database.queries.query_service import DatabaseQueryService
from hassette.core.database.queries.repository import DatabaseRepository
from hassette.core.database.service import DatabaseService
from hassette.exceptions import InvalidTimelineCursorError
from hassette.pipeline_counters import PipelineCounter, PipelineCounters
from hassette.schemas.timeline_filters import TimelineFilters

from .helpers import DbFixture, commit_returning_id, insert_job, insert_listener

APP = "porch"
OTHER = "garage"
APP_ROWS = [
    "near_miss@106",
    "failed",
    "write@103.5",
    "called",
    "write@102.5",
    "refused-poll",
    "by-hand",
    "routine",
    "app@91",
    "connection@90",
    "session_start@80",
    "session_end@50",
    "session_start@10",
]


async def insert_run(
    db_svc: DatabaseService,
    session_id: int,
    ts: float,
    *,
    listener_id: int | None = None,
    job_id: int | None = None,
    status: str = "success",
    execution_id: str,
    trigger_mode: str | None = None,
    error_message: str | None = None,
    source_tier: str = "app",
) -> None:
    cursor = await db_svc.db.execute(
        """INSERT INTO executions (kind, listener_id, job_id, session_id, execution_start_ts, duration_ms, status,
                                   execution_id, trigger_mode, error_message, source_tier)
           VALUES (?, ?, ?, ?, ?, 1.0, ?, ?, ?, ?, ?)""",
        (
            "handler" if listener_id is not None else "job",
            listener_id,
            job_id,
            session_id,
            ts,
            status,
            execution_id,
            trigger_mode,
            error_message,
            source_tier,
        ),
    )
    await commit_returning_id(db_svc, cursor)


async def insert_write(
    db_svc: DatabaseService,
    ts: float,
    execution_id: str | None,
    *,
    outcome: str = "success",
    app_key: str = APP,
    target: str = "light.stair",
) -> None:
    cursor = await db_svc.db.execute(
        """INSERT INTO api_writes (write_id, app_key, instance_name, execution_id, kind, operation, target,
                                   outcome, sent_ts)
           VALUES (?, ?, 'main', ?, 'call_service', 'light.turn_on', ?, ?, ?)""",
        (f"w{ts}", app_key, execution_id, json.dumps({"entity_id": [target]}), outcome, ts),
    )
    await commit_returning_id(db_svc, cursor)


async def insert_lifecycle(
    db_svc: DatabaseService,
    session_id: int,
    ts: float,
    kind: str,
    to_status: str,
    *,
    app_key: str | None = None,
    instance_name: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    cursor = await db_svc.db.execute(
        """INSERT INTO lifecycle_events (session_id, kind, app_key, instance_name, from_status, to_status,
                                         details, ts)
           VALUES (?, ?, ?, ?, NULL, ?, ?, ?)""",
        (session_id, kind, app_key, instance_name, to_status, json.dumps(details or {}), ts),
    )
    await commit_returning_id(db_svc, cursor)


async def insert_session(db_svc: DatabaseService, started_at: float, stopped_at: float | None, status: str) -> int:
    cursor = await db_svc.db.execute(
        "INSERT INTO sessions (started_at, last_heartbeat_at, stopped_at, status) VALUES (?, ?, ?, ?)",
        (started_at, stopped_at or started_at, stopped_at, status),
    )
    return await commit_returning_id(db_svc, cursor)


async def insert_miss(db_svc: DatabaseService, listener_id: int, first: float, last: float, reason: str) -> None:
    cursor = await db_svc.db.execute(
        """INSERT INTO listener_misses (listener_id, hour_ts, reason, filter, count, first_ts, last_ts,
                                        trigger_entity_id)
           VALUES (?, 0, ?, 'is_dark', 3, ?, ?, 'binary_sensor.stair')""",
        (listener_id, reason, first, last),
    )
    await commit_returning_id(db_svc, cursor)


@pytest.fixture
async def seeded(db: DbFixture) -> None:
    """One crashed session, then a running one with an app's runs, writes, near misses and framework rows.

    The fixture's own session row is replaced, so ids and times are fixed.
    """
    db_svc, _ = db
    await db_svc.db.execute("DELETE FROM sessions")
    await db_svc.db.execute("DELETE FROM sqlite_sequence WHERE name = 'sessions'")
    await insert_session(db_svc, 10.0, 50.0, "unknown")
    session = await insert_session(db_svc, 80.0, None, "running")

    handler = await insert_listener(db_svc, app_key=APP, handler_method="Porch.on_motion")
    job = await insert_job(db_svc, app_key=APP, handler_method="Porch.poll", job_name="poll")
    other = await insert_listener(db_svc, app_key=OTHER, handler_method="Garage.on_door")

    await insert_lifecycle(db_svc, session, 90.0, "connection", "connected")
    await insert_lifecycle(db_svc, session, 91.0, "app", "running", app_key=APP, instance_name="main")
    await insert_lifecycle(db_svc, session, 92.0, "app", "running", app_key=OTHER, instance_name="main")
    await insert_lifecycle(db_svc, session, 93.0, "block", "blocked", app_key=OTHER, details={"reason": "only_app"})
    await insert_run(db_svc, session, 100.0, job_id=job, execution_id="routine")
    await insert_run(db_svc, session, 101.0, job_id=job, execution_id="by-hand", trigger_mode="manual")
    await insert_run(db_svc, session, 102.0, job_id=job, execution_id="refused-poll")
    await insert_write(db_svc, 102.5, "refused-poll", outcome="rejected")
    await insert_run(db_svc, session, 103.0, listener_id=handler, execution_id="called")
    await insert_write(db_svc, 103.5, "called")
    await insert_run(
        db_svc, session, 104.0, listener_id=handler, execution_id="failed", status="error", error_message="Boom"
    )
    await insert_run(db_svc, session, 105.0, listener_id=other, execution_id="garage")
    await insert_miss(db_svc, handler, 60.0, 106.0, "filter")
    await insert_miss(db_svc, other, 60.0, 107.0, "busy")


def labels(entries: list[TimelineEntry]) -> list[str]:
    """One short label per entry: a run's execution id, else its type and time."""
    return [
        entry.run.execution.execution_id or "" if entry.type == "run" else f"{entry.type}@{entry.ts:g}"
        for entry in entries
    ]


async def read(service: DatabaseQueryService, *, limit: int = 100, **filters: Any) -> list[str]:
    entries, _ = await service.get_timeline(TimelineFilters(**filters), limit=limit)
    return labels(entries)


@pytest.mark.usefixtures("seeded")
class TestTimeline:
    async def test_without_an_app_lists_runs_and_framework_rows(self, query_service: DatabaseQueryService) -> None:
        assert await read(query_service) == [
            "garage",
            "failed",
            "called",
            "refused-poll",
            "by-hand",
            "routine",
            "block@93",
            "app@92",
            "app@91",
            "connection@90",
            "session_start@80",
            "session_end@50",
            "session_start@10",
        ]

    async def test_with_an_app_adds_its_near_misses_and_writes(self, query_service: DatabaseQueryService) -> None:
        assert await read(query_service, app_key=APP) == APP_ROWS

    async def test_pages_join_without_gaps_or_repeats(self, query_service: DatabaseQueryService) -> None:
        seen: list[str] = []
        cursor = None
        for _ in APP_ROWS:
            entries, cursor = await query_service.get_timeline(TimelineFilters(app_key=APP), limit=2, cursor=cursor)
            seen += labels(entries)
            if cursor is None:
                break

        assert seen == APP_ROWS

    async def test_pages_split_rows_that_share_a_time(self, query_service: DatabaseQueryService, db: DbFixture) -> None:
        db_svc, _ = db
        for name in ("a", "b"):
            await insert_lifecycle(db_svc, 2, 200.0, "app", "running", app_key=name, instance_name="main")
        await insert_lifecycle(db_svc, 2, 200.0, "connection", "connected")

        first, cursor = await query_service.get_timeline(TimelineFilters(since=200.0), limit=1)
        second, cursor = await query_service.get_timeline(TimelineFilters(since=200.0), limit=1, cursor=cursor)
        third, cursor = await query_service.get_timeline(TimelineFilters(since=200.0), limit=1, cursor=cursor)

        assert [entry.type for entry in first + second + third] == ["app", "app", "connection"]
        assert [entry.app_key for entry in first + second if entry.type == "app"] == ["b", "a"]
        assert cursor is None

    async def test_time_range_keeps_a_near_miss_hour_that_overlaps_it(
        self, query_service: DatabaseQueryService
    ) -> None:
        rows = await read(query_service, app_key=APP, since=101.0, until=103.0)

        assert rows == ["near_miss@106", "called", "write@102.5", "refused-poll", "by-hand"]
        assert await read(query_service, app_key=APP, since=60.0, until=70.0) == ["near_miss@106"]

    async def test_restart_carries_how_the_previous_process_ended(self, query_service: DatabaseQueryService) -> None:
        entries, _ = await query_service.get_timeline(TimelineFilters(include=("session_start",)), limit=10)

        latest, first = (entry for entry in entries if isinstance(entry, TimelineSessionStart))
        assert (latest.previous_stopped_at, latest.previous_end, latest.down_seconds) == (50.0, "unclean", 30.0)
        assert (first.previous_stopped_at, first.previous_end, first.down_seconds) == (None, None, None)

    async def test_hiding_routine_runs_keeps_refused_and_manual_ones(self, query_service: DatabaseQueryService) -> None:
        rows = await read(query_service, app_key=APP, include=("run",), routine=False)

        assert rows == ["failed", "called", "refused-poll", "by-hand"]

    async def test_handler_narrows_runs_and_keeps_framework_rows(self, query_service: DatabaseQueryService) -> None:
        rows = await read(query_service, app_key=APP, handlers=("Porch.on_motion",))

        assert rows == ["near_miss@106", "failed", "called", "app@91", "connection@90", "session_start@80",
                        "session_end@50", "session_start@10"]  # fmt: skip

    @pytest.mark.parametrize(
        ("show", "expected"),
        [
            (("failed",), ["failed"]),
            (("refused",), ["refused-poll"]),
            (("called",), ["called", "refused-poll"]),
            (("no_calls",), ["by-hand", "routine"]),
            (("near_miss",), ["near_miss@106"]),
            (("restart",), ["session_start@80"]),
            (("failed", "restart"), ["failed", "session_start@80"]),
        ],
    )
    async def test_show_lists_only_matching_rows(
        self, query_service: DatabaseQueryService, show: tuple[str, ...], expected: list[str]
    ) -> None:
        assert await read(query_service, app_key=APP, show=show, routine=False) == expected

    @pytest.mark.parametrize(
        ("search", "named", "expected"),
        [
            ("boom", (), ["failed"]),
            ("on_motion", (), ["near_miss@106", "failed", "called"]),
            ("light.stair", (), ["write@103.5", "called", "write@102.5", "refused-poll"]),
            ("ceiling", ("light.stair",), ["write@103.5", "called", "write@102.5", "refused-poll"]),
            ("nothing like it", (), []),
        ],
    )
    async def test_search(
        self, query_service: DatabaseQueryService, search: str, named: tuple[str, ...], expected: list[str]
    ) -> None:
        assert await read(query_service, app_key=APP, search=search, named_entities=named) == expected

    @pytest.mark.parametrize("search", ["about to call", "turn_on_lamp"])
    async def test_search_reads_a_runs_log_lines_and_their_stacks(
        self, db: DbFixture, query_service: DatabaseQueryService, search: str
    ) -> None:
        db_svc, _ = db
        cursor = await db_svc.db.execute(
            """INSERT INTO log_records (seq, timestamp, level, logger_name, message, stack, execution_id)
               VALUES (1, 103.0, 'INFO', 'porch', 'About to call', 'File "porch.py", in turn_on_lamp', 'called')"""
        )
        await commit_returning_id(db_svc, cursor)

        assert await read(query_service, app_key=APP, search=search) == ["called"]

    async def test_miss_reason_narrows_near_misses(self, query_service: DatabaseQueryService) -> None:
        rows = await read(query_service, include=("near_miss",), miss_reasons=("filter",))

        assert rows == ["near_miss@106"]

    async def test_counts(self, query_service: DatabaseQueryService) -> None:
        handlers, restarts = await query_service.get_timeline_counts(TimelineFilters(app_key=APP))

        by_method = {row.handler_method: row for row in handlers}
        poll = by_method["Porch.poll"]
        motion = by_method["Porch.on_motion"]
        assert (poll.kind, poll.runs, poll.routine, poll.refused, poll.called, poll.no_calls) == ("job", 3, 1, 1, 1, 2)
        assert (motion.kind, motion.runs, motion.failed, motion.called, motion.near_misses) == ("handler", 2, 1, 1, 3)
        assert restarts == 1

    async def test_bad_cursor_is_refused(self, query_service: DatabaseQueryService) -> None:
        with pytest.raises(InvalidTimelineCursorError):
            await query_service.get_timeline(TimelineFilters(), limit=1, cursor="nonsense")

    async def test_losses_cover_saved_and_unsaved_counts_in_the_range(
        self, query_service: DatabaseQueryService, db: DbFixture, db_hassette: MagicMock
    ) -> None:
        db_svc, session_id = db
        db_hassette.try_session_id.return_value = session_id
        counters = PipelineCounters()
        counters.increment(PipelineCounter.API_WRITE_RECORD_DROPPED, 2)
        counters.increment(PipelineCounter.LOG_QUEUE_OVERFLOW)
        counters.increment(PipelineCounter.WS_CLIENT_CLOSED_TOO_SLOW)
        await DatabaseRepository(db_svc).upsert_counter_slices(session_id, counters.unsaved())
        counters.mark_saved(counters.unsaved())
        counters.increment(PipelineCounter.API_WRITE_RECORD_DROPPED)
        db_hassette.pipeline_counters = counters

        now = time.time()
        (loss,) = await query_service.get_timeline_losses(TimelineFilters(since=now - 60))
        assert (loss.name, loss.count) == ("Calls to Home Assistant not saved", 3)
        slices = await query_service.get_counter_slices(since=now - 60)
        assert sum(item.count for item in slices if item.counter == "api_write_record_dropped") == 3
        assert await query_service.get_timeline_losses(TimelineFilters(until=now - 3600)) == []

    @pytest.mark.parametrize(
        ("include", "lost"),
        [(["run"], ["Runs not saved"]), (["near_miss"], ["Filtered-out events not saved"]), (["service"], [])],
    )
    async def test_losses_cover_only_what_the_request_lists(
        self,
        query_service: DatabaseQueryService,
        db: DbFixture,
        db_hassette: MagicMock,
        include: list[TimelineEntryType],
        lost: list[str],
    ) -> None:
        db_hassette.try_session_id.return_value = db[1]
        counters = PipelineCounters()
        counters.increment(PipelineCounter.EXECUTION_WRITE_QUEUE_OVERFLOW)
        counters.increment(PipelineCounter.LISTENER_MISS_FLUSH_FAILED)
        db_hassette.pipeline_counters = counters

        losses = await query_service.get_timeline_losses(TimelineFilters(include=include))
        assert [loss.name for loss in losses] == lost

    async def test_removed_history_counts_only_when_it_reaches_the_range(
        self, query_service: DatabaseQueryService, db: DbFixture
    ) -> None:
        db_svc, _ = db
        assert await query_service.get_removed_before() is None
        row_id = await record_cleanup(db_svc.db, CleanupDetails(runs_before=100.0), None)
        assert row_id is not None
        await record_cleanup(db_svc.db, CleanupDetails(runs_before=103.0), row_id)

        assert await query_service.get_removed_before() == 103.0
        assert await query_service.get_removed_before(since=102.0) == 103.0
        assert await query_service.get_removed_before(since=104.0) is None

    @pytest.mark.parametrize("filters", [{"show": ("near_miss",)}, {"include": ("near_miss",)}])
    async def test_near_misses_without_an_app(
        self, query_service: DatabaseQueryService, filters: dict[str, Any]
    ) -> None:
        assert await read(query_service, **filters) == ["near_miss@107", "near_miss@106"]

    async def test_wait_for_drops_are_not_near_misses(self, query_service: DatabaseQueryService, db: DbFixture) -> None:
        db_svc, _ = db
        waiter = await insert_listener(db_svc, app_key=APP, handler_method=WAIT_FOR_HANDLER_METHOD)
        await insert_miss(db_svc, waiter, 60.0, 108.0, "filter")

        assert await read(query_service, app_key=APP, include=("near_miss",)) == ["near_miss@106"]
        handlers, _ = await query_service.get_timeline_counts(TimelineFilters(app_key=APP))
        assert WAIT_FOR_HANDLER_METHOD not in [row.handler_method for row in handlers]

    async def test_service_rows_are_listed_whichever_app_is_picked(
        self, query_service: DatabaseQueryService, db: DbFixture
    ) -> None:
        db_svc, _ = db
        await insert_lifecycle(db_svc, 2, 200.0, "service", "failed", details={"service": "BusService"})

        assert await read(query_service, app_key=APP, since=200.0) == ["service@200"]


@pytest.mark.usefixtures("seeded")
async def test_show_refused_lists_a_call_made_outside_any_run(
    query_service: DatabaseQueryService, db: DbFixture
) -> None:
    db_svc, _ = db
    await insert_write(db_svc, 200, None, outcome="rejected")
    await insert_write(db_svc, 201, None)
    # A run's own refused calls don't get rows of their own, so they can't push its row off a full page.
    for ts in (202, 203, 204):
        await insert_write(db_svc, ts, "refused-poll", outcome="rejected")

    rows = await read(query_service, app_key=APP, include=("run", "write"), show=("refused",), limit=2)

    assert rows == ["write@200", "refused-poll"]


@pytest.mark.usefixtures("seeded")
async def test_show_refused_lists_the_call_of_a_run_that_started_before_the_range(
    query_service: DatabaseQueryService, db: DbFixture
) -> None:
    db_svc, _ = db
    await insert_write(db_svc, 300, "refused-poll", outcome="rejected")

    rows = await read(query_service, app_key=APP, include=("run", "write"), show=("refused",), since=300.0)

    assert rows == ["write@300"]


@pytest.mark.usefixtures("seeded")
async def test_show_refused_lists_a_call_another_apps_run_made_through_this_app(
    query_service: DatabaseQueryService, db: DbFixture
) -> None:
    db_svc, _ = db
    await insert_write(db_svc, 300, "refused-poll", outcome="rejected", app_key="other_app")

    rows = await read(query_service, app_key="other_app", include=("run", "write"), show=("refused",))

    assert rows == ["write@300"]


@pytest.fixture
async def failing(db: DbFixture) -> None:
    """A job that failed four times, three with the same error, and a handler that timed out once."""
    db_svc, session = db
    job = await insert_job(db_svc, app_key=APP, handler_method="Porch.poll", job_name="poll")
    handler = await insert_listener(db_svc, app_key=APP, handler_method="Porch.on_motion")
    for ts, message in ((101.0, "Boom"), (102.0, "Boom"), (103.0, "Other"), (104.0, "Boom")):
        await insert_run(
            db_svc, session, ts, job_id=job, status="error", error_message=message, execution_id=f"{message}-{ts:g}"
        )
    await insert_run(db_svc, session, 105.0, job_id=job, execution_id="fine")
    await insert_run(db_svc, session, 106.0, listener_id=handler, status="timed_out", execution_id="slow")


@pytest.mark.usefixtures("failing")
class TestFoldedFailures:
    async def test_lists_the_newest_with_how_many_it_stands_for(self, query_service: DatabaseQueryService) -> None:
        filters = TimelineFilters(app_key=APP, include=["run"], fold_failures=True)

        entries, _ = await query_service.get_timeline(filters, limit=10)

        assert labels(entries) == ["slow", "fine", "Boom-104", "Other-103"]
        repeats = [entry.repeats.model_dump() if entry.type == "run" and entry.repeats else None for entry in entries]
        assert repeats == [None, None, {"count": 3, "first_ts": 101.0}, None]

    async def test_the_count_is_the_same_on_a_later_page(self, query_service: DatabaseQueryService) -> None:
        filters = TimelineFilters(app_key=APP, include=["run"], fold_failures=True)
        _, cursor = await query_service.get_timeline(filters, limit=2)

        [entry], _ = await query_service.get_timeline(filters, limit=1, cursor=cursor)

        assert entry.type == "run"
        assert entry.repeats is not None
        assert entry.repeats.count == 3

    @pytest.mark.parametrize(
        ("filters", "listed"),
        [
            ({"show": ["failed"]}, ["Boom-104", "Other-103"]),
            ({"since": 103.5}, ["slow", "fine", "Boom-104"]),
            ({"until": 102.5}, ["Boom-102"]),
            ({"handlers": ["Porch.on_motion"]}, ["slow"]),
            ({"search": "boom"}, ["Boom-104", "Boom-102", "Boom-101"]),
        ],
    )
    async def test_folds_within_the_other_filters(
        self, query_service: DatabaseQueryService, filters: dict[str, Any], listed: list[str]
    ) -> None:
        assert await read(query_service, app_key=APP, include=["run"], fold_failures=True, **filters) == listed

    async def test_a_failure_listed_for_its_refused_call_is_not_folded(
        self, query_service: DatabaseQueryService, db: DbFixture
    ) -> None:
        await insert_write(db[0], 101.5, "Boom-101", outcome="rejected")

        assert await read(query_service, app_key=APP, include=["run"], show=["refused"], fold_failures=True) == [
            "Boom-101"
        ]

    async def test_an_older_failure_with_a_refused_call_is_listed_beside_the_newest(
        self, query_service: DatabaseQueryService, db: DbFixture
    ) -> None:
        await insert_write(db[0], 101.5, "Boom-101", outcome="rejected")
        filters = TimelineFilters(app_key=APP, include=["run", "write"], show=["failed", "refused"], fold_failures=True)

        entries, _ = await query_service.get_timeline(filters, limit=10)

        assert labels(entries) == ["Boom-104", "Other-103", "Boom-101"]
        repeats = [entry.repeats.count if entry.type == "run" and entry.repeats else None for entry in entries]
        assert repeats == [3, None, None]

    @pytest.mark.parametrize(
        ("nth", "since", "found"),
        [
            (None, None, ("Boom-104", 3, 3)),
            (1, None, ("Boom-101", 1, 3)),
            (2, None, ("Boom-102", 2, 3)),
            (9, None, ("Boom-104", 3, 3)),
            (1, 101.5, ("Boom-102", 1, 2)),
        ],
    )
    async def test_steps_through_the_identical_ones(
        self,
        query_service: DatabaseQueryService,
        nth: int | None,
        since: float | None,
        found: tuple[str, int, int],
    ) -> None:
        repeat = await query_service.get_failure_repeat("Boom-102", nth=nth, since=since)

        assert repeat is not None
        assert (repeat.entry.run.execution.execution_id, repeat.nth, repeat.count) == found

    @pytest.mark.parametrize("execution_id", ["fine", "missing"])
    async def test_a_run_that_did_not_fail_has_none(
        self, query_service: DatabaseQueryService, execution_id: str
    ) -> None:
        assert await query_service.get_failure_repeat(execution_id, nth=None, since=None) is None


@pytest.mark.parametrize(
    ("show", "index"),
    [(["failed", "timed_out"], "idx_exec_status_time"), (["refused"], "idx_aw_refused")],
)
async def test_looking_for_problems_does_not_read_every_run(
    query_service: DatabaseQueryService,
    db: DbFixture,
    show: list[TimelineShow],
    index: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A healthy app has nothing to find, so a lookup that starts from the runs reads all of them."""
    queries: list[tuple[str, dict[str, Any]]] = []
    execute = query_service.execute

    def record(query: str, params: dict[str, Any] | None = None) -> AbstractAsyncContextManager[aiosqlite.Cursor]:
        queries.append((query, params or {}))
        return execute(query, params)

    monkeypatch.setattr(query_service, "execute", record)
    await query_service.timeline_runs(TimelineFilters(app_key=APP, since=1.0, show=show), None, 2)

    cursor = await db[0].db.execute(f"EXPLAIN QUERY PLAN {queries[0][0]}", queries[0][1])
    plan = [row["detail"] for row in await cursor.fetchall()]
    assert any(index in step for step in plan), plan
    assert not any(step.startswith("SCAN e") for step in plan), plan
