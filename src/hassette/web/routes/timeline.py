"""The framework timeline: what Hassette recorded happening, newest first."""

from logging import getLogger
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Query
from hassette_wire import (
    ListenerMissReason,
    ProblemCode,
    TimelineCountsResponse,
    TimelineEntryType,
    TimelineResponse,
    TimelineShow,
)

from hassette.exceptions import InvalidTimelineCursorError, TelemetryUnavailableError
from hassette.schemas.query_constants import TIMELINE_DEFAULT_LIMIT
from hassette.schemas.timeline_filters import TimelineFilters
from hassette.web.dependencies import (
    HassetteDep,
    InstanceNameQuery,
    LimitQuery,
    SinceQuery,
    TelemetryDep,
    require_app_key_for_instance,
)
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.utils import friendly_name

if TYPE_CHECKING:
    from hassette import Hassette

LOGGER = getLogger(__name__)

router = APIRouter(prefix="/timeline", tags=["timeline"])

TimelineUntilQuery = Annotated[
    float | None,
    Query(
        allow_inf_nan=False,
        description="Upper time bound (epoch seconds). A near-miss hour that began before it is listed even when its "
        "last drop, the row's ts, came after.",
    ),
]
AppKeyQuery = Annotated[
    str | None,
    Query(
        description="Only this app. Restarts, service failures and connection changes are still listed, since they "
        "affect every app."
    ),
]
MissReasonQuery = Annotated[
    list[ListenerMissReason] | None, Query(description="Only near misses dropped for one of these reasons.")
]


@router.get("", response_model=TimelineResponse, responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE))
async def get_timeline(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    since: SinceQuery = None,
    until: TimelineUntilQuery = None,
    app_key: AppKeyQuery = None,
    instance_name: InstanceNameQuery = None,
    include: Annotated[
        list[TimelineEntryType] | None,
        Query(
            description="Entry types to list. Omit for runs and framework rows, plus near misses and writes when "
            "app_key is given. handler, miss_reason and show=near_miss also list near misses."
        ),
    ] = None,
    handler: Annotated[
        list[str] | None,
        Query(
            description="Only these handler or job methods' runs and near misses, and no writes. Framework rows "
            "are still listed."
        ),
    ] = None,
    show: Annotated[
        list[TimelineShow] | None, Query(description="Only rows matching one of these; see TimelineShow.")
    ] = None,
    search: Annotated[
        str | None,
        Query(
            description="Only runs, near misses and writes whose handler, error, trigger, calls or log lines "
            "contain this, ignoring case."
        ),
    ] = None,
    routine: Annotated[
        bool,
        Query(
            description="false leaves out an interval job's successful runs with no refused call. Ignored with "
            "show or search."
        ),
    ] = True,
    miss_reason: MissReasonQuery = None,
    fold_failures: Annotated[
        bool,
        Query(
            description="Of the runs of one handler or job that failed with the same error, list only the newest, "
            "with how many there are in its repeats. Ignored with search."
        ),
    ] = False,
    limit: LimitQuery = TIMELINE_DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(description="The previous page's next_cursor.")] = None,
) -> TimelineResponse:
    """Return recorded runs, near misses, writes, restarts, service failures and other changes, newest first.

    It reports what was recorded and draws no conclusions. Near misses are stored about 30 seconds after the drop.
    """
    require_app_key_for_instance(app_key, instance_name)
    filters = TimelineFilters(
        since=since,
        until=until,
        app_key=app_key,
        instance_name=instance_name,
        include=include or (),
        handlers=handler or (),
        show=show or (),
        search=search,
        named_entities=entities_named(hassette, search),
        routine=routine,
        miss_reasons=miss_reason or (),
        fold_failures=fold_failures,
    )
    try:
        entries, next_cursor = await telemetry.get_timeline(filters, limit=limit, cursor=cursor)
    except InvalidTimelineCursorError as exc:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, str(exc)) from exc
    try:
        losses = await telemetry.get_timeline_losses(since=since, until=until)
        removed_before = await telemetry.get_removed_before(since=since)
    except TelemetryUnavailableError:
        LOGGER.warning("Can't read what history was lost or removed in the timeline's range", exc_info=True)
        losses = removed_before = None
    return TimelineResponse(
        entries=entries,
        next_cursor=next_cursor,
        losses=losses,
        removed_before=removed_before,
        heartbeat_interval_seconds=hassette.config.database.heartbeat_interval_seconds,
    )


@router.get(
    "/counts",
    response_model=TimelineCountsResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_timeline_counts(
    telemetry: TelemetryDep,
    since: SinceQuery = None,
    until: TimelineUntilQuery = None,
    app_key: AppKeyQuery = None,
    instance_name: InstanceNameQuery = None,
    miss_reason: MissReasonQuery = None,
) -> TimelineCountsResponse:
    """Return each handler's and job's totals by result, and the restarts, for the timeline's filter menus."""
    require_app_key_for_instance(app_key, instance_name)
    filters = TimelineFilters(
        since=since,
        until=until,
        app_key=app_key,
        instance_name=instance_name,
        miss_reasons=miss_reason or (),
    )
    handlers, restarts = await telemetry.get_timeline_counts(filters)
    return TimelineCountsResponse(handlers=handlers, restarts=restarts)


def entities_named(hassette: "Hassette", search: str | None) -> list[str]:
    """Ids of the entities whose friendly name contains ``search``, from Home Assistant's current states."""
    needle = (search or "").strip().casefold()
    if not needle:
        return []
    states = hassette.state_proxy.states
    return [entity_id for entity_id in states if needle in (friendly_name(states, entity_id) or "").casefold()]
