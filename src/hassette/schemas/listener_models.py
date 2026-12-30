"""Pydantic models for listener (handler) telemetry DB query results."""

import json

from hassette_wire import BackpressurePolicy, ExecutionMode, SourceTier
from pydantic import BaseModel, Field, field_validator

from hassette.types.enums import DEFAULT_BACKPRESSURE_POLICY, DEFAULT_OVERLAP_MODE


class ListenerSummaryRow(BaseModel):
    """Per-listener summary returned by ``get_listener_summary()``.

    ``failed`` counts only ``'error'`` status; ``timed_out`` and ``cancelled`` are tracked separately.
    Invariant: ``successful + failed + cancelled + timed_out == total_invocations``.
    ``di_failures`` counts invocations whose dependency injection failed, regardless of status, and is not
    part of the invariant.
    """

    listener_id: int
    app_key: str
    instance_name: str
    handler_method: str
    topic: str
    debounce: float | None
    throttle: float | None
    once: int
    predicate_description: str | None
    human_description: str | None
    filters: list[str] = Field(default_factory=list)
    """One summary per caller filter, stored as a JSON array in ``listeners.filters``."""
    source_location: str
    registration_source: str | None
    source_tier: SourceTier = "app"
    immediate: int = 0
    duration: float | None = None
    entity_id: str | None = None
    mode: ExecutionMode = DEFAULT_OVERLAP_MODE
    backpressure: BackpressurePolicy = DEFAULT_BACKPRESSURE_POLICY
    """Sourced from the ``listeners.backpressure`` column; ``'block'`` (default) or ``'drop_newest'``."""
    total_invocations: int
    successful: int
    failed: int
    di_failures: int
    cancelled: int
    timed_out: int = 0
    thread_leaked: int = 0
    """Number of invocations whose sync worker thread outlived its timeout (see ``Execution.thread_leaked``).
    Aggregated from the ``executions`` table; a non-zero value flags a handler leaking worker threads.
    Mirrors the ``timed_out`` aggregate naming — the bare participle, not a ``_count`` suffix."""
    total_duration_ms: float
    avg_duration_ms: float
    min_duration_ms: float | None = None
    max_duration_ms: float | None = None
    last_invoked_at: float | None
    last_error_type: str | None
    last_error_message: str | None
    last_error_ts: float | None = None
    """Unix epoch of the most recent error or timeout within the query window, or None."""
    last_error_traceback: str | None = None
    last_error_execution_id: str | None = None
    """``execution_id`` of the most recent error or timeout within the query window, or None."""
    refused_call_count: int = 0

    @field_validator("filters", mode="before")
    @classmethod
    def decode_filters(cls, value: object) -> object:
        """Parse the stored JSON array."""
        return json.loads(value) if isinstance(value, str) else value


class SlowHandlerRecord(BaseModel):
    """Slow handler invocation returned by ``get_slow_handlers()``."""

    app_key: str
    handler_method: str
    topic: str
    execution_start_ts: float
    duration_ms: float
    source_tier: SourceTier
