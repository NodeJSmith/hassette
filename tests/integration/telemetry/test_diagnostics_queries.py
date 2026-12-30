"""Diagnostics history: pairing lost connections and service failures, and listing freezes."""

import json
from typing import Any

import pytest

from hassette.core.database.service import DatabaseService
from hassette.core.database.telemetry.diagnostics_queries import pair_outages, pair_service_failures
from hassette.core.database.telemetry.query_service import TelemetryQueryService

from .helpers import DbFixture, commit_returning_id

NOW = 1000.0
STARTUP = [(1.0, "disconnected", "connecting", None), (2.0, "connecting", "connected", None)]

Step = tuple[float, str, str, str | None]
"""A connection row as ``(ts, from_status, to_status, cause)``."""


def connection_rows(*steps: Step, stopped_at: float | None = None) -> list[dict[str, Any]]:
    """Rows from ``(ts, from_status, to_status, cause)`` steps, as the session query returns them."""
    return [
        {
            "ts": ts,
            "from_status": old,
            "to_status": new,
            "details": json.dumps({} if cause is None else {"cause": cause}),
            "stopped_at": stopped_at,
        }
        for ts, old, new, cause in steps
    ]


def service_rows(*steps: tuple[float, str, str], stopped_at: float | None = None) -> list[dict[str, Any]]:
    """Rows from ``(ts, service, to_status)`` steps, as the session query returns them."""
    return [
        {
            "ts": ts,
            "from_status": "running",
            "to_status": status,
            "details": json.dumps({"service": service, "error": "boom", "exception_type": "ValueError"}),
            "stopped_at": stopped_at,
        }
        for ts, service, status in steps
    ]


def outages(*steps: Step, stopped_at: float | None = None) -> list[tuple[Any, ...]]:
    rows = connection_rows(*STARTUP, *steps, stopped_at=stopped_at)
    return [(o.started_ts, o.ended_ts, o.duration_seconds, o.ending, o.cause) for o in pair_outages(rows, now=NOW)]


class TestOutagePairing:
    def test_a_drop_and_its_recovery_are_one_outage(self) -> None:
        assert outages(
            (10.0, "connected", "disconnected", None),
            (11.0, "disconnected", "connecting", None),
            (12.0, "connecting", "waiting_for_core", None),
            (25.0, "waiting_for_core", "connected", None),
        ) == [(10.0, 25.0, 15.0, "reconnected", None)]

    def test_cause_is_the_first_one_given(self) -> None:
        assert outages(
            (10.0, "connected", "connecting", "Home Assistant is restarting"),
            (20.0, "connecting", "connected", None),
        ) == [(10.0, 20.0, 10.0, "reconnected", "Home Assistant is restarting")]

    def test_still_down_runs_to_now(self) -> None:
        assert outages((10.0, "connected", "disconnected", None)) == [(10.0, None, NOW - 10.0, "still_down", None)]

    def test_the_disconnect_of_a_clean_stop_is_not_an_outage(self) -> None:
        assert outages((10.0, "connected", "disconnected", None), stopped_at=11.0) == []

    def test_stopping_while_retrying_ends_the_outage(self) -> None:
        assert outages(
            (10.0, "connected", "connecting", "refused"),
            stopped_at=40.0,
        ) == [(10.0, 40.0, 30.0, "hassette_stopped", "refused")]

    def test_never_having_connected_is_not_a_lost_connection(self) -> None:
        rows = connection_rows((1.0, "disconnected", "connecting", None))

        assert pair_outages(rows, now=NOW) == []

    @pytest.mark.parametrize(
        "steps",
        [
            # The row for the drop was never stored.
            [(12.0, "disconnected", "connecting", None), (20.0, "connecting", "connected", None)],
            # A row in the middle of the outage was never stored.
            [(10.0, "connected", "disconnected", None), (20.0, "connecting", "connected", None)],
        ],
        ids=["lost-drop", "lost-middle"],
    )
    def test_a_missing_row_leaves_the_length_unknown(self, steps: list[Step]) -> None:
        [outage] = pair_outages(connection_rows(*STARTUP, *steps), now=NOW)

        assert (outage.rows_missing, outage.duration_seconds, outage.ending) == (True, None, "reconnected")


def test_a_crashed_runs_end_never_precedes_what_it_cut_short() -> None:
    [failure] = pair_service_failures(service_rows((10.0, "Bus", "failed"), stopped_at=8.0), now=NOW)

    assert (failure.ended_ts, failure.duration_seconds) == (10.0, 0.0)
    assert outages((10.0, "connected", "connecting", "refused"), stopped_at=8.0) == [
        (10.0, 10.0, 0.0, "hassette_stopped", "refused")
    ]


class TestServicePairing:
    def test_failure_ends_when_the_service_runs_again(self) -> None:
        rows = service_rows((10.0, "Bus", "failed"), (11.0, "Bus", "crashed"), (15.0, "Bus", "running"))

        [failure] = pair_service_failures(rows, now=NOW)

        assert (failure.service, failure.started_ts, failure.duration_seconds) == ("Bus", 10.0, 5.0)
        assert (failure.ending, failure.status, failure.error) == ("recovered", "crashed", "boom")

    @pytest.mark.parametrize(
        ("stopped_at", "ending", "duration"), [(None, "still_down", NOW - 10.0), (30.0, "hassette_stopped", 20.0)]
    )
    def test_failure_that_never_recovers(self, stopped_at: float | None, ending: str, duration: float) -> None:
        [failure] = pair_service_failures(service_rows((10.0, "Bus", "failed"), stopped_at=stopped_at), now=NOW)

        assert (failure.ending, failure.duration_seconds) == (ending, duration)


async def insert_freeze(
    db_svc: DatabaseService, ts: float, *, tier: str = "watchdog", source_tier: str, app_key: str | None, reason: str
) -> None:
    cursor = await db_svc.db.execute(
        """INSERT INTO blocking_events (app_key, instance_name, tier, stall_duration_ms, detected_ts, source_tier,
                                        reason)
           VALUES (?, 'main', ?, 500.0, ?, ?, ?)""",
        (app_key, tier, ts, source_tier, reason),
    )
    await commit_returning_id(db_svc, cursor)


class TestQueries:
    async def test_freezes_name_the_app_only_when_it_caused_them(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, _ = db
        await insert_freeze(db_svc, 10.0, source_tier="app", app_key="porch", reason="attributed")
        await insert_freeze(db_svc, 20.0, source_tier="framework", app_key="porch", reason="displaced")
        await insert_freeze(db_svc, 30.0, tier="monkeypatch", source_tier="app", app_key="porch", reason="attributed")
        await insert_freeze(db_svc, 99.0, source_tier="app", app_key="porch", reason="attributed")

        freezes, total = await query_service.get_freezes(since=0.0, until=50.0)

        assert total == 2
        assert [(f.ts, f.app_key, f.reason, f.duration_seconds) for f in freezes] == [
            (20.0, None, "displaced", 0.5),
            (10.0, "porch", None, 0.5),
        ]

    async def test_outage_that_started_before_the_range_is_listed(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, session_id = db
        for ts, old, new in [(10.0, "connected", "disconnected"), (90.0, "disconnected", "connected")]:
            cursor = await db_svc.db.execute(
                """INSERT INTO lifecycle_events (session_id, kind, from_status, to_status, details, ts)
                   VALUES (?, 'connection', ?, ?, '{}', ?)""",
                (session_id, old, new, ts),
            )
            await commit_returning_id(db_svc, cursor)
        await db_svc.db.execute("UPDATE sessions SET started_at = 1.0")
        await db_svc.db.commit()

        assert [o.started_ts for o in await query_service.get_connection_outages(since=50.0, until=None)] == [10.0]
        assert await query_service.get_connection_outages(since=95.0, until=None) == []

    async def test_rows_after_a_crashed_runs_last_heartbeat_are_still_in_range(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, session_id = db
        cursor = await db_svc.db.execute(
            """INSERT INTO lifecycle_events (session_id, kind, from_status, to_status, details, ts)
               VALUES (?, 'service', 'running', 'failed', '{"service": "Bus"}', 90.0)""",
            (session_id,),
        )
        await commit_returning_id(db_svc, cursor)
        await db_svc.db.execute("UPDATE sessions SET started_at = 1.0, stopped_at = 80.0, status = 'unknown'")
        await db_svc.db.commit()

        [failure] = await query_service.get_service_failures(since=85.0, until=None)

        assert (failure.started_ts, failure.ended_ts) == (90.0, 90.0)
