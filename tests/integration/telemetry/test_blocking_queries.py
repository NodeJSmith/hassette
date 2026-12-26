"""Integration tests for blocking-event read queries against a real migrated database."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from hassette_wire import BlockingFindingsResponse, StackFrame

from hassette.config import BlockingIODetectionConfig
from hassette.config.classes import AppManifest
from hassette.core.database.service import DatabaseService
from hassette.core.database.telemetry import blocking_queries
from hassette.core.database.telemetry.query_service import TelemetryQueryService
from hassette.core.database.telemetry.repository import TelemetryRepository
from hassette.schemas.log_models import BlockingEvent

from .helpers import DbFixture, insert_execution, insert_invocation, insert_job, insert_listener

APP_DIR = "/srv/apps"
CALL_SITE = StackFrame(filename=f"{APP_DIR}/helper.py", lineno=98, function="fetch", module="helper")
HANDLER = StackFrame(filename=f"{APP_DIR}/my_app.py", lineno=10, function="on_event", module="my_app")
OTHER_SITE = StackFrame(filename=f"{APP_DIR}/other.py", lineno=7, function="load", module="other")


@pytest.fixture(autouse=True)
def configured_app(db_hassette: MagicMock) -> None:
    """Configure ``my_app`` under APP_DIR so frames there classify as its app code."""
    db_hassette.config.apps.manifests = {
        "my_app": AppManifest.model_validate(
            {
                "app_key": "my_app",
                "filename": "my_app.py",
                "class_name": "MyApp",
                "app_dir": APP_DIR,
                "full_path": f"{APP_DIR}/my_app.py",
                "app_config": {"instance_name": "my_app"},
            }
        )
    }


@pytest.fixture(autouse=True)
def report_every_stall(db_hassette: MagicMock) -> None:
    """Disable the Tier 1 recurrence gate so single-event fixtures stay findings; gate tests set their own."""
    db_hassette.config.blocking_io.min_events = 1


@pytest.fixture
def db_svc(db: DbFixture) -> DatabaseService:
    """The ``DatabaseService`` half of ``db``, for tests that don't need the session id."""
    return db[0]


async def instance_zero_findings(query_service: TelemetryQueryService) -> BlockingFindingsResponse:
    """``my_app`` instance 0's findings over all time."""
    return await query_service.get_blocking_findings(app_key="my_app", instance_name="instance_0", since=None)


async def insert_event(db_svc: DatabaseService, **overrides: Any) -> None:
    fields: dict[str, Any] = {
        "session_id": None,
        "app_key": "my_app",
        "instance_name": None,
        "execution_id": None,
        "tier": "watchdog",
        "primitive": None,
        "source_location": None,
        "stall_duration_ms": 200.0,
        "detected_ts": 1000.0,
        "source_tier": "app",
        "reason": "attributed",
        "frames": [CALL_SITE, HANDLER],
    }
    fields.update(overrides)
    if "instance_name" not in overrides and fields["app_key"] is not None:
        fields["instance_name"] = "instance_0"
    if fields["app_key"] is None:
        fields["source_tier"] = "framework"
    await TelemetryRepository(db_svc).insert_blocking_event(BlockingEvent(**fields))


async def tag_execution(db_svc: DatabaseService, execution_row_id: int, execution_id: str) -> None:
    await db_svc.db.execute("UPDATE executions SET execution_id = ? WHERE id = ?", (execution_id, execution_row_id))
    await db_svc.db.commit()


class TestBlockingFindings:
    async def test_groups_by_call_site_and_names_the_handlers(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """Rows from a listener and a job at one call site → one finding naming both, via execution_id."""
        db_svc, session_id = db
        listener_id = await insert_listener(db_svc, app_key="my_app", name="kitchen", handler_method="on_event")
        job_id = await insert_job(db_svc, app_key="my_app", job_name="nightly", handler_method="run_job")
        await tag_execution(db_svc, await insert_invocation(db_svc, listener_id, session_id), "exec-l")
        await tag_execution(db_svc, await insert_execution(db_svc, job_id, session_id), "exec-j")
        await insert_event(db_svc, execution_id="exec-l", detected_ts=2000.0, stall_duration_ms=500.0)
        await insert_event(db_svc, execution_id="exec-j", detected_ts=1000.0)

        result = await instance_zero_findings(query_service)

        [finding] = result.findings
        assert not result.truncated
        assert finding.call_site is not None
        assert (finding.call_site.display_path, finding.call_site.lineno) == ("helper.py", 98)
        assert [(h.kind, h.id, h.name, h.handler_method) for h in finding.handlers] == [
            ("listener", listener_id, "kitchen", "on_event"),
            ("job", job_id, "nightly", "run_job"),
        ]
        assert finding.event_count == 2
        assert finding.max_stall_ms == pytest.approx(500.0)
        assert finding.latest_stack == [CALL_SITE, HANDLER]

    async def test_filters_by_app_instance_and_window(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, detected_ts=2000.0)
        await insert_event(db_svc, detected_ts=500.0)  # before the window
        await insert_event(db_svc, instance_name="instance_1", detected_ts=2000.0)
        await insert_event(db_svc, app_key="other_app", detected_ts=2000.0)

        result = await query_service.get_blocking_findings(app_key="my_app", instance_name="instance_0", since=1000.0)

        assert [(f.app_key, f.event_count) for f in result.findings] == [("my_app", 1)]

    async def test_every_instance_merges_one_call_site_and_names_the_instances(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """The multi-instance parent overview: one finding per call site, listing each instance it came from."""
        db_svc, session_id = db
        listener_id = await insert_listener(db_svc, app_key="my_app", name="refresh", handler_method="refresh")
        await tag_execution(db_svc, await insert_invocation(db_svc, listener_id, session_id), "exec-1")
        await insert_event(db_svc, instance_name="office", execution_id="exec-1", detected_ts=2000.0)
        await insert_event(db_svc, instance_name="bedroom", detected_ts=1000.0)

        merged = await query_service.get_blocking_findings(app_key="my_app", instance_name=None, since=None)
        one = await query_service.get_blocking_findings(app_key="my_app", instance_name="bedroom", since=None)

        [finding] = merged.findings
        assert finding.event_count == 2
        assert [i.name for i in finding.instances] == ["bedroom", "office"]
        assert [(h.id, h.instance_name) for h in finding.handlers] == [(listener_id, "office")]
        assert [(f.event_count, [i.name for i in f.instances]) for f in one.findings] == [(1, ["bedroom"])]

    async def test_instance_refs_follow_the_name_across_a_reorder(
        self, query_service: TelemetryQueryService, db: DbFixture
    ) -> None:
        """Rows sharing a name are one instance, whichever config position they were stored under."""
        db_svc, _ = db
        await insert_event(db_svc, instance_name="office", detected_ts=2000.0)
        await insert_event(db_svc, instance_name="office", detected_ts=1000.0)
        await insert_event(db_svc, instance_name="bedroom", detected_ts=500.0)

        [finding] = (
            await query_service.get_blocking_findings(app_key="my_app", instance_name=None, since=None)
        ).findings

        assert {i.name for i in finding.instances} == {"bedroom", "office"}

    async def test_rows_stored_without_a_name_merge_into_one_ref_sorted_last(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, instance_name="office", detected_ts=3000.0)
        await insert_event(db_svc, instance_name=None, detected_ts=2000.0)
        await insert_event(db_svc, instance_name=None, detected_ts=1000.0)

        [finding] = (
            await query_service.get_blocking_findings(app_key="my_app", instance_name=None, since=None)
        ).findings

        assert [i.name for i in finding.instances] == ["office", None]

    async def test_all_apps_query_spans_apps_and_instances(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc)
        await insert_event(db_svc, instance_name="instance_1")
        await insert_event(db_svc, app_key="other_app")

        result = await query_service.get_blocking_findings(app_key=None, instance_name=None, since=None)

        assert sorted((f.app_key, f.event_count) for f in result.findings) == [("my_app", 2), ("other_app", 1)]

    async def test_unattributed_rows_are_never_credited_to_an_app(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        """A displaced row stays off the app's findings even when its stack holds the app's code."""
        await insert_event(db_svc, app_key=None, reason="displaced")

        result = await query_service.get_blocking_findings(app_key=None, instance_name=None, since=None)

        assert result.findings == []

    async def test_chronic_call_site_does_not_hide_older_ones(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The cap bounds call sites, not events: many recent events at one site keep older sites listed."""
        monkeypatch.setattr(blocking_queries, "BLOCKING_FINDING_LIMIT", 2)
        for ts in (2000.0, 3000.0, 4000.0):
            await insert_event(db_svc, detected_ts=ts, stall_duration_ms=ts / 10)
        await insert_event(db_svc, frames=[OTHER_SITE, HANDLER], detected_ts=1000.0)

        result = await instance_zero_findings(query_service)

        assert not result.truncated
        assert [(f.call_site.lineno if f.call_site else None, f.event_count) for f in result.findings] == [
            (98, 3),
            (7, 1),
        ]
        newest = result.findings[0]
        assert (newest.last_seen_ts, newest.max_stall_ms, newest.avg_stall_ms) == (4000.0, 400.0, 300.0)

    async def test_call_site_spread_over_many_stacks_keeps_complete_aggregates(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The cap counts merged call sites, so a site whose stacks outnumber it is neither cut nor truncated."""
        monkeypatch.setattr(blocking_queries, "BLOCKING_FINDING_LIMIT", 2)
        for i in range(4):
            library_frame = StackFrame(filename="/lib/http.py", lineno=i + 1, function="send", module="http")
            await insert_event(
                db_svc,
                frames=[library_frame, CALL_SITE, HANDLER],
                detected_ts=1000.0 + i,
                stall_duration_ms=100.0 * (i + 1),
            )

        result = await instance_zero_findings(query_service)

        assert not result.truncated
        [finding] = result.findings
        assert (finding.event_count, finding.max_stall_ms, finding.avg_stall_ms) == (4, 400.0, 250.0)

    async def test_truncates_at_the_finding_cap_dropping_the_oldest(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(blocking_queries, "BLOCKING_FINDING_LIMIT", 1)
        await insert_event(db_svc, detected_ts=2000.0)
        await insert_event(db_svc, frames=[OTHER_SITE, HANDLER], detected_ts=1000.0)

        result = await instance_zero_findings(query_service)

        assert result.truncated
        [finding] = result.findings
        assert finding.last_seen_ts == 2000.0


class TestRecurrenceGate:
    @pytest.fixture(autouse=True)
    def default_minimum(self, db_hassette: MagicMock) -> None:
        db_hassette.config.blocking_io.min_events = BlockingIODetectionConfig().min_events

    async def test_hides_a_one_off_lag_finding_until_it_recurs(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, tier="monkeypatch", primitive="time.sleep", stall_duration_ms=None)
        await insert_event(db_svc, detected_ts=2000.0)
        assert [f.tier for f in (await instance_zero_findings(query_service)).findings] == ["monkeypatch"]

        await insert_event(db_svc, detected_ts=3000.0)

        result = await instance_zero_findings(query_service)
        assert [(f.tier, f.event_count) for f in result.findings] == [("watchdog", 2), ("monkeypatch", 1)]

    async def test_cap_and_truncated_count_only_findings_past_the_gate(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Gated-out one-off stalls neither take a cap slot nor mark the response truncated."""
        monkeypatch.setattr(blocking_queries, "BLOCKING_FINDING_LIMIT", 1)
        await insert_event(db_svc, frames=[OTHER_SITE, HANDLER], detected_ts=3000.0)
        for ts in (1000.0, 2000.0):
            await insert_event(db_svc, detected_ts=ts)

        result = await instance_zero_findings(query_service)

        assert not result.truncated
        [finding] = result.findings
        assert (finding.call_site.lineno if finding.call_site else None, finding.event_count) == (98, 2)

    async def test_unattributed_stalls_are_never_gated(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, app_key=None, reason="displaced")

        result = await query_service.get_unattributed_blocking(since=None)

        assert (result.total_count, len(result.recent)) == (1, 1)


class TestUnattributedBlocking:
    async def test_summarizes_only_unattributed_rows(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, app_key=None, reason="displaced", stall_duration_ms=5000.0)
        await insert_event(db_svc, app_key=None, reason="framework", frames=None)
        await insert_event(db_svc)  # attributed: not part of the diagnostics view

        result = await query_service.get_unattributed_blocking(since=None)

        assert (result.total_count, result.displaced_count, result.framework_count) == (2, 1, 1)
        assert result.max_stall_ms == pytest.approx(5000.0)
        app_frames = [s.app_frame.display_path if s.app_frame else None for s in result.recent]
        assert sorted(app_frames, key=str) == [None, "helper.py"]

    async def test_counts_are_exact_beyond_the_recent_list(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(blocking_queries, "RECENT_UNATTRIBUTED_LIMIT", 2)
        for ts, stall in ((1000.0, 9000.0), (2000.0, 100.0), (3000.0, 200.0)):
            await insert_event(db_svc, app_key=None, reason="framework", detected_ts=ts, stall_duration_ms=stall)

        result = await query_service.get_unattributed_blocking(since=None)

        assert (result.total_count, result.framework_count) == (3, 3)
        assert result.max_stall_ms == pytest.approx(9000.0)
        assert [s.detected_ts for s in result.recent] == [3000.0, 2000.0]


class TestBlockingEventCounts:
    async def test_counts_attributed_rows_per_app_in_window(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService
    ) -> None:
        await insert_event(db_svc, detected_ts=2000.0)
        await insert_event(db_svc, detected_ts=2000.0, instance_name="instance_1")
        await insert_event(db_svc, detected_ts=500.0)
        await insert_event(db_svc, app_key=None, reason="displaced", detected_ts=2000.0)

        assert await query_service.get_blocking_event_counts(since=1000.0) == {"my_app": 2}
        assert await query_service.get_blocking_event_counts(since=None) == {"my_app": 3}

    async def test_counts_only_events_in_findings_past_the_recurrence_gate(
        self, query_service: TelemetryQueryService, db_svc: DatabaseService, db_hassette: MagicMock
    ) -> None:
        """The badge sums event_count over the same gated findings the overview lists."""
        db_hassette.config.blocking_io.min_events = BlockingIODetectionConfig().min_events
        await insert_event(db_svc)  # one-off Tier 1 stall: below the gate
        await insert_event(db_svc, app_key="tier2_app", tier="monkeypatch", primitive="time.sleep")

        assert await query_service.get_blocking_event_counts(since=None) == {"tier2_app": 1}

        await insert_event(db_svc, detected_ts=2000.0)  # the stall recurs at the same call site
        await insert_event(db_svc, frames=[OTHER_SITE, HANDLER])  # a different one-off: still hidden
        await insert_event(db_svc, tier="monkeypatch", primitive="time.sleep")  # Tier 2 always counts

        assert await query_service.get_blocking_event_counts(since=None) == {"my_app": 3, "tier2_app": 1}
