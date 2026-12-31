"""Recorded calls by what they targeted: which app called what."""

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Query
from hassette_wire import CalledTarget, CallTargetKind, ProblemCode, TargetCallsResponse

from hassette.schemas.query_constants import DEFAULT_QUERY_LIMIT
from hassette.web.dependencies import HassetteDep, LimitQuery, SinceQuery, TelemetryDep
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.utils import friendly_name

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.core.database.telemetry.query_service import TelemetryQueryService

router = APIRouter(prefix="/calls", tags=["calls"])

SearchQuery = Annotated[
    str | None,
    Query(
        description="Only targets whose friendly name or id contains this, ignoring case. An underscore in an id "
        "also matches a space. Friendly names aren't searched until Home Assistant's states have been read."
    ),
]


@router.get("", response_model=TargetCallsResponse, responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE))
async def get_target_calls(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    search: SearchQuery = None,
    target_kind: Annotated[CallTargetKind | None, Query(description="Only targets of this kind.")] = None,
    target_id: Annotated[str | None, Query(description="Only the target with this id. Requires target_kind.")] = None,
    since: SinceQuery = None,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
) -> TargetCallsResponse:
    """Return the newest recorded calls to matching targets, how many there are, and the targets.

    With no ``search``, ``target_kind`` or ``target_id``, every call that targeted something matches.
    """
    if target_id is not None and target_kind is None:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, "target_id requires target_kind")
    targets = [
        target
        for target in await find_called_targets(hassette, telemetry, since=since, search=search)
        if target_kind in (None, target.kind) and target_id in (None, target.id)
    ]
    calls, total = await telemetry.get_calls_by_target([(t.kind, t.id) for t in targets], since=since, limit=limit)
    return TargetCallsResponse(targets=targets, calls=calls, total=total)


@router.get(
    "/targets", response_model=list[CalledTarget], responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE)
)
async def get_called_targets(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    search: SearchQuery = None,
    since: SinceQuery = None,
) -> list[CalledTarget]:
    """Return each matching target that had a call, with its call count, most recently called first."""
    return await find_called_targets(hassette, telemetry, since=since, search=search)


async def find_called_targets(
    hassette: "Hassette", telemetry: "TelemetryQueryService", *, since: float | None, search: str | None
) -> list[CalledTarget]:
    """Name every called target from Home Assistant's current states and keep those matching ``search``.

    No search, or a blank one, keeps them all.
    """
    needle = (search or "").strip().casefold()
    states = hassette.state_proxy.states
    targets: list[CalledTarget] = []
    for row in await telemetry.get_called_targets(since=since):
        kind, target_id = row["target_kind"], row["target_id"]
        name = friendly_name(states, target_id) if kind == "entity" else None
        folded = target_id.casefold()
        if not any(needle in text for text in (folded, folded.replace("_", " "), (name or "").casefold())):
            continue
        targets.append(
            CalledTarget(
                kind=kind,
                id=target_id,
                name=name,
                call_count=row["call_count"],
                last_called_ts=row["last_called_ts"],
            )
        )
    return targets
