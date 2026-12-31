"""The app grid's per-app queries: newest run, last action, refused calls, and the last error's handler. Also the
app page's last run per handler.
"""

from typing import Any

import pytest

from hassette.bus.bus import WAIT_FOR_HANDLER_METHOD
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.schemas.query_constants import APP_RUN_CALL_LIMIT

from .helpers import (
    BASE_TS,
    DbFixture,
    insert_call,
    insert_execution,
    insert_invocation,
    insert_job,
    insert_listener,
    insert_tiered_listeners,
    set_listener_removed_at,
)

APP = "porch"
REFUSED_OUTCOMES = ("rejected", "connection_lost", "unresolved", "not_sent")


async def insert_run(db: DbFixture, listener_id: int, execution_id: str, *, at: float, status: str = "success") -> None:
    """Insert a handler run that started ``at`` seconds after ``BASE_TS``."""
    db_svc, session_id = db
    await insert_invocation(
        db_svc, listener_id, session_id, status=status, execution_start_ts=BASE_TS + at, execution_id=execution_id
    )


def run_ids(results: dict[str, Any]) -> dict[str, str]:
    return {app_key: result.run.execution.execution_id for app_key, result in results.items()}


class TestNewestRun:
    async def test_picks_the_latest_start_across_handlers_and_jobs(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, session_id = db
        listener_id = await insert_listener(db_svc, app_key=APP, name="on_dusk")
        job_id = await insert_job(db_svc, app_key=APP, instance_name="back", job_name="sweep", trigger_detail="60s")
        await insert_run(db, listener_id, "handler-run", at=1)
        await insert_execution(db_svc, job_id, session_id, execution_start_ts=BASE_TS + 2, execution_id="job-run")

        run = (await query_service.get_per_app_newest_runs())[APP].run

        assert run is not None
        assert run.execution.execution_id == "job-run"
        assert run.handler.model_dump() == {
            "kind": "job",
            "id": job_id,
            "name": "sweep",
            "handler_method": "run_job",
            "instance_name": "back",
        }
        assert (run.trigger_type, run.trigger_label, run.trigger_detail) == ("interval", "", "60s")
        assert (run.calls, run.call_count) == ([], 0)

    async def test_a_handler_run_has_no_job_trigger(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        listener_id = await insert_listener(db[0], app_key=APP, name="on_dusk")
        await insert_run(db, listener_id, "run", at=1)

        run = (await query_service.get_per_app_newest_runs())[APP].run

        assert run is not None
        assert (run.handler.kind, run.handler.name) == ("handler", "on_dusk")
        assert (run.trigger_type, run.trigger_label) == (None, None)
        assert run.execution.trigger is not None

    async def test_skipped_runs_never_count(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "ran", at=1, status="cancelled")
        await insert_run(db, listener_id, "skipped", at=2, status="skipped")

        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "ran"}

    async def test_a_removed_handler_still_counts(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "run", at=1)
        await set_listener_removed_at(db[0], listener_id, BASE_TS + 5)

        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "run"}

    async def test_a_finished_wait_is_not_a_run_of_the_app(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """``bus.wait_for`` catches its event with a listener of its own, whose run starts after the waiting one."""
        waiting = await insert_listener(db[0], app_key=APP, name="announce")
        wait = await insert_listener(
            db[0], app_key=APP, name="named_by_the_author", handler_method=WAIT_FOR_HANDLER_METHOD
        )
        await insert_run(db, waiting, "announce-run", at=1)
        await insert_run(db, wait, "wait-run", at=2)

        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "announce-run"}

    async def test_a_wait_whose_filter_raised_counts(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        """It's the author's ``where=`` that broke, and both runs must agree that it happened."""
        waiting = await insert_listener(db[0], app_key=APP, name="announce")
        wait = await insert_listener(db[0], app_key=APP, name="wait", handler_method=WAIT_FOR_HANDLER_METHOD)
        await insert_run(db, waiting, "announce-run", at=1)
        await insert_run(db, wait, "broken-wait", at=2, status="error")
        await insert_run(db, wait, "finished-wait", at=3)

        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "broken-wait"}
        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "broken-wait"}

    async def test_framework_runs_are_left_out(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        db_svc, session_id = db
        app_listener, framework_listener = await insert_tiered_listeners(db_svc, app_key=APP)
        await insert_run(db, app_listener, "app-run", at=1)
        await insert_invocation(
            db_svc,
            framework_listener,
            session_id,
            status="error",
            execution_start_ts=BASE_TS + 2,
            source_tier="framework",
            execution_id="framework-run",
        )

        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "app-run"}
        assert await query_service.get_per_app_last_actions() == {}


class TestLastAction:
    async def test_prefers_an_older_run_that_called_over_a_newer_idle_one(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "acted", at=1)
        await insert_run(db, listener_id, "idle", at=9)
        await insert_call(db[0], "w1", execution_id="acted", at=1.5)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "acted"}
        assert run_ids(await query_service.get_per_app_newest_runs()) == {APP: "idle"}

    async def test_an_idle_app_is_absent(self, query_service: TelemetryQueryService, db: DbFixture) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "idle", at=1)

        assert await query_service.get_per_app_last_actions() == {}

    async def test_overlapping_runs_compare_by_start_not_by_call(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """A long run's late call is the app's newest call, but a later-started run is its last action."""
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "long", at=1)
        await insert_run(db, listener_id, "later", at=5)
        await insert_call(db[0], "w1", execution_id="later", at=6)
        await insert_call(db[0], "w2", execution_id="long", at=20)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "later"}

    @pytest.mark.parametrize("status", ["error", "timed_out"])
    async def test_a_failure_without_a_call_counts(
        self, query_service: TelemetryQueryService, db: DbFixture, status: str
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "acted", at=1)
        await insert_call(db[0], "w1", execution_id="acted", at=1)
        await insert_run(db, listener_id, "failed", at=2, status=status)

        run = (await query_service.get_per_app_last_actions())[APP].run

        assert run is not None
        assert (run.execution.execution_id, run.call_count) == ("failed", 0)

    @pytest.mark.parametrize("outcome", [*REFUSED_OUTCOMES, "pending"])
    async def test_a_call_counts_whatever_its_outcome(
        self, query_service: TelemetryQueryService, db: DbFixture, outcome: str
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "acted", at=1)
        await insert_call(db[0], "w1", execution_id="acted", at=1, outcome=outcome)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "acted"}

    async def test_a_cancelled_run_that_called_counts(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "cancelled", at=1, status="cancelled")
        await insert_call(db[0], "w1", execution_id="cancelled", at=1)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "cancelled"}

    async def test_calls_with_no_recorded_run_are_stepped_over(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """Newer calls made outside a run, or by one still going, don't hide the last recorded action."""
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "acted", at=1)
        await insert_call(db[0], "w1", execution_id="acted", at=1)
        await insert_call(db[0], "w2", execution_id=None, at=8)
        await insert_call(db[0], "w3", execution_id="still-going", at=9)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "acted"}

    async def test_another_apps_run_is_never_reported(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """A run that calls through this app's ``Api`` belongs to the app whose handler ran."""
        own = await insert_listener(db[0], app_key=APP)
        other = await insert_listener(db[0], app_key="caller")
        await insert_run(db, own, "own", at=1)
        await insert_call(db[0], "w1", execution_id="own", at=1)
        await insert_run(db, other, "borrowed", at=5)
        await insert_call(db[0], "w2", execution_id="borrowed", at=5)

        assert run_ids(await query_service.get_per_app_last_actions()) == {APP: "own"}

    async def test_calls_are_oldest_first_and_capped_with_the_full_count(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP)
        await insert_run(db, listener_id, "busy", at=0)
        made = APP_RUN_CALL_LIMIT + 2
        for i in reversed(range(made)):
            await insert_call(db[0], f"w{i}", execution_id="busy", at=float(i))

        run = (await query_service.get_per_app_last_actions())[APP].run

        assert run is not None
        assert [call.write_id for call in run.calls] == [f"w{i}" for i in range(APP_RUN_CALL_LIMIT)]
        assert run.call_count == made
        assert run.calls[0].target == {"entity_id": ["light.porch"]}

    async def test_each_app_gets_its_own_run_and_calls(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        for app_key in ("app_a", "app_b"):
            listener_id = await insert_listener(db[0], app_key=app_key)
            await insert_run(db, listener_id, f"{app_key}-run", at=1)
            await insert_call(db[0], f"{app_key}-call", execution_id=f"{app_key}-run", at=1, app_key=app_key)

        results = await query_service.get_per_app_last_actions()

        assert {k: [c.write_id for c in r.run.calls] for k, r in results.items() if r.run is not None} == {
            "app_a": ["app_a-call"],
            "app_b": ["app_b-call"],
        }

    async def test_each_instance_gets_its_own_run_and_calls(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """The app's own run is the latest of them, and a quiet instance isn't hidden behind a busy one."""
        for name, at in (("front", 1), ("back", 9)):
            listener_id = await insert_listener(db[0], app_key=APP, instance_name=name)
            await insert_run(db, listener_id, f"{name}-acted", at=at)
            await insert_run(db, listener_id, f"{name}-idle", at=at + 20)
            await insert_call(db[0], f"{name}-call", execution_id=f"{name}-acted", at=at, instance_name=name)

        actions = (await query_service.get_per_app_last_actions())[APP]
        newest = (await query_service.get_per_app_newest_runs())[APP]

        assert actions.run is not None
        assert actions.run.execution.execution_id == "back-acted"
        assert [(r.execution.execution_id, r.handler.instance_name) for r in actions.other_instances] == [
            ("front-acted", "front")
        ]
        assert [call.write_id for call in actions.other_instances[0].calls] == ["front-call"]
        assert newest.run is not None
        assert newest.run.execution.execution_id == "back-idle"
        assert [r.execution.execution_id for r in newest.other_instances] == ["front-idle"]


class TestRefusedCalls:
    async def test_counts_every_refused_outcome_and_no_other(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        for i, outcome in enumerate([*REFUSED_OUTCOMES, "success", "pending"]):
            await insert_call(db[0], outcome, execution_id=None, at=float(i), outcome=outcome)

        refused = (await query_service.get_per_app_refused_calls(since=None))[APP]

        assert refused.count == len(REFUSED_OUTCOMES)
        assert refused.latest is not None
        assert refused.latest.call.write_id == "not_sent"

    async def test_names_the_latest_calls_handler_and_every_affected_instance(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        listener_id = await insert_listener(db[0], app_key=APP, instance_name="back", name="water_if_dry")
        await insert_run(db, listener_id, "run", at=5)
        await insert_call(db[0], "w1", execution_id=None, at=1, outcome="rejected", instance_name="front")
        await insert_call(db[0], "w2", execution_id=None, at=2, outcome="rejected", instance_name="back")
        await insert_call(db[0], "w3", execution_id="run", at=5, outcome="rejected", instance_name="back")

        refused = (await query_service.get_per_app_refused_calls(since=None))[APP]

        assert (refused.count, refused.instances) == (3, ["back", "front"])
        assert refused.latest is not None
        assert refused.latest.call.write_id == "w3"
        assert refused.latest.handler is not None
        assert (refused.latest.handler.kind, refused.latest.handler.id) == ("handler", listener_id)
        assert (refused.latest.handler.name, refused.latest.handler.instance_name) == ("water_if_dry", "back")
        assert refused.latest.count == 2
        assert [(entry.call.write_id, entry.count) for entry in refused.other_instances] == [("w1", 1)]

    @pytest.mark.parametrize("execution_id", [None, "still-going"])
    async def test_a_call_with_no_recorded_run_counts_with_no_handler(
        self, query_service: TelemetryQueryService, db: DbFixture, execution_id: str | None
    ) -> None:
        await insert_call(db[0], "w1", execution_id=execution_id, at=1, outcome="rejected")

        refused = (await query_service.get_per_app_refused_calls(since=None))[APP]

        assert refused.count == 1
        assert refused.latest is not None
        assert refused.latest.handler is None
        assert refused.latest.call.execution_id == execution_id

    async def test_another_apps_handler_is_never_named(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """A run that calls through this app's ``Api`` is another app's, so its handler isn't one of this app's."""
        other = await insert_listener(db[0], app_key="caller")
        await insert_run(db, other, "borrowed", at=1)
        await insert_call(db[0], "w1", execution_id="borrowed", at=1, outcome="rejected")

        results = await query_service.get_per_app_refused_calls(since=None)

        assert set(results) == {APP}
        latest = results[APP].latest
        assert latest is not None
        assert latest.handler is None

    async def test_since_bounds_the_count_and_the_instances(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        await insert_call(db[0], "old", execution_id=None, at=1, outcome="rejected", instance_name="front")
        await insert_call(db[0], "new", execution_id=None, at=9, outcome="rejected", instance_name="back")

        refused = (await query_service.get_per_app_refused_calls(since=BASE_TS + 5))[APP]

        assert (refused.count, refused.instances) == (1, ["back"])
        assert await query_service.get_per_app_refused_calls(since=BASE_TS + 10) == {}


class TestLastErrorSource:
    async def test_names_the_failing_handler_and_every_failing_instance(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        db_svc, session_id = db
        front = await insert_listener(db_svc, app_key=APP, instance_name="front", name="on_door")
        healthy = await insert_listener(db_svc, app_key=APP, instance_name="side", name="on_door")
        job_id = await insert_job(db_svc, app_key=APP, instance_name="back", job_name="sweep")
        await insert_run(db, front, "older", at=1, status="error")
        await insert_run(db, healthy, "fine", at=9)
        await insert_execution(db_svc, job_id, session_id, status="timed_out", execution_start_ts=BASE_TS + 2)

        result = (await query_service.get_per_app_last_errors())[APP]

        assert result.failed_instances == ["back", "front"]
        assert result.error is not None
        assert result.error.ts == pytest.approx(BASE_TS + 2)
        assert result.error.handler is not None
        assert (result.error.handler.kind, result.error.handler.id) == ("job", job_id)
        assert (result.error.handler.name, result.error.handler.instance_name) == ("sweep", "back")
        assert result.error.failure_count == 1

    async def test_keeps_each_failing_instances_latest_error_and_count(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        front = await insert_listener(db[0], app_key=APP, instance_name="front", name="on_door")
        back = await insert_listener(db[0], app_key=APP, instance_name="back", name="on_window")
        for i in range(3):
            await insert_run(db, front, f"front-{i}", at=i, status="error")
        await insert_run(db, back, "back", at=9, status="error")

        result = (await query_service.get_per_app_last_errors())[APP]

        assert result.error is not None
        assert result.error.handler is not None
        assert (result.error.handler.instance_name, result.error.failure_count) == ("back", 1)
        (other,) = result.other_instances
        assert other.handler is not None
        assert (other.handler.instance_name, other.failure_count) == ("front", 3)
        assert other.ts == pytest.approx(BASE_TS + 2)

    async def test_since_leaves_out_instances_that_failed_earlier(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        for name, at in (("front", 1), ("back", 9)):
            listener_id = await insert_listener(db[0], app_key=APP, instance_name=name)
            await insert_run(db, listener_id, name, at=at, status="error")

        result = (await query_service.get_per_app_last_errors(since=BASE_TS + 5))[APP]

        assert result.failed_instances == ["back"]


class TestLastRuns:
    async def test_one_per_method_and_instance_newest_first(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """Two listeners sharing a method are one handler; the same method on another instance is another."""
        db_svc, session_id = db
        lamp = await insert_listener(db_svc, app_key=APP, name="lamp", handler_method="Porch.on_light")
        fan = await insert_listener(db_svc, app_key=APP, name="fan", handler_method="Porch.on_light")
        back = await insert_listener(
            db_svc, app_key=APP, instance_name="back", name="lamp", handler_method="Porch.on_light"
        )
        job = await insert_job(db_svc, app_key=APP, handler_method="Porch.sweep")
        other = await insert_listener(db_svc, app_key="garage")
        await insert_run(db, lamp, "lamp-new", at=3)
        await insert_run(db, fan, "fan-old", at=2)
        await insert_run(db, fan, "fan-skipped", at=9, status="skipped")
        await insert_run(db, back, "back", at=4)
        await insert_run(db, other, "garage", at=5)
        await insert_execution(db_svc, job, session_id, execution_start_ts=BASE_TS + 1, execution_id="sweep")
        await insert_call(db_svc, "lamp-call", app_key=APP, execution_id="lamp-new", at=3)

        async def ids(**filters: Any) -> list[str | None]:
            wanted = {"instance_name": None, "since": None, **filters}
            return [run.execution.execution_id for run in await query_service.get_last_runs(APP, **wanted)]

        assert await ids() == ["back", "lamp-new", "sweep"]
        assert await ids(instance_name="back") == ["back"]
        assert await ids(since=BASE_TS + 2) == ["back", "lamp-new"]
        runs = await query_service.get_last_runs(APP, instance_name=None, since=None)
        assert [run.call_count for run in runs] == [0, 1, 0]
