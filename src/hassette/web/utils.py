"""Shared helpers for the Hassette web layer.

Live runtime state is overlaid onto persisted telemetry rows: jobs get live scheduler-registry state, listeners get
live bus execution counts. Peer-address helpers read a connection's raw ASGI peer address.
"""

from logging import getLogger
from typing import TYPE_CHECKING

from hassette_wire import JobSummary, ListenerSummary
from starlette.requests import HTTPConnection

from hassette.web.mappers import listener_summary_from

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hassette import Hassette
    from hassette.core.database.telemetry.query_service import TelemetryQueryService
    from hassette.core.scheduler_service import SchedulerService
    from hassette.events import HassStateDict
    from hassette.scheduler.classes import Job
    from hassette.web.dependencies import TelemetryFilters

LOGGER = getLogger(__name__)


def peer_address(connection: HTTPConnection) -> str | None:
    """Raw ASGI peer address for ``connection``, or ``None`` if the transport reports no client.

    Takes ``HTTPConnection`` so HTTP requests and WebSocket handshakes read the peer the same way.
    """
    client = connection.client
    return client.host if client is not None else None


def peer_address_or_unknown(connection: HTTPConnection) -> str:
    """:func:`peer_address`, falling back to the literal ``"unknown"`` when the transport reports no client.

    For logging a source IP, where a missing peer still needs a printable value.
    """
    return peer_address(connection) or "unknown"


def enrich_jobs_with_live(
    db_jobs: list[JobSummary],
    live_jobs: "list[Job]",
) -> list[JobSummary]:
    """Enrich DB job summaries with live scheduler registry data.

    Matches DB rows to live registry entries (``SchedulerService._jobs_by_id``, not the
    due-time heap) by ``db_id``, so scheduled, waiting, completed, and manual jobs are all
    joinable — not just heap-resident ones.

    For each match, overlays ``schedule_status`` and ``schedule_status_reason`` from the live
    ``Job`` state, plus ``suppressed_count``/``dropped_count`` read from the entry's guard.
    Timing (``next_run``, ``fire_at``, ``jitter``) is copied only when the live job carries a
    concrete automatic occurrence (``SCHEDULED`` status) — waiting, completed, and manual jobs
    always overlay null timing, since only a ``SCHEDULED`` job's ``next_run``/``fire_at`` are
    ever non-``None`` (see ``Job.transition_to``/``set_next_run``).

    Jobs without a live match are returned unmodified — the DB row's own persisted
    ``schedule_status``/``schedule_status_reason``/timing stay authoritative (counts keep
    their ``JobSummary`` defaults of ``0``, indistinguishable from "no overlap events").
    """
    live_by_db_id = {job.db_id: job for job in live_jobs if job.db_id is not None}

    enriched: list[JobSummary] = []
    for js in db_jobs:
        live_job = live_by_db_id.get(js.job_id)
        if live_job is None:
            enriched.append(js)
            continue
        try:
            guard = live_job.guard
            live_fields = {
                "schedule_status": live_job.schedule_status,
                "schedule_status_reason": live_job.schedule_status_reason,
                "next_run": live_job.next_run.timestamp() if live_job.next_run is not None else None,
                "fire_at": live_job.fire_at.timestamp() if live_job.fire_at is not None else None,
                "jitter": live_job.jitter,
                "suppressed_count": guard.suppressed,
                "dropped_count": guard.dropped,
            }
            enriched.append(JobSummary(**{**js.model_dump(), **live_fields}))
        except (AttributeError, TypeError, ValueError):
            LOGGER.warning("Failed to enrich job summary for job_id=%s; using DB row", js.job_id, exc_info=True)
            enriched.append(js)
    return enriched


async def enrich_jobs_with_live_data(
    db_jobs: list[JobSummary],
    scheduler_service: "SchedulerService",
) -> list[JobSummary]:
    """Enrich DB job rows with a snapshot of the scheduler's live registry."""
    return enrich_jobs_with_live(db_jobs, await scheduler_service.get_all_jobs())


async def listener_summaries(
    telemetry: "TelemetryQueryService",
    hassette: "Hassette",
    app_key: str | None,
    filters: "TelemetryFilters",
) -> list[ListenerSummary]:
    """Return persisted listener summaries merged with the bus service's live execution counts.

    ``app_key=None`` lists every app; any string, including ``""``, filters to that key.
    """
    rows = await telemetry.get_listener_summary(app_key=app_key, **filters.query_kwargs())
    live_counts = hassette.bus_service.live_execution_counts()
    return [listener_summary_from(row, live_counts) for row in rows]


def friendly_name(states: "Mapping[str, HassStateDict]", entity_id: str) -> str | None:
    """The entity's ``friendly_name``, or None when it has none or isn't in ``states``."""
    state = states.get(entity_id)
    if state is None:
        return None
    name = state["attributes"].get("friendly_name")
    return None if name is None else str(name)
