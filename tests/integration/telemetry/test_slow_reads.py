"""One slow read must not hold up the others, nor make a healthy database look broken."""

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.exceptions import TelemetryUnavailableError
from tests.support.helpers import HANG_GUARD_TIMEOUT_SECONDS

from .helpers import DbFixture

READ_TIMEOUT_SECONDS = 0.5
SLOW_QUERY = """
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT 20000000) SELECT COUNT(*) FROM n
"""
"""Takes seconds, well past ``READ_TIMEOUT_SECONDS``, in SQLite itself, as a real slow query does."""


@pytest.fixture(autouse=True)
def short_read_timeout(db: DbFixture, db_hassette: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    monkeypatch.setattr(db_hassette.config.database, "read_timeout_seconds", READ_TIMEOUT_SECONDS)


async def read(service: TelemetryQueryService, query: str) -> object:
    async with service.execute(query) as cursor:
        row = await cursor.fetchone()
    assert row is not None
    return row[0]


async def start_slow_read(service: TelemetryQueryService) -> asyncio.Task[object]:
    slow = asyncio.create_task(read(service, SLOW_QUERY))
    await asyncio.sleep(READ_TIMEOUT_SECONDS / 10)
    return slow


async def test_a_read_that_waited_out_a_slow_one_still_answers(query_service: TelemetryQueryService) -> None:
    """The slow one stops at its limit, and the time spent waiting for it doesn't count against the next read's."""
    slow = await start_slow_read(query_service)

    assert await read(query_service, "SELECT 1") == 1
    with pytest.raises(TelemetryUnavailableError):
        await slow


async def test_a_summary_that_waited_out_a_slow_read_still_answers(query_service: TelemetryQueryService) -> None:
    slow = await start_slow_read(query_service)

    assert await query_service.get_all_app_summaries() == {}
    with pytest.raises(TelemetryUnavailableError):
        await slow


async def test_a_cancelled_read_stops_its_query(query_service: TelemetryQueryService) -> None:
    slow = await start_slow_read(query_service)

    slow.cancel()
    with pytest.raises(asyncio.CancelledError):
        await slow
    assert await read(query_service, "SELECT 1") == 1


@pytest.mark.parametrize("steps", range(1, 6))
async def test_a_read_cancelled_as_its_row_arrives_does_not_break_later_reads(
    query_service: TelemetryQueryService, steps: int
) -> None:
    """Its statement is open with nobody holding the cursor, and an open statement keeps SQLite's interrupt in force."""
    cancelled = asyncio.create_task(read(query_service, "SELECT 1"))
    # Each step lets it queue one call, then keeps the event loop from hearing that the call is done.
    for _ in range(steps):
        await asyncio.sleep(0)
        time.sleep(0.05)  # noqa: ASYNC251 - blocking the loop is the point
    cancelled.cancel()
    await asyncio.gather(cancelled, return_exceptions=True)

    assert await read(query_service, "SELECT 1") == 1


async def test_a_read_gives_up_when_too_many_are_ahead_of_it(query_service: TelemetryQueryService) -> None:
    ahead = [asyncio.create_task(read(query_service, SLOW_QUERY)) for _ in range(6)]
    await asyncio.sleep(0)

    with pytest.raises(TelemetryUnavailableError, match="other reads"):
        await asyncio.wait_for(read(query_service, "SELECT 1"), HANG_GUARD_TIMEOUT_SECONDS)
    for task in ahead:
        task.cancel()
    await asyncio.gather(*ahead, return_exceptions=True)


async def test_health_check_answers_during_a_slow_read(query_service: TelemetryQueryService) -> None:
    slow = await start_slow_read(query_service)

    await query_service.check_health()

    assert not slow.done()
    slow.cancel()
    await asyncio.gather(slow, return_exceptions=True)


async def test_health_check_reads_the_file(query_service: TelemetryQueryService, db: DbFixture) -> None:
    """The open connection answers a trivial query without the file, so the check can't rely on it."""
    path = db[0]._db_path
    moved = path.rename(path.with_suffix(".moved"))
    try:
        with pytest.raises(TelemetryUnavailableError):
            await query_service.check_health()

        path.write_bytes(b"not a database" * 1000)
        with pytest.raises(TelemetryUnavailableError):
            await query_service.check_health()
    finally:
        moved.rename(path)

    await query_service.check_health()
