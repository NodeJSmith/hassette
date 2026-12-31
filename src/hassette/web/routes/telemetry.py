"""JSON telemetry endpoints for the Preact SPA.

Time-window filtering is client-driven: endpoints accept an optional ``since``
query parameter (Unix epoch float).  Pass a ``since`` value to restrict results
to records with ``execution_start_ts >= since``, or omit it for all-time aggregates.

Required telemetry queries are deliberately not wrapped in ``try``: a ``TelemetryUnavailableError``
propagates to ``telemetry_unavailable_handler`` in ``hassette.web.errors``, which answers the
``telemetry_unavailable`` problem each route declares. Only queries a route can answer without
(enrichment, and the ``/status`` probe) catch it inline.
"""

import asyncio
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from http import HTTPStatus
from logging import getLogger
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Query, Response
from hassette_wire import (
    ActivityBucket,
    ActivityFeedEntry,
    AppActivity,
    AppGridEntry,
    AppGridResponse,
    AppHealth,
    AppRun,
    AppRunResult,
    BlockingFindingsResponse,
    Execution,
    ExecutionKind,
    JobSummary,
    LastErrorResult,
    ListenerMiss,
    ListenerSummary,
    ProblemCode,
    RefusedCalls,
    TelemetryStatusResponse,
    UnattributedBlockingResponse,
    requested_activity_parts,
)

from hassette.exceptions import TelemetryUnavailableError
from hassette.pipeline_counters import PipelineCounter, execution_drop_totals
from hassette.schemas.query_constants import DEFAULT_QUERY_LIMIT, DEFAULT_SPARKLINE_BUCKETS
from hassette.schemas.summary_models import AppHealthAggregates, AppHealthSummary
from hassette.types.types import APP_SOURCE_TIER, is_framework_key
from hassette.web.dependencies import (
    AppKeyPath,
    HassetteDep,
    InstanceNameQuery,
    LimitQuery,
    RuntimeDep,
    SchedulerDep,
    SinceQuery,
    SourceTierQuery,
    TelemetryDep,
    TelemetryFiltersDep,
)
from hassette.web.errors import app_not_found, problem_responses
from hassette.web.mappers import app_activity_stats_from, app_summary_from
from hassette.web.telemetry_helpers import build_app_health
from hassette.web.utils import enrich_jobs_with_live_data, listener_summaries

LOGGER = getLogger(__name__)

ResultT = TypeVar("ResultT")

NO_TELEMETRY_SUMMARY = AppHealthSummary(handler_count=0, job_count=0, aggregates=AppHealthAggregates.empty())
"""The summary of an app with no telemetry rows in the window: zero counts, no averages."""

NO_ERROR = LastErrorResult(error=None, failed_instances=[])
"""The ``last_error`` of an app with no failure in the window."""

NO_RUN = AppRunResult(run=None)
"""The ``newest_run`` or ``last_action`` of an app with no such run on record."""

NO_REFUSED_CALLS = RefusedCalls(count=0, latest=None, instances=[])
"""The ``refused_calls`` of an app with none in the window."""

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


@router.get(
    "/status",
    response_model=TelemetryStatusResponse,
    responses={HTTPStatus.SERVICE_UNAVAILABLE: {"model": TelemetryStatusResponse}},
)
async def telemetry_status(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    response: Response,
) -> TelemetryStatusResponse:
    """Health check for the telemetry database.

    Reads a row of history from the database file, without waiting for reads in progress.
    Returns 503 with ``degraded: true`` when the database is
    unavailable; 200 with ``degraded: false`` when healthy.

    A probe, so a failure answers with this status body rather than a problem body: the CLI
    and container health checks read it as data.
    """
    try:
        await telemetry.check_health()
    except TelemetryUnavailableError:
        LOGGER.warning("Telemetry health check failed", exc_info=True)
        response.status_code = HTTPStatus.SERVICE_UNAVAILABLE
        return TelemetryStatusResponse(degraded=True)

    drops = execution_drop_totals(hassette.pipeline_counters)
    return TelemetryStatusResponse(
        degraded=False,
        dropped_overflow=drops.overflow,
        dropped_exhausted=drops.exhausted,
        dropped_shutdown=drops.shutdown,
        dropped_filtered=hassette.pipeline_counters.get(PipelineCounter.EXECUTION_FILTER_FRAMEWORK_SAMPLED),
        error_handler_failures=hassette.pipeline_counters.get(PipelineCounter.ERROR_HANDLER_HANDLER_RAISED),
    )


@router.get(
    "/app/{app_key}/health",
    response_model=AppHealth,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE, ProblemCode.APP_NOT_FOUND),
)
async def app_health(
    app_key: AppKeyPath,
    telemetry: TelemetryDep,
    filters: TelemetryFiltersDep,
) -> AppHealth:
    """Health strip metrics for a single app instance.

    Zero invocations classify as healthy, so an unknown ``app_key`` answers ``app_not_found`` rather
    than a false green light. Existence is read from the ``app_manifests`` DB table, the same spine
    the app grid lists. Framework keys report framework telemetry and never have a manifest row.
    """
    if not is_framework_key(app_key) and await telemetry.get_app_manifest(app_key) is None:
        raise app_not_found(app_key)

    agg = await telemetry.get_app_health_aggregates(app_key=app_key, **filters.query_kwargs())
    return build_app_health(agg)


@router.get(
    "/app/{app_key}/listeners",
    response_model=list[ListenerSummary],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_listeners(
    app_key: AppKeyPath,
    telemetry: TelemetryDep,
    hassette: HassetteDep,
    filters: TelemetryFiltersDep,
) -> list[ListenerSummary]:
    """Listener metrics with human-readable handler summaries."""
    return await listener_summaries(telemetry, hassette, app_key, filters)


@router.get(
    "/app/{app_key}/activity",
    response_model=list[ActivityFeedEntry],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_activity(
    app_key: AppKeyPath,
    telemetry: TelemetryDep,
    instance_name: InstanceNameQuery = None,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
    since: SinceQuery = None,
    source_tier: SourceTierQuery = APP_SOURCE_TIER,
) -> list[ActivityFeedEntry]:
    """Recent handler invocations and job executions for a single app, merged and sorted by time."""
    return await telemetry.get_app_recent_activity(
        app_key=app_key,
        instance_name=instance_name,
        limit=limit,
        since=since,
        source_tier=source_tier,
    )


@router.get(
    "/app/{app_key}/jobs",
    response_model=list[JobSummary],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_jobs(
    app_key: AppKeyPath,
    telemetry: TelemetryDep,
    scheduler_service: SchedulerDep,
    filters: TelemetryFiltersDep,
) -> list[JobSummary]:
    """Job summaries for a single app instance, enriched with live registry data.

    ``schedule_status``/``schedule_status_reason``, ``jitter``, and, for ``SCHEDULED`` jobs, live timing
    (``next_run``, ``fire_at``) are joined from the live scheduler registry by
    ``db_id``. If the telemetry DB can't be read, the route answers ``telemetry_unavailable``.
    """
    db_jobs = list(await telemetry.get_job_summary(app_key=app_key, **filters.query_kwargs()))
    return await enrich_jobs_with_live_data(db_jobs, scheduler_service)


@router.get(
    "/app/{app_key}/last-runs",
    response_model=list[AppRun],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_last_runs(
    app_key: AppKeyPath, telemetry: TelemetryDep, instance_name: InstanceNameQuery = None, since: SinceQuery = None
) -> list[AppRun]:
    """The newest run of each of an app's handler and job methods on each instance, with its calls, newest first."""
    return await telemetry.get_last_runs(app_key, instance_name=instance_name, since=since)


@router.get(
    "/app/{app_key}/blocking",
    response_model=BlockingFindingsResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_blocking_findings(
    app_key: AppKeyPath,
    telemetry: TelemetryDep,
    instance_name: InstanceNameQuery = None,
    since: SinceQuery = None,
) -> BlockingFindingsResponse:
    """Blocking findings for one app: attributed events grouped by app call site.

    Without ``instance_name``, findings cover every instance, which is what the multi-instance
    parent overview shows; with it, only that instance's events are counted.
    """
    return await telemetry.get_blocking_findings(app_key=app_key, instance_name=instance_name, since=since)


@router.get(
    "/blocking/findings",
    response_model=BlockingFindingsResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def all_blocking_findings(telemetry: TelemetryDep, since: SinceQuery = None) -> BlockingFindingsResponse:
    """Blocking findings for every app and instance, in one response."""
    return await telemetry.get_blocking_findings(app_key=None, instance_name=None, since=since)


@router.get(
    "/blocking/unattributed",
    response_model=UnattributedBlockingResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def unattributed_blocking(telemetry: TelemetryDep, since: SinceQuery = None) -> UnattributedBlockingResponse:
    """Loop stalls credited to no app (displaced or framework)."""
    return await telemetry.get_unattributed_blocking(since=since)


@router.get(
    "/executions", response_model=list[Execution], responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE)
)
async def list_executions(
    telemetry: TelemetryDep,
    kind: Annotated[ExecutionKind | None, Query(description="Filter by kind: 'handler' or 'job'.")] = None,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
    since: SinceQuery = None,
) -> list[Execution]:
    """Combined execution list (handler invocations and job executions).

    Filter by ``kind=handler`` or ``kind=job`` to restrict to one type.
    Each record includes a ``kind`` field that discriminates the execution type.
    """
    return await telemetry.get_executions(kind=kind, limit=limit, since=since)


@router.get(
    "/listener/{listener_id}/executions",
    response_model=list[Execution],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def listener_executions(
    listener_id: int,
    telemetry: TelemetryDep,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
    since: SinceQuery = None,
) -> list[Execution]:
    """Execution history for a specific listener (handler invocations)."""
    return await telemetry.get_executions(listener_id=listener_id, limit=limit, since=since)


@router.get(
    "/listener/{listener_id}/misses",
    response_model=list[ListenerMiss],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def listener_misses(
    listener_id: int,
    telemetry: TelemetryDep,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
    since: SinceQuery = None,
) -> list[ListenerMiss]:
    """Hourly rollups of the events that reached an app listener and didn't run its handler, latest first."""
    return await telemetry.get_listener_misses(listener_id, limit=limit, since=since)


@router.get(
    "/job/{job_id}/executions",
    response_model=list[Execution],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def job_executions(
    job_id: int,
    telemetry: TelemetryDep,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
    since: SinceQuery = None,
) -> list[Execution]:
    """Execution history for a specific job."""
    return await telemetry.get_executions(job_id=job_id, limit=limit, since=since)


@router.get(
    "/execution/{execution_id}",
    response_model=Execution | None,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_execution(
    execution_id: str,
    telemetry: TelemetryDep,
) -> Execution | None:
    """Return a single execution record by its UUID."""
    return await telemetry.get_execution_by_id(execution_id)


@dataclass(frozen=True)
class GridEnrichments:
    """The all-apps enrichment results behind ``AppActivity``, one field per part, named after it.

    A field is ``None`` when its query failed, or, for a part in ``WINDOWED_ACTIVITY_PARTS``, when the
    request had no ``since`` and the query didn't run. Both the row parts and the route's summary
    warning are read from here, so a part whose query ran and failed is always named in the warning.
    """

    stats: dict[str, AppHealthSummary] | None
    activity_buckets: dict[str, list[tuple[int, int]]] | None
    last_error: dict[str, LastErrorResult] | None
    blocking_event_count: dict[str, int] | None
    newest_run: dict[str, AppRunResult] | None
    last_action: dict[str, AppRunResult] | None
    refused_calls: dict[str, RefusedCalls] | None

    def failed_parts(self, *, windowed: bool) -> list[str]:
        """Parts whose query ran (every part when ``windowed``, else the unwindowed ones) and failed."""
        return [part for part in requested_activity_parts(windowed=windowed) if getattr(self, part) is None]

    def activity_for(self, app_key: str) -> AppActivity:
        """Build one app's ``activity``.

        A ``None`` result makes that part ``None``. A result that ran but has no entry for this app
        is real data: the app had nothing to report, so the part is its computed empty value.
        """
        buckets = None if self.activity_buckets is None else self.activity_buckets.get(app_key, [])
        blocking = None if self.blocking_event_count is None else self.blocking_event_count.get(app_key, 0)
        return AppActivity(
            stats=None
            if self.stats is None
            else app_activity_stats_from(self.stats.get(app_key, NO_TELEMETRY_SUMMARY)),
            activity_buckets=None if buckets is None else [ActivityBucket(ok=ok, err=err) for ok, err in buckets],
            last_error=None if self.last_error is None else self.last_error.get(app_key, NO_ERROR),
            blocking_event_count=blocking,
            newest_run=None if self.newest_run is None else self.newest_run.get(app_key, NO_RUN),
            last_action=None if self.last_action is None else self.last_action.get(app_key, NO_RUN),
            refused_calls=None if self.refused_calls is None else self.refused_calls.get(app_key, NO_REFUSED_CALLS),
        )


async def query_or_none(label: str, query: Awaitable[ResultT]) -> ResultT | None:
    """Await an enrichment query, or answer ``None`` if it raises ``TelemetryUnavailableError``.

    ``label`` names the query in the warning logged (with its traceback) on that failure.
    """
    try:
        return await query
    except TelemetryUnavailableError:
        LOGGER.warning("Failed to fetch %s for the app grid", label, exc_info=True)
        return None


@router.get(
    "/app-grid",
    response_model=AppGridResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def app_grid(
    runtime: RuntimeDep,
    telemetry: TelemetryDep,
    since: SinceQuery = None,
) -> AppGridResponse:
    """Every app ``GET /apps`` lists, joined with its activity, for the Apps grid.

    The app spine is queried from the ``app_manifests`` DB table (``telemetry_unavailable`` on
    failure) and overlaid with live runtime state via
    ``RuntimeQueryService.overlay_listed_manifest_rows()``, which leaves out removed apps (see ``listed_apps``).
    Each telemetry enrichment below is one all-apps lookup that fills one ``AppActivity`` part. A query that raises
    ``TelemetryUnavailableError`` leaves its part ``None`` in every row and the response continues at
    200, with one summary warning naming the failed parts; any other error is a bug and returns 500
    — see ``.claude/rules/web-api.md``. ``activity_buckets`` and ``last_error`` only run for a
    window, so they are ``None`` when ``since`` is ``None``. ``newest_run`` and ``last_action`` ignore it.

    Always uses ``source_tier='app'`` — framework actors are shown via FrameworkHealth,
    not the manifest-driven app grid.
    """
    db_rows = await telemetry.get_all_app_manifests()
    manifest_infos = runtime.overlay_listed_manifest_rows(db_rows)

    # Concurrent so their waits for a turn overlap: in a stall the grid gives up within about four read limits, however
    # many queries it makes.
    summaries = asyncio.create_task(
        query_or_none("app summaries", telemetry.get_all_app_summaries(since=since, source_tier=APP_SOURCE_TIER))
    )
    blocking_counts = asyncio.create_task(
        query_or_none("per-app blocking-event counts", telemetry.get_blocking_event_counts(since=since))
    )
    newest_runs = asyncio.create_task(query_or_none("per-app newest runs", telemetry.get_per_app_newest_runs()))
    last_actions = asyncio.create_task(query_or_none("per-app last actions", telemetry.get_per_app_last_actions()))
    refused_calls = asyncio.create_task(
        query_or_none("per-app refused calls", telemetry.get_per_app_refused_calls(since=since))
    )
    tasks: list[asyncio.Task[Any]] = [summaries, blocking_counts, newest_runs, last_actions, refused_calls]
    per_app_buckets: asyncio.Task[dict[str, list[tuple[int, int]]] | None] | None = None
    per_app_errors: asyncio.Task[dict[str, LastErrorResult] | None] | None = None
    if since is not None:
        per_app_buckets = asyncio.create_task(
            query_or_none(
                "per-app activity buckets",
                telemetry.get_per_app_activity_buckets(
                    since,
                    time.time(),
                    num_buckets=DEFAULT_SPARKLINE_BUCKETS,
                    source_tier=APP_SOURCE_TIER,
                ),
            )
        )
        per_app_errors = asyncio.create_task(
            query_or_none(
                "per-app last errors", telemetry.get_per_app_last_errors(since=since, source_tier=APP_SOURCE_TIER)
            )
        )
        tasks += [per_app_buckets, per_app_errors]

    # return_exceptions so an unexpected error reaches result() below only after every query has ended.
    await asyncio.gather(*tasks, return_exceptions=True)

    enrichments = GridEnrichments(
        stats=summaries.result(),
        activity_buckets=None if per_app_buckets is None else per_app_buckets.result(),
        last_error=None if per_app_errors is None else per_app_errors.result(),
        blocking_event_count=blocking_counts.result(),
        newest_run=newest_runs.result(),
        last_action=last_actions.result(),
        refused_calls=refused_calls.result(),
    )
    entries = [
        AppGridEntry(app=app_summary_from(manifest), activity=enrichments.activity_for(manifest.app_key))
        for manifest in manifest_infos
    ]

    failed = enrichments.failed_parts(windowed=since is not None)
    if failed:
        LOGGER.warning(
            "App grid served without these activity parts: %s",
            ", ".join(failed),
            extra={"failed_parts": failed, "since": since},
        )
    return AppGridResponse(apps=entries, since=since)
