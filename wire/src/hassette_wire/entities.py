"""What the web API serves about one Home Assistant entity."""

from pydantic import BaseModel, ConfigDict


class EntityHistoryState(BaseModel):
    """One state an entity held."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    state: str
    changed_ts: float
    """When the entity changed to this state (Unix seconds). On the first entry Home Assistant may give
    ``start_ts`` instead: the state it already held then."""


class EntityHistoryResponse(BaseModel):
    """An entity's states around a moment, read from Home Assistant when asked.

    Served by ``GET /api/entities/{entity_id}/history``. Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    entity_id: str
    start_ts: float
    end_ts: float
    states: list[EntityHistoryState]
    """Oldest first, attribute-only changes mostly left out. Empty when Home Assistant has nothing for the time: its
    recorder purged it or never kept it, or no entity has this id."""
