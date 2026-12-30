"""Recorded calls read by what they targeted: ``api_write_targets``, its triggers, and the queries over it."""

import json
import time
from typing import Any, get_args

import pytest
from hassette_wire import CallTargetKind

from hassette.api.writes import SERVICE_TARGET_KEYS
from hassette.core.database.service import DatabaseService
from hassette.core.database.telemetry.query_service import TelemetryQueryService

from .helpers import DbFixture, commit_returning_id, insert_job, insert_listener

APP_KEY = "porch"


async def insert_write(
    db_svc: DatabaseService,
    write_id: str,
    target: dict[str, list[str]] | None,
    *,
    sent_ts: float,
    app_key: str = APP_KEY,
    execution_id: str | None = None,
    outcome: str = "success",
) -> int:
    cursor = await db_svc.db.execute(
        """INSERT INTO api_writes (write_id, app_key, instance_name, execution_id, kind, operation, target,
                                   outcome, sent_ts)
           VALUES (?, ?, 'main', ?, 'call_service', 'light.turn_on', ?, ?, ?)""",
        (write_id, app_key, execution_id, None if target is None else json.dumps(target), outcome, sent_ts),
    )
    return await commit_returning_id(db_svc, cursor)


async def insert_run(db_svc: DatabaseService, session_id: int, execution_id: str, **registration: Any) -> None:
    """Insert a run of the registration in ``registration``: ``listener_id=`` or ``job_id=``."""
    ((column, row_id),) = registration.items()
    cursor = await db_svc.db.execute(
        f"""INSERT INTO executions (kind, {column}, session_id, execution_start_ts, duration_ms, status, execution_id)
            VALUES (?, ?, ?, ?, 1.0, 'success', ?)""",
        ("handler" if column == "listener_id" else "job", row_id, session_id, time.time(), execution_id),
    )
    await commit_returning_id(db_svc, cursor)


async def target_rows(db_svc: DatabaseService) -> list[tuple[str, str]]:
    cursor = await db_svc.db.execute("SELECT target_kind, target_id FROM api_write_targets ORDER BY 1, 2")
    return [(row[0], row[1]) for row in await cursor.fetchall()]


class TestTargetRows:
    async def test_every_service_target_key_is_indexed(self, db: DbFixture) -> None:
        """The migration spells the keys out in SQL, so a key added to the recorder needs a new migration."""
        db_svc, _ = db
        kinds = {key.removesuffix("_id") for key in SERVICE_TARGET_KEYS}
        await insert_write(db_svc, "w1", {key: ["x"] for key in SERVICE_TARGET_KEYS}, sent_ts=1.0)

        assert kinds == set(get_args(CallTargetKind))
        assert {kind for kind, _ in await target_rows(db_svc)} == kinds

    async def test_one_row_per_named_id(self, db: DbFixture) -> None:
        db_svc, _ = db
        await insert_write(
            db_svc, "w1", {"entity_id": ["light.a", "light.b", "light.a"], "area_id": ["porch"]}, sent_ts=1.0
        )
        await insert_write(db_svc, "helper", {"helper_id": ["vacation"]}, sent_ts=2.0)
        await insert_write(db_svc, "untargeted", None, sent_ts=3.0)

        assert await target_rows(db_svc) == [("area", "porch"), ("entity", "light.a"), ("entity", "light.b")]

    async def test_deleting_a_write_deletes_its_rows(self, db: DbFixture) -> None:
        db_svc, _ = db
        await insert_write(db_svc, "old", {"entity_id": ["light.a", "light.b"]}, sent_ts=1.0)
        await insert_write(db_svc, "new", {"entity_id": ["light.a"]}, sent_ts=2.0)

        await db_svc.db.execute("DELETE FROM api_writes WHERE write_id = 'old'")
        await db_svc.db.commit()

        assert await target_rows(db_svc) == [("entity", "light.a")]


class TestCalledTargets:
    async def test_counts_and_order_within_the_time_range(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, _ = db
        await insert_write(db_svc, "w1", {"entity_id": ["light.a"]}, sent_ts=10.0)
        await insert_write(db_svc, "w2", {"entity_id": ["light.a", "light.b"]}, sent_ts=20.0)
        await insert_write(db_svc, "w3", {"entity_id": ["light.a"]}, sent_ts=30.0)

        rows = await query_service.get_called_targets(since=20.0)

        assert [(r["target_id"], r["call_count"], r["last_called_ts"]) for r in rows] == [
            ("light.a", 2, 30.0),
            ("light.b", 1, 20.0),
        ]


class TestCallsByTarget:
    async def test_newest_first_counting_each_call_once(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, _ = db
        await insert_write(db_svc, "both", {"entity_id": ["light.a", "light.b"]}, sent_ts=10.0)
        await insert_write(db_svc, "refused", {"entity_id": ["light.b"]}, sent_ts=20.0, outcome="rejected")
        await insert_write(db_svc, "area", {"area_id": ["porch"]}, sent_ts=30.0, outcome="connection_lost")
        await insert_write(db_svc, "other", {"entity_id": ["light.c"]}, sent_ts=40.0)
        targets = [("entity", "light.a"), ("entity", "light.b"), ("area", "porch")]

        calls, total = await query_service.get_calls_by_target(targets, since=None, limit=2)

        assert total == 3
        assert [(c.call.write_id, c.call.outcome) for c in calls] == [
            ("area", "connection_lost"),
            ("refused", "rejected"),
        ]
        in_range, in_range_total = await query_service.get_calls_by_target(targets, since=25.0, limit=10)
        assert ([c.call.write_id for c in in_range], in_range_total) == (["area"], 1)

    async def test_no_targets_matches_nothing(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        db_svc, _ = db
        await insert_write(db_svc, "w1", {"entity_id": ["light.a"]}, sent_ts=1.0)

        assert await query_service.get_calls_by_target([], since=None, limit=10) == ([], 0)

    async def test_each_call_names_the_run_that_made_it(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, session_id = db
        listener_id = await insert_listener(db_svc, app_key=APP_KEY, handler_method="on_motion")
        job_id = await insert_job(db_svc, app_key=APP_KEY, job_name="nightly")
        await insert_run(db_svc, session_id, "by-handler", listener_id=listener_id)
        await insert_run(db_svc, session_id, "by-job", job_id=job_id)
        target = {"entity_id": ["light.a"]}
        await insert_write(db_svc, "handler", target, sent_ts=30.0, execution_id="by-handler")
        await insert_write(db_svc, "job", target, sent_ts=20.0, execution_id="by-job")
        await insert_write(db_svc, "unrecorded", target, sent_ts=10.0, execution_id="not-saved")

        calls, _ = await query_service.get_calls_by_target([("entity", "light.a")], since=None, limit=10)

        handler, job, unrecorded = calls
        assert handler.handler is not None
        assert handler.handler.handler_method == "on_motion"
        assert handler.execution is not None
        assert handler.execution.execution_id == "by-handler"
        assert handler.execution.trigger is not None
        assert handler.trigger_type is None
        assert job.handler is not None
        assert job.handler.name == "nightly"
        assert job.trigger_type == "interval"
        assert (unrecorded.execution, unrecorded.handler) == (None, None)

    async def test_another_apps_run_is_left_off(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        db_svc, session_id = db
        listener_id = await insert_listener(db_svc, app_key="other_app")
        await insert_run(db_svc, session_id, "theirs", listener_id=listener_id)
        await insert_write(db_svc, "w1", {"entity_id": ["light.a"]}, sent_ts=1.0, execution_id="theirs")

        calls, _ = await query_service.get_calls_by_target([("entity", "light.a")], since=None, limit=10)

        assert (calls[0].call.app_key, calls[0].execution, calls[0].handler) == (APP_KEY, None, None)


@pytest.mark.parametrize("since", [None, 0.0], ids=["all-history", "windowed"])
async def test_empty_database(
    query_service: TelemetryQueryService,
    db: DbFixture,  # noqa: ARG001
    since: float | None,
) -> None:
    assert await query_service.get_called_targets(since=since) == []
