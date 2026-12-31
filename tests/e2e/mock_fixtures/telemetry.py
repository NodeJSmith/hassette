"""Listener, job, execution, and summary telemetry builders for e2e mock data.

Each ``build_*`` is paired with its ``wire_*`` counterpart immediately below it, so seeding
one telemetry surface end-to-end (build the data, then wire it onto the mock query service)
reads top-to-bottom without jumping across the file.
"""

from collections.abc import Callable, Mapping
from typing import TypeVar
from unittest.mock import AsyncMock

from hassette_wire import AppRun, Execution, ExecutionStatus, HandlerRef, JobSummary, ScheduleStatus, TimelineRun

from hassette.schemas.listener_models import ListenerSummaryRow
from hassette.schemas.summary_models import AppHealthAggregates, AppHealthSummary
from hassette.schemas.timeline_filters import TimelineFilters
from tests.e2e.mock_fixtures.constants import (
    APP_KEY_BROKEN_APP,
    APP_KEY_MY_APP,
    APP_KEY_NOSOURCE_APP,
    MANUAL_JOB_ID,
    TS_BASE,
    TS_OLDER,
    TS_OLDEST,
    TS_RECENT,
)
from tests.e2e.mock_fixtures.manifests import MY_APP_INSTANCE_NAME

T = TypeVar("T")


def by_app_key_or_all(items_by_app: Mapping[str, list[T]]) -> Callable[..., list[T]]:
    """Build a side effect that filters per-app telemetry rows by ``app_key``.

    Mirrors what the real query services do: no ``app_key`` means every app's rows, a known
    ``app_key`` means only that app's, and an unknown one means an empty list.
    """
    all_items = [item for items in items_by_app.values() for item in items]

    def side_effect(app_key: str | None = None, **_) -> list[T]:
        if app_key is None:
            return all_items
        return items_by_app.get(app_key, [])

    return side_effect


def build_listener_telemetry() -> dict[str, list[ListenerSummaryRow]]:
    """Build per-app listener summaries for e2e tests."""
    telemetry_listeners_my_app = [
        ListenerSummaryRow(
            listener_id=1,
            handler_method="on_light_change",
            topic="state_changed.light.kitchen",
            app_key=APP_KEY_MY_APP,
            instance_name=MY_APP_INSTANCE_NAME,
            debounce=0.5,
            throttle=None,
            once=0,
            predicate_description="EntityMatches(entity_id='light.kitchen')",
            human_description=None,
            source_location="my_app.py:15",
            registration_source="on_initialize",
            total_invocations=10,
            successful=8,
            failed=1,
            timed_out=1,
            di_failures=0,
            cancelled=0,
            total_duration_ms=20.0,
            avg_duration_ms=2.0,
            min_duration_ms=1.0,
            max_duration_ms=5.0,
            last_invoked_at=TS_BASE,
            last_error_type="ValueError",
            last_error_message="Bad state value",
        ),
        ListenerSummaryRow(
            listener_id=2,
            handler_method="on_temp_update",
            topic="state_changed.sensor.temperature",
            app_key=APP_KEY_MY_APP,
            instance_name=MY_APP_INSTANCE_NAME,
            debounce=None,
            throttle=1.0,
            once=0,
            predicate_description="EntityMatches(entity_id='sensor.temperature')",
            human_description="React to temperature sensor changes above threshold",
            source_location="my_app.py:22",
            registration_source="on_initialize",
            total_invocations=20,
            successful=20,
            failed=0,
            di_failures=0,
            cancelled=0,
            total_duration_ms=40.0,
            avg_duration_ms=2.0,
            min_duration_ms=1.0,
            max_duration_ms=5.0,
            last_invoked_at=TS_RECENT,
            last_error_type=None,
            last_error_message=None,
        ),
    ]
    # broken_app listeners — registered before the app failed during init.
    telemetry_listeners_broken_app = [
        ListenerSummaryRow(
            listener_id=3,
            handler_method="on_door_open",
            topic="state_changed.binary_sensor.door",
            app_key=APP_KEY_BROKEN_APP,
            instance_name="brokenapp_0",
            debounce=None,
            throttle=None,
            once=0,
            predicate_description="EntityMatches(entity_id='binary_sensor.door')",
            human_description="Lock door after 5 minutes of being open",
            source_location="broken_app.py:8",
            registration_source="on_initialize",
            total_invocations=3,
            successful=1,
            failed=2,
            di_failures=0,
            cancelled=0,
            total_duration_ms=15.0,
            avg_duration_ms=5.0,
            min_duration_ms=2.0,
            max_duration_ms=10.0,
            last_invoked_at=TS_OLDER,
            last_error_type="RuntimeError",
            last_error_message="Lock service timed out",
        ),
    ]
    # nosource_app listeners — empty source fields for testing hidden source display.
    telemetry_listeners_nosource_app = [
        ListenerSummaryRow(
            listener_id=100,
            handler_method="on_event",
            topic="state_changed.switch.fan",
            app_key=APP_KEY_NOSOURCE_APP,
            instance_name="nosourceapp_0",
            debounce=None,
            throttle=None,
            once=0,
            predicate_description=None,
            human_description=None,
            source_location="",
            registration_source=None,
            total_invocations=1,
            successful=1,
            failed=0,
            di_failures=0,
            cancelled=0,
            total_duration_ms=1.0,
            avg_duration_ms=1.0,
            min_duration_ms=1.0,
            max_duration_ms=1.0,
            last_invoked_at=TS_OLDEST,
            last_error_type=None,
            last_error_message=None,
        ),
    ]
    return {
        APP_KEY_MY_APP: telemetry_listeners_my_app,
        APP_KEY_BROKEN_APP: telemetry_listeners_broken_app,
        APP_KEY_NOSOURCE_APP: telemetry_listeners_nosource_app,
    }


def wire_listener_telemetry(hassette, listeners_by_app: dict[str, list[ListenerSummaryRow]]) -> None:
    """Wire listener summary side effects onto the mock telemetry query service."""
    hassette._telemetry_query_service.get_listener_summary = AsyncMock(side_effect=by_app_key_or_all(listeners_by_app))


def build_job_telemetry() -> dict[str, list[JobSummary]]:
    """Build per-app job summaries for e2e tests."""
    telemetry_jobs_my_app = [
        JobSummary(
            schedule_status=ScheduleStatus.SCHEDULED,
            job_id=1,
            app_key=APP_KEY_MY_APP,
            instance_name=MY_APP_INSTANCE_NAME,
            job_name="check_lights",
            handler_method="check_lights",
            trigger_type="interval",
            args_json="[]",
            kwargs_json="{}",
            source_location="my_app.py:30",
            registration_source="on_initialize",
            total_executions=15,
            successful=14,
            failed=1,
            last_executed_at=TS_BASE,
            total_duration_ms=52.5,
            avg_duration_ms=3.5,
        ),
        JobSummary(
            schedule_status=ScheduleStatus.SCHEDULED,
            job_id=2,
            app_key=APP_KEY_MY_APP,
            instance_name=MY_APP_INSTANCE_NAME,
            job_name="morning_routine",
            handler_method="morning_routine",
            trigger_type="cron",
            args_json="[]",
            kwargs_json="{}",
            source_location="my_app.py:45",
            registration_source="on_initialize",
            total_executions=5,
            successful=5,
            failed=0,
            last_executed_at=TS_RECENT,
            total_duration_ms=60.0,
            avg_duration_ms=12.0,
        ),
        # Manual-only job — no automatic trigger, submitted only via Run Now. Trigger
        # submission is wired via `wire_scheduler_trigger()` in mock_fixtures/scheduler.py.
        JobSummary(
            job_id=MANUAL_JOB_ID,
            app_key=APP_KEY_MY_APP,
            instance_name=MY_APP_INSTANCE_NAME,
            job_name="send_notification",
            handler_method="send_notification",
            trigger_type=None,
            args_json="[]",
            kwargs_json="{}",
            source_location="my_app.py:60",
            registration_source="on_initialize",
            total_executions=0,
            successful=0,
            failed=0,
            last_executed_at=None,
            total_duration_ms=0.0,
            avg_duration_ms=0.0,
            schedule_status=ScheduleStatus.MANUAL,
        ),
    ]
    telemetry_jobs_broken_app = [
        JobSummary(
            schedule_status=ScheduleStatus.SCHEDULED,
            job_id=3,
            app_key=APP_KEY_BROKEN_APP,
            instance_name="brokenapp_0",
            job_name="retry_connection",
            handler_method="retry_connection",
            trigger_type="interval",
            args_json="[]",
            kwargs_json="{}",
            source_location="broken_app.py:20",
            registration_source="on_initialize",
            total_executions=8,
            successful=3,
            failed=5,
            last_executed_at=TS_OLDER,
            total_duration_ms=64.0,
            avg_duration_ms=8.0,
        ),
    ]
    # nosource_app jobs — empty source fields for testing hidden source display.
    telemetry_jobs_nosource_app = [
        JobSummary(
            schedule_status=ScheduleStatus.SCHEDULED,
            job_id=100,
            app_key=APP_KEY_NOSOURCE_APP,
            instance_name="nosourceapp_0",
            job_name="poll_sensor",
            handler_method="poll_sensor",
            trigger_type="interval",
            args_json="[]",
            kwargs_json="{}",
            source_location="",
            registration_source=None,
            total_executions=2,
            successful=2,
            failed=0,
            last_executed_at=TS_OLDEST,
            total_duration_ms=2.0,
            avg_duration_ms=1.0,
        ),
    ]
    return {
        APP_KEY_MY_APP: telemetry_jobs_my_app,
        APP_KEY_BROKEN_APP: telemetry_jobs_broken_app,
        APP_KEY_NOSOURCE_APP: telemetry_jobs_nosource_app,
    }


def wire_job_telemetry(hassette, jobs_by_app: dict[str, list[JobSummary]]) -> None:
    """Wire job summary side effects onto the mock telemetry query service."""
    hassette._telemetry_query_service.get_job_summary = AsyncMock(side_effect=by_app_key_or_all(jobs_by_app))


def build_executions() -> list[Execution]:
    """Build unified execution records for e2e drill-down tests.

    Returns a mix of handler (kind='handler') and job (kind='job') records to seed
    the ``/telemetry/listener/{id}/executions`` and ``/telemetry/job/{id}/executions``
    endpoints served by ``wire_invocation_telemetry``.
    """
    return [
        Execution(
            kind="handler",
            listener_id=1,
            execution_start_ts=TS_BASE,
            execution_id="01900000-0000-7000-8000-000000000001",
            duration_ms=2.5,
            status=ExecutionStatus.SUCCESS,
            error_type=None,
            error_message=None,
            error_traceback=None,
        ),
        Execution(
            kind="handler",
            listener_id=1,
            execution_start_ts=TS_RECENT,
            execution_id="01900000-0000-7000-8000-000000000002",
            duration_ms=3.1,
            status=ExecutionStatus.ERROR,
            error_type="ValueError",
            error_message="Bad state value",
            error_traceback=(
                'Traceback (most recent call last):\n  File "my_app.py", line 18, in '
                'on_light_change\n    raise ValueError("Bad state value")\nValueError: Bad state value\n'
            ),
        ),
        Execution(
            kind="job",
            job_id=1,
            execution_start_ts=TS_BASE,
            execution_id="01900000-0000-7000-8000-000000000003",
            duration_ms=3.0,
            status=ExecutionStatus.SUCCESS,
            error_type=None,
            error_message=None,
        ),
        Execution(
            kind="job",
            job_id=1,
            execution_start_ts=TS_RECENT,
            execution_id="01900000-0000-7000-8000-000000000004",
            duration_ms=4.2,
            status=ExecutionStatus.ERROR,
            error_type="TimeoutError",
            error_message="Light service unavailable",
        ),
    ]


def wire_invocation_telemetry(hassette, executions: list[Execution]) -> None:
    """Wire unified execution records onto the mock telemetry query service.

    Wires ``get_executions`` to serve all records, filtered by ``listener_id``,
    ``job_id``, or ``kind`` when those keyword arguments are provided.  This
    matches the signature called by all three web-route handlers
    (``/telemetry/executions``, ``/telemetry/listener/{id}/executions``,
    ``/telemetry/job/{id}/executions``).
    """

    def executions_side_effect(
        *,
        listener_id: int | None = None,
        job_id: int | None = None,
        kind: str | None = None,
        limit: int = 50,
        since: float | None = None,
    ) -> list[Execution]:
        rows = executions
        if listener_id is not None:
            rows = [e for e in rows if e.listener_id == listener_id]
        if job_id is not None:
            rows = [e for e in rows if e.job_id == job_id]
        if kind is not None:
            rows = [e for e in rows if e.kind == kind]
        if since is not None:
            rows = [e for e in rows if e.execution_start_ts >= since]
        return rows[:limit]

    hassette._telemetry_query_service.get_executions = AsyncMock(side_effect=executions_side_effect)


def build_timeline_runs(
    listeners_by_app: dict[str, list[ListenerSummaryRow]], jobs_by_app: dict[str, list[JobSummary]]
) -> list[TimelineRun]:
    """The seeded executions as timeline rows, newest first, each with its handler's name."""
    listeners = {row.listener_id: row for rows in listeners_by_app.values() for row in rows}
    scheduled = {job.job_id: job for jobs in jobs_by_app.values() for job in jobs}
    runs = []
    for execution in build_executions():
        row_id = execution.listener_id if execution.kind == "handler" else execution.job_id
        if row_id is None:
            continue
        owner = listeners.get(row_id) if execution.kind == "handler" else scheduled.get(row_id)
        if owner is None:
            continue
        runs.append(
            TimelineRun(
                ts=execution.execution_start_ts,
                app_key=owner.app_key,
                instance_name=owner.instance_name,
                run=AppRun(
                    execution=execution,
                    handler=HandlerRef(
                        kind=execution.kind,
                        id=row_id,
                        name=owner.handler_method,
                        handler_method=owner.handler_method,
                    ),
                    calls=[],
                    call_count=0,
                ),
            )
        )
    return sorted(runs, key=lambda entry: entry.ts, reverse=True)


def wire_timeline(hassette, runs: list[TimelineRun]) -> None:
    """Serve the seeded runs from the timeline, its menu counts and a run's own record.

    The time range is ignored: the seeded timestamps are fixed, and the page asks for a range ending now.
    """

    async def get_timeline(
        filters: TimelineFilters,
        *,
        limit: int,
        cursor: str | None = None,  # noqa: ARG001 - the seeded rows are one page
    ) -> tuple[list[TimelineRun], str | None]:
        wanted = [
            entry
            for entry in runs
            if "run" in filters.sources()
            and filters.app_key in (None, entry.app_key)
            and filters.instance_name in (None, entry.instance_name)
            and (not filters.handlers or entry.run.handler.handler_method in filters.handlers)
            and (not filters.show or ("failed" in filters.show and entry.run.execution.status == "error"))
        ]
        return wanted[:limit], None

    async def get_execution(execution_id: str) -> Execution | None:
        return next((e for e in build_executions() if e.execution_id == execution_id), None)

    async def get_last_runs(app_key: str, *, instance_name: str | None, since: float | None) -> list[AppRun]:  # noqa: ARG001
        newest: dict[tuple[str, str], AppRun] = {}
        for entry in runs:
            if entry.app_key == app_key and instance_name in (None, entry.instance_name):
                newest.setdefault((entry.instance_name, entry.run.handler.handler_method), entry.run)
        return list(newest.values())

    hassette._telemetry_query_service.get_last_runs = AsyncMock(side_effect=get_last_runs)
    hassette._telemetry_query_service.get_timeline = AsyncMock(side_effect=get_timeline)
    hassette._telemetry_query_service.get_timeline_counts = AsyncMock(return_value=([], 0))
    hassette._telemetry_query_service.get_timeline_losses = AsyncMock(return_value=[])
    hassette._telemetry_query_service.get_removed_before = AsyncMock(return_value=None)
    hassette._telemetry_query_service.get_execution_by_id = AsyncMock(side_effect=get_execution)


def build_app_health_summaries() -> dict[str, AppHealthSummary]:
    """Build per-app health summaries for e2e tests."""
    return {
        APP_KEY_MY_APP: AppHealthSummary(
            handler_count=2,
            job_count=2,
            aggregates=AppHealthAggregates(
                total_invocations=30,
                handler_errors=1,
                handler_timed_out=0,
                handler_avg_duration_ms=2.0,
                total_executions=20,
                job_errors=1,
                job_timed_out=0,
                job_avg_duration_ms=4.0,
                last_activity_ts=TS_BASE,
            ),
        ),
        APP_KEY_BROKEN_APP: AppHealthSummary(
            handler_count=1,
            job_count=1,
            aggregates=AppHealthAggregates(
                total_invocations=3,
                handler_errors=2,
                handler_timed_out=0,
                handler_avg_duration_ms=5.0,
                total_executions=8,
                job_errors=5,
                job_timed_out=0,
                job_avg_duration_ms=7.0,
                last_activity_ts=TS_OLDER,
            ),
        ),
    }


def wire_app_health_summaries(hassette, summaries: dict[str, AppHealthSummary]) -> None:
    """Wire per-app health summaries onto the mock telemetry query service."""
    hassette._telemetry_query_service.get_all_app_summaries = AsyncMock(return_value=summaries)
