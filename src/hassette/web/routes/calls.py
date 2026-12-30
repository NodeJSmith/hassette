"""Recorded calls by what they targeted: which app called which device."""

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Query
from hassette_wire import CalledDevice, DeviceCallsResponse, ProblemCode

from hassette.schemas.query_constants import DEFAULT_QUERY_LIMIT
from hassette.web.dependencies import HassetteDep, LimitQuery, SinceQuery, TelemetryDep
from hassette.web.errors import problem_responses

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hassette import Hassette
    from hassette.core.database.telemetry.query_service import TelemetryQueryService
    from hassette.events import HassStateDict

router = APIRouter(prefix="/calls", tags=["calls"])

SearchQuery = Annotated[
    str | None,
    Query(
        description="Only devices whose friendly name or id contains this, ignoring case. An underscore in an id "
        "also matches a space. Friendly names aren't searched until Home Assistant's states have been read."
    ),
]


@router.get("", response_model=DeviceCallsResponse, responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE))
async def get_device_calls(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    search: SearchQuery = None,
    entity_id: Annotated[str | None, Query(description="Only this entity.")] = None,
    since: SinceQuery = None,
    limit: LimitQuery = DEFAULT_QUERY_LIMIT,
) -> DeviceCallsResponse:
    """Return the newest recorded calls to matching devices, how many there are, and the devices.

    With neither ``search`` nor ``entity_id``, every call that targeted something matches.
    """
    devices = await find_called_devices(hassette, telemetry, since=since, search=search)
    if entity_id is not None:
        devices = [d for d in devices if d.kind == "entity" and d.id == entity_id]
    targets = [(d.kind, d.id) for d in devices]
    calls, total = await telemetry.get_calls_by_target(targets, since=since, limit=limit)
    return DeviceCallsResponse(devices=devices, calls=calls, total=total)


@router.get(
    "/devices", response_model=list[CalledDevice], responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE)
)
async def get_called_devices(
    hassette: HassetteDep,
    telemetry: TelemetryDep,
    search: SearchQuery = None,
    since: SinceQuery = None,
) -> list[CalledDevice]:
    """Return each matching device that had a call, with its call count, most recently called first."""
    return await find_called_devices(hassette, telemetry, since=since, search=search)


async def find_called_devices(
    hassette: "Hassette", telemetry: "TelemetryQueryService", *, since: float | None, search: str | None
) -> list[CalledDevice]:
    """Name every called target from Home Assistant's current states and keep those matching ``search``.

    No search, or a blank one, keeps them all.
    """
    needle = (search or "").strip().casefold()
    states = hassette.state_proxy.states
    devices: list[CalledDevice] = []
    for row in await telemetry.get_called_targets(since=since):
        kind, target_id = row["target_kind"], row["target_id"]
        name = friendly_name(states, target_id) if kind == "entity" else None
        folded = target_id.casefold()
        if not any(needle in text for text in (folded, folded.replace("_", " "), (name or "").casefold())):
            continue
        devices.append(
            CalledDevice(
                kind=kind,
                id=target_id,
                name=name,
                call_count=row["call_count"],
                last_called_ts=row["last_called_ts"],
            )
        )
    return devices


def friendly_name(states: "Mapping[str, HassStateDict]", entity_id: str) -> str | None:
    """The entity's ``friendly_name``, or None when it has none or isn't in ``states``."""
    state = states.get(entity_id)
    if state is None:
        return None
    name = state["attributes"].get("friendly_name")
    return None if name is None else str(name)
