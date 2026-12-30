"""Models for what Hassette counted about itself: records it lost and code of its own that failed."""

from pydantic import BaseModel, ConfigDict

from hassette_wire.enums import OpenHassettePart
from hassette_wire.literals import OpenShownCounterKind


class CounterTotal(BaseModel):
    """One counter, what it means, and how far it went up in the requested range."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    counter: str
    """Stable id of the counter, matching ``CounterSlice.counter``."""
    part: OpenHassettePart
    """The part of Hassette it belongs to, as shown to users."""
    name: str
    """What is lost, as shown to users. Counters that lose the same thing for different reasons share it."""
    meaning: str
    """What the loss means for the reader."""
    reason: str
    """Why this counter goes up."""
    kind: OpenShownCounterKind
    count: int


class CounterSlice(BaseModel):
    """What one counter went up by in one 5-minute slice of one session."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    counter: str
    session_id: int
    slice_start: float
    count: int
    first_ts: float
    """When the counter first went up in this slice."""
    last_ts: float
    """When the counter last went up in this slice."""


class CounterHistoryResponse(BaseModel):
    """What Hassette counted about itself, served by ``GET /api/diagnostics/counters``."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    counters: list[CounterTotal]
    """Every loss and failure counter, those at zero included."""
    slices: list[CounterSlice]
    """The saved slices behind the counts, most recent first."""
