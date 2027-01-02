"""The size failsafe deletes app runs together with their calls, and records how far back it reached."""

import json
import sqlite3
import time
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from hassette.core.database.failsafe import delete_runs_and_calls
from hassette.core.database.service import DatabaseService

from ._fixtures_retention import (
    ALWAYS_OVER_LIMIT_MB,
    count_rows,
    db,
    make_failing_execute,
    make_log_record_row,
    mock_hassette_for_db,
    retention_service,
    run_size_failsafe,
    set_failsafe_caps,
)

__all__ = ["db", "mock_hassette_for_db", "retention_service"]  # re-exposed as fixtures

UNDER_LIMIT_MB = 0.0


@pytest.fixture(autouse=True)
async def session(db: aiosqlite.Connection) -> int:
    """A session for the cleanup row to belong to."""
    now = time.time()
    cursor = await db.execute(
        "INSERT INTO sessions (started_at, last_heartbeat_at, status) VALUES (?, ?, 'running')", (now, now)
    )
    await db.commit()
    assert cursor.lastrowid is not None
    return cursor.lastrowid


async def insert_run(db: aiosqlite.Connection, run: str, started: float, *calls: float) -> None:
    """Insert an app run, and one call it made at each of ``calls``."""
    await db.execute(
        "INSERT INTO executions (kind, listener_id, execution_start_ts, source_tier, execution_id)"
        " VALUES ('handler', 1, ?, 'app', ?)",
        (started, run),
    )
    for ts in calls:
        await insert_call(db, ts, run)


async def insert_call(db: aiosqlite.Connection, ts: float, run: str | None = None) -> None:
    """Insert a call made at ``ts``, by ``run`` or by no recorded run."""
    await db.execute(
        "INSERT INTO api_writes (write_id, app_key, instance_name, kind, outcome, sent_ts, execution_id)"
        " VALUES (?, 'app', 'app', 'call_service', 'success', ?, ?)",
        (f"{run}@{ts}", ts, run),
    )


async def kept(db: aiosqlite.Connection) -> tuple[list[str], list[str]]:
    """The run ids and call ids still stored, oldest first."""
    async with db.execute("SELECT execution_id FROM executions ORDER BY execution_start_ts") as cursor:
        runs = [row[0] for row in await cursor.fetchall()]
    async with db.execute("SELECT write_id FROM api_writes ORDER BY sent_ts") as cursor:
        calls = [row[0] for row in await cursor.fetchall()]
    return runs, calls


async def cleanups(db: aiosqlite.Connection) -> list[float]:
    """The ``runs_before`` of each stored cleanup row."""
    async with db.execute("SELECT details FROM lifecycle_events WHERE kind = 'cleanup' ORDER BY id") as cursor:
        return [json.loads(row[0])["runs_before"] for row in await cursor.fetchall()]


def one_batch(batches: int = 1) -> AsyncMock:
    """Live sizes that let the run delete ``batches`` batches of runs, after five empty checks before them."""
    return AsyncMock(side_effect=[*[ALWAYS_OVER_LIMIT_MB] * (4 + batches), *[UNDER_LIMIT_MB] * 5])


async def test_a_kept_run_keeps_its_calls_and_a_deleted_one_takes_them_along(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    """Only the two oldest runs go, with the call one of them made after the next run started."""
    set_failsafe_caps(retention_service)
    await insert_run(db, "a", 100.0, 101.0)
    await insert_run(db, "b", 200.0, 201.0, 350.0)
    await insert_run(db, "c", 300.0, 301.0)
    await insert_run(db, "d", 400.0, 401.0)
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=one_batch())

    # Two calls are the batch's limit too, and the second oldest call is b's first.
    assert await kept(db) == (["c", "d"], ["c@301.0", "d@401.0"])
    assert await cleanups(db) == [200.0]


async def test_calls_without_a_run_go_by_their_own_age(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    """Many calls with no run can't push the few runs out faster than their age."""
    set_failsafe_caps(retention_service)
    for ts in (10.0, 20.0, 30.0, 40.0):
        await insert_call(db, ts)
    await insert_run(db, "a", 35.0, 36.0)
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=one_batch())

    assert await kept(db) == (["a"], ["None@30.0", "a@36.0", "None@40.0"])
    assert await cleanups(db) == [20.0]


async def test_one_cleanup_is_one_row_that_reaches_as_far_as_its_last_batch(
    db: aiosqlite.Connection, session: int, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    set_failsafe_caps(retention_service)
    for index in range(6):
        await insert_run(db, f"run{index}", 100.0 + index)
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=one_batch(2))
    assert await cleanups(db) == [103.0]
    assert await count_rows(db, "lifecycle_events", kind="cleanup", session_id=session) == 1

    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=one_batch())
    assert await cleanups(db) == [103.0, 105.0]


async def test_a_later_batch_does_not_move_the_record_back(db: aiosqlite.Connection) -> None:
    """A run saved between two batches can be older than what the first one deleted."""
    await insert_run(db, "a", 100.0)
    first = await delete_runs_and_calls(db, batch_limit=10, cleanup_row_id=None)
    await insert_run(db, "saved-late", 50.0)

    second = await delete_runs_and_calls(db, batch_limit=10, cleanup_row_id=first.cleanup_row_id)

    assert second.runs == 1
    assert await cleanups(db) == [100.0]


async def test_a_cleanup_that_reached_no_runs_records_nothing(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    await insert_run(db, "a", 100.0, 101.0)
    await retention_service.insert_log_records([make_log_record_row(1, 50.0, "log", level="DEBUG")])

    sizes = AsyncMock(side_effect=[ALWAYS_OVER_LIMIT_MB, *[UNDER_LIMIT_MB] * 5])
    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=sizes)

    assert await count_rows(db, "log_records") == 0
    assert await kept(db) == (["a"], ["a@101.0"])
    assert await cleanups(db) == []


async def test_the_calls_of_a_run_that_is_not_saved_yet_are_kept(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    """A run is saved when it ends, after its calls. One that never was saved doesn't keep its calls for good."""
    now = time.time()
    await insert_call(db, 100.0, "never-saved")
    await insert_call(db, now - 60, "still-running")
    await insert_call(db, now - 30)
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db)

    assert await kept(db) == ([], [f"still-running@{now - 60}"])


async def test_kept_calls_do_not_hold_up_the_runs_after_them(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    """A whole batch of the oldest calls belongs to a run still going."""
    set_failsafe_caps(retention_service)
    now = time.time()
    await insert_call(db, now - 90, "still-running")
    await insert_call(db, now - 80, "still-running")
    for age in (70, 60, 50):
        await insert_run(db, f"saved{age}", now - age, now - age + 1)
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db, live_size=one_batch())

    assert (await kept(db))[0] == ["saved50"]


async def test_a_batch_that_deletes_nothing_records_nothing(
    db: aiosqlite.Connection, mock_hassette_for_db: MagicMock, retention_service: DatabaseService
) -> None:
    await insert_call(db, time.time(), "still-running")
    await db.commit()

    await run_size_failsafe(retention_service, mock_hassette_for_db)

    assert await cleanups(db) == []


@pytest.mark.parametrize("fail_on", ["DELETE FROM api_writes", "INSERT INTO lifecycle_events"])
async def test_a_failed_batch_leaves_runs_calls_and_record_as_they_were(
    db: aiosqlite.Connection,
    mock_hassette_for_db: MagicMock,
    retention_service: DatabaseService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fail_on: str,
) -> None:
    await insert_run(db, "a", 100.0, 101.0)
    await db.commit()
    with monkeypatch.context() as patched:
        patched.setattr(db, "execute", make_failing_execute(db, fail_on, sqlite3.OperationalError("disk full")))
        await run_size_failsafe(retention_service, mock_hassette_for_db, caplog)

    assert not db.in_transaction
    assert await kept(db) == (["a"], ["a@101.0"])
    assert await cleanups(db) == []
    assert "Size failsafe failed for app executions, api writes" in caplog.text
