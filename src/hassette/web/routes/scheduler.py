"""Global scheduler jobs endpoint for the Hassette Web API.

Returns all scheduled jobs across all apps, enriched with live registry data.
"""

from http import HTTPStatus
from logging import getLogger

from fastapi import APIRouter, Request
from hassette_wire import JobSummary, JobTriggerResponse, ProblemCode

from hassette.exceptions import JobRemovedError, SchedulerStoppedError
from hassette.types.types import APP_SOURCE_TIER
from hassette.web.auth.trusted_proxies import peer_address_or_unknown
from hassette.web.dependencies import SchedulerDep, SinceQuery, SourceTierQuery, TelemetryDep
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.utils import enrich_jobs_with_live_data

LOGGER = getLogger(__name__)

router = APIRouter(prefix="/scheduler", tags=["scheduler"])


@router.get("/jobs", response_model=list[JobSummary], responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE))
async def all_jobs(
    telemetry: TelemetryDep,
    scheduler_service: SchedulerDep,
    since: SinceQuery = None,
    source_tier: SourceTierQuery = APP_SOURCE_TIER,
) -> list[JobSummary]:
    """All scheduled jobs across all apps, enriched with live registry data.

    ``schedule_status``/``schedule_status_reason`` and, for ``SCHEDULED`` jobs, live timing
    (``next_run``, ``fire_at``, ``jitter``) are joined from the live scheduler registry by
    ``db_id``. If the live registry can't be read, the DB rows are returned without enrichment
    and a warning is logged. If the telemetry DB can't be read, the route answers
    ``telemetry_unavailable``.

    The registry snapshot is taken once — not per app — to avoid fan-out overhead.
    """
    db_jobs = list(await telemetry.get_job_summary(since=since, source_tier=source_tier))
    return await enrich_jobs_with_live_data(db_jobs, scheduler_service, context="global enrichment")


@router.post(
    "/jobs/{job_id}/trigger",
    status_code=HTTPStatus.ACCEPTED,
    response_model=JobTriggerResponse,
    responses=problem_responses(ProblemCode.JOB_NOT_REGISTERED),
)
async def trigger_job(job_id: int, scheduler_service: SchedulerDep, request: Request) -> JobTriggerResponse:
    """Manually submit a job for immediate execution.

    Resolves the job by ``job_id`` (the job's ``db_id``) in the live scheduler registry, then
    submits it through the same ``SchedulerService.submit_job()`` path used by ``Job.submit()``
    — fire-and-observe, dispatched via ``run_job_with_guard(job, trigger_mode="manual")``.

    A live registration always returns 202 accepted, even when overlap policy (``single``
    mode, queue capacity) later suppresses or drops the invocation — those outcomes are
    decided asynchronously by the job's existing guard and are not previewed here. Returns
    409 when the job has no live registration: never registered, or removed via
    ``Job.remove()``, ``Scheduler.remove_job()``/``remove_group()``, owner shutdown, or
    ``if_exists="replace"`` since the caller last saw it, or when the scheduler that owns it (the service, or
    the job's app) has stopped.

    Manual submission never consumes, moves, or completes a pending automatic occurrence —
    a pending one-shot or recurring schedule still fires at its own time.
    """
    try:
        job = await scheduler_service.get_live_job(job_id)
    except ValueError as exc:
        raise WebApiError(ProblemCode.JOB_NOT_REGISTERED, str(exc)) from exc

    try:
        scheduler_service.submit_job(job)
    except (JobRemovedError, SchedulerStoppedError) as exc:
        # A stopped scheduler (the service, or the job's owning app) has no live registration to trigger.
        raise WebApiError(ProblemCode.JOB_NOT_REGISTERED, str(exc)) from exc

    LOGGER.info("Triggered job %s (%s) (source=%s)", job_id, job.name, peer_address_or_unknown(request))
    return JobTriggerResponse(status="accepted", job_id=job_id, job_name=job.name)
