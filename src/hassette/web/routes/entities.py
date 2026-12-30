"""What Home Assistant calls its entities, for the web UI to show in place of entity ids."""

from fastapi import APIRouter
from hassette_wire import EntityNamesResponse

from hassette.web.dependencies import HassetteDep

router = APIRouter(prefix="/entities", tags=["entities"])


@router.get("/names", response_model=EntityNamesResponse)
async def entity_names(hassette: HassetteDep) -> EntityNamesResponse:
    """Return the friendly name of every entity that has one, from the states Hassette holds."""
    names = {}
    for entity_id, state in hassette.state_proxy.states.items():
        friendly_name = state.get("attributes", {}).get("friendly_name")
        if isinstance(friendly_name, str) and friendly_name:
            names[entity_id] = friendly_name
    return EntityNamesResponse(names=names)
