"""Pydantic model for rows of the ``blocking_events`` table."""

from hassette_wire import BlockingTier, SourceTier, StackFrame
from pydantic import BaseModel

from hassette.types.types import BlockingAttributionReason


class BlockingEvent(BaseModel):
    """A single blocking event row from the ``blocking_events`` table.

    Written by ``TelemetryRepository.insert_blocking_event`` for every detected
    Tier 1 (watchdog) or Tier 2 (monkeypatch) event. ``app_key`` is nullable so
    unresolved (framework-attributed) owners are recorded, not dropped.
    """

    session_id: int | None
    """Session that was running when the event was detected. None when no session exists yet."""

    app_key: str | None
    """App key of the owner, or ``None`` for unresolved/framework stalls."""

    instance_name: str | None

    execution_id: str | None
    """UUIDv7 execution that froze the loop. None when no marker was live (Tier 2 off-handler)."""

    tier: BlockingTier
    """``'watchdog'`` for Tier 1 events; ``'monkeypatch'`` for Tier 2 events."""

    primitive: str | None
    """Blocking primitive name (Tier 2 only, e.g. ``'time.sleep'``). None for Tier 1."""

    source_location: str | None
    """Call-site location string (Tier 2) or loop-thread stack text (Tier 1, when captured)."""

    stall_duration_ms: float | None
    """Stall duration in milliseconds (Tier 1 only). None for Tier 2 events."""

    detected_ts: float
    """Unix epoch seconds when the event was detected (``time.time()``)."""

    source_tier: SourceTier
    """``'app'`` when ``app_key`` is set; ``'framework'`` otherwise. Coarser than ``reason``, which
    splits the ``'framework'`` case into genuinely-unowned (``reason='framework'``) vs
    attribution-withheld (``reason='displaced'``). Kept for backward compatibility with pre-``reason``
    rows and existing queries; new code should prefer ``reason``."""

    reason: BlockingAttributionReason | None = None
    """Why the attribution is what it is. ``'attributed'`` — ``app_key`` names the task that
    actually blocked. ``'framework'`` — no execution was bound (genuine framework/gap block).
    ``'displaced'`` — an execution was bound but a *different* task was frozen on the loop, so
    ``app_key`` was withheld (NULL) rather than blaming the wrong app. ``None`` for rows written
    before migration 007."""

    frames: list[StackFrame] | None = None
    """Captured stack frames, innermost first (Tier 1: the loop-thread stack; Tier 2: the caller
    frame). ``None`` when no stack was captured or the row predates migration 013."""
