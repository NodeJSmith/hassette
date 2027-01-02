"""What Home Assistant knows about entities, for the web UI: their names, and one's history."""

import asyncio
from typing import TYPE_CHECKING, Annotated

import aiohttp
from fastapi import APIRouter, Query
from hassette_wire import EntityHistoryResponse, EntityHistoryState, EntityNamesResponse, ProblemCode
from pydantic import AfterValidator
from whenever import Instant

from hassette.exceptions import (
    CommandNotSentError,
    EntityNotFoundError,
    HttpRequestError,
    ResponseLostError,
    ResponseTimeoutError,
)
from hassette.utils.hass_utils import valid_entity_id
from hassette.web.dependencies import HassetteDep
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.mappers import entity_history_state_from

if TYPE_CHECKING:
    from hassette import Hassette

router = APIRouter(prefix="/entities", tags=["entities"])

HISTORY_DEFAULT_WINDOW_SECONDS = 300
HISTORY_MAX_WINDOW_SECONDS = 3600
HISTORY_DEADLINE_SECONDS = 10
"""Bounds the whole read, retries included, so an opened row gets an answer."""

AROUND_MAX_TS = 4_102_444_800
"""2100-01-01, so a nonsense ``around`` is rejected rather than overflowing the time conversion."""


@router.get("/names", response_model=EntityNamesResponse)
async def entity_names(hassette: HassetteDep) -> EntityNamesResponse:
    """Return the friendly name of every entity that has one, from the states Hassette holds."""
    names = {}
    for entity_id, state in hassette.state_proxy.states.items():
        friendly_name = state.get("attributes", {}).get("friendly_name")
        if isinstance(friendly_name, str) and friendly_name:
            names[entity_id] = friendly_name
    return EntityNamesResponse(names=names)


def require_entity_id(value: str) -> str:
    """Accept one entity id. This also keeps a comma, which asks Home Assistant for several, out of the request."""
    if not valid_entity_id(value):
        raise ValueError("not an entity id")
    return value


@router.get(
    "/{entity_id}/history",
    response_model=EntityHistoryResponse,
    responses=problem_responses(ProblemCode.HOME_ASSISTANT_UNAVAILABLE),
)
async def entity_history(
    entity_id: Annotated[str, AfterValidator(require_entity_id)],
    hassette: HassetteDep,
    around: Annotated[float, Query(ge=0, le=AROUND_MAX_TS, description="The moment, in Unix seconds.")],
    window: Annotated[
        float, Query(gt=0, le=HISTORY_MAX_WINDOW_SECONDS, description="Seconds to include on each side.")
    ] = HISTORY_DEFAULT_WINDOW_SECONDS,
) -> EntityHistoryResponse:
    """Return the states an entity held around a moment, read from Home Assistant.

    Answers ``home_assistant_unavailable`` when the history can't be read: Home Assistant is unreachable, errors,
    or doesn't serve history. An answer with no states means it has nothing for that time.
    """
    start_ts, end_ts = around - window, around + window
    states = await read_states(hassette, entity_id, start_ts, end_ts)
    return EntityHistoryResponse(entity_id=entity_id, start_ts=start_ts, end_ts=end_ts, states=states)


async def read_states(hassette: "Hassette", entity_id: str, start_ts: float, end_ts: float) -> list[EntityHistoryState]:
    """Read ``entity_id``'s states between two Unix times, or raise ``home_assistant_unavailable``."""
    try:
        async with asyncio.timeout(HISTORY_DEADLINE_SECONDS):
            entries = await hassette.api.get_history(
                entity_id,
                start_time=Instant.from_timestamp(start_ts).to_tz("UTC"),
                end_time=Instant.from_timestamp(end_ts).to_tz("UTC"),
                no_attributes=True,
            )
    except (
        TimeoutError,
        CommandNotSentError,
        ResponseTimeoutError,
        ResponseLostError,
        HttpRequestError,
        EntityNotFoundError,  # any 404, which for this request means Home Assistant has no history API
        aiohttp.ClientError,  # reading the response body
        ValueError,  # an answer that isn't history: bad JSON, or rows missing fields
    ) as exc:
        raise WebApiError(ProblemCode.HOME_ASSISTANT_UNAVAILABLE, "Couldn't read history from Home Assistant") from exc
    return [entity_history_state_from(entry) for entry in entries]
