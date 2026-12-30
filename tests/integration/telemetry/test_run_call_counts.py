"""Call counts on runs and on the listener and job summaries, and the listener filters the summary serves."""

import pytest

from hassette.core.database.telemetry.helpers import SQL_REFUSED_OUTCOMES
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.core.database.telemetry.repository import TelemetryRepository
from tests.support.factories import make_listener_registration

from .helpers import (
    BASE_TS,
    DbFixture,
    insert_call,
    insert_execution,
    insert_invocation,
    insert_job,
    insert_listener,
    only_row,
)

APP = "porch"
REFUSED_OUTCOMES = ("rejected", "connection_lost", "unresolved", "not_sent")


async def seed_runs(db: DbFixture) -> tuple[int, int]:
    """A handler with an early and a late run, and a job with one run, each with refused and other calls."""
    db_svc, session_id = db
    listener = await insert_listener(db_svc, app_key=APP)
    job = await insert_job(db_svc, app_key=APP)
    for execution_id, at in (("early", 0), ("late", 100)):
        await insert_invocation(
            db_svc, listener, session_id, execution_start_ts=BASE_TS + at, execution_id=execution_id
        )
    await insert_execution(db_svc, job, session_id, execution_start_ts=BASE_TS + 100, execution_id="tick")

    await insert_call(db_svc, "w-early", execution_id="early", at=1, outcome="rejected")
    for index, outcome in enumerate((*REFUSED_OUTCOMES, "success", "pending")):
        await insert_call(db_svc, f"w-late-{index}", execution_id="late", at=101, outcome=outcome)
    # A call the run made through another app's Api is stored under that app, and is still the run's call.
    await insert_call(db_svc, "w-tick", execution_id="tick", at=101, outcome="rejected", app_key="other")
    await insert_call(db_svc, "w-outside", execution_id=None, at=101, outcome="rejected")
    return listener, job


async def test_each_run_counts_its_calls_and_refused_calls(query_service: TelemetryQueryService, db: DbFixture) -> None:
    listener, job = await seed_runs(db)

    handler_runs = await query_service.get_executions(listener_id=listener)
    job_run = await only_row(query_service.get_executions(job_id=job))

    assert {run.execution_id: (run.call_count, run.refused_call_count) for run in handler_runs} == {
        "early": (1, 1),
        "late": (6, len(REFUSED_OUTCOMES)),
    }
    assert (job_run.call_count, job_run.refused_call_count) == (1, 1)


@pytest.mark.parametrize(("since", "expected"), [(None, 5), (BASE_TS + 50, 4)], ids=["all", "since"])
async def test_summaries_count_refused_calls_of_the_runs_in_the_window(
    query_service: TelemetryQueryService, db: DbFixture, since: float | None, expected: int
) -> None:
    await seed_runs(db)

    listener = await only_row(query_service.get_listener_summary(app_key=APP, since=since))
    job = await only_row(query_service.get_job_summary(app_key=APP, since=since))

    assert listener.refused_call_count == expected
    assert job.refused_call_count == 1


async def test_a_handler_with_no_calls_counts_none(query_service: TelemetryQueryService, db: DbFixture) -> None:
    await insert_listener(db[0], app_key=APP)

    listener = await only_row(query_service.get_listener_summary(app_key=APP))

    assert listener.refused_call_count == 0
    assert listener.filters == []


async def test_filters_survive_registration_and_re_registration(
    query_service: TelemetryQueryService, db: DbFixture
) -> None:
    repository = TelemetryRepository(db[0])

    for filters in (("→ on",), ("→ on", "Porch.is_dark")):
        await repository.register_listener(make_listener_registration(app_key=APP, filters=filters), row_id=1)

    listener = await only_row(query_service.get_listener_summary(app_key=APP))
    assert listener.filters == ["→ on", "Porch.is_dark"]


async def test_refused_calls_use_partial_index(db: DbFixture) -> None:
    cursor = await db[0].db.execute(
        f"EXPLAIN QUERY PLAN SELECT execution_id FROM api_writes WHERE outcome IN {SQL_REFUSED_OUTCOMES}"
    )
    plan = " ".join(row["detail"] for row in await cursor.fetchall())

    assert "idx_aw_refused" in plan
