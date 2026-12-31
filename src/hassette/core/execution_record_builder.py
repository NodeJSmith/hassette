"""Builds unified ExecutionRecord instances for executed commands and for predicates that skip or raise."""

import json
import logging
import time
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import uuid_utils
from hassette_wire import ExecutionStatus, SourceTier

from hassette.commands import ExecuteJob, InvokeHandler
from hassette.core.execution_record import SYNTHETIC_ORIGIN, ExecutionRecord
from hassette.events.base import HassPayload
from hassette.events.hass.hass import RawStateChangePayload
from hassette.utils.exception_utils import exception_message
from hassette.utils.execution import ExecutionResult

if TYPE_CHECKING:
    from hassette.bus.listeners import Listener
    from hassette.events import AnyEvent
    from hassette.events.hass.raw import HassStateDict
    from hassette.scheduler.classes import Job

TRIGGER_VALUE_MAX_CHARS = 255
"""Cap, in code points and counting the trailing ellipsis, on a stored old/new trigger value.

Matches Home Assistant's own 255-character state limit, so a state value is never cut; only large
attribute values are.
"""

TRUNCATION_MARK = "…"

LOGGER = logging.getLogger(__name__)

_MISSING = object()
"""Sentinel for a state or attribute key that is absent, as opposed to an explicit JSON null."""


class TriggerRecordFields(TypedDict):
    """``ExecutionRecord``'s ``trigger_*`` keyword arguments for a handler run, built by :func:`summarize_trigger`."""

    trigger_context_id: str | None
    trigger_origin: str | None
    trigger_parent_id: str | None
    trigger_topic: str | None
    trigger_entity_id: str | None
    trigger_old_value: str | None
    trigger_new_value: str | None


def build_execution_record(
    cmd: InvokeHandler | ExecuteJob,
    result: ExecutionResult,
    execution_start_ts: float,
    execution_id: str,
    *,
    session_id: int | None,
) -> ExecutionRecord:
    """Build a unified ExecutionRecord from the execution result and command.

    session_id is set to None if the session hasn't been created yet (pre-Phase 1).
    The actual session_id is injected at drain time in persist_batch.

    Args:
        cmd: The originating command.
        result: The execution result with timing and error info.
        execution_start_ts: Unix timestamp when execution began.
        execution_id: UUIDv7 string for this execution instance.
        session_id: The current session ID, or None if not yet created.
    """
    # `result.status` is only `None` before `track_execution()` (or the CANCELLED default
    # `_execute()` seeds before entering it) assigns a real value — every caller of
    # `build_execution_record()` does so after that assignment has happened. This is a runtime
    # contract violation, not a type-exhaustiveness guard — a direct call with an unpopulated
    # result is a real gap in the invariant, not an impossible-in-principle branch. Raise
    # explicitly rather than silently coalescing to a fallback status, so it surfaces
    # immediately instead of miscategorizing an execution's outcome.
    if result.status is None:
        raise RuntimeError("ExecutionResult.status must be populated before building a record")

    match cmd:
        case InvokeHandler():
            return ExecutionRecord(
                kind="handler",
                listener_id=cmd.listener_id,
                job_id=None,
                session_id=session_id,
                execution_start_ts=execution_start_ts,
                duration_ms=result.duration_ms,
                status=result.status,
                app_key=cmd.listener.identity.app_key,
                source_tier=cmd.source_tier,
                is_di_failure=result.is_di_failure,
                thread_leaked=result.thread_leaked,
                error_type=result.error_type,
                error_message=result.error_message,
                error_traceback=result.error_traceback,
                execution_id=execution_id,
                **summarize_trigger(cmd.event, cmd.listener, is_synthetic=cmd.is_synthetic),
            )
        case ExecuteJob():
            return ExecutionRecord(
                kind="job",
                listener_id=None,
                job_id=cmd.job_db_id,
                session_id=session_id,
                execution_start_ts=execution_start_ts,
                duration_ms=result.duration_ms,
                status=result.status,
                app_key=cmd.job.app_key,
                source_tier=cmd.source_tier,
                is_di_failure=result.is_di_failure,
                thread_leaked=result.thread_leaked,
                error_type=result.error_type,
                error_message=result.error_message,
                error_traceback=result.error_traceback,
                execution_id=execution_id,
                trigger_mode=cmd.trigger_mode,
            )


def build_predicate_error_record(
    *,
    kind: Literal["handler", "job"],
    listener_id: int | None,
    job_id: int | None,
    app_key: str,
    source_tier: SourceTier,
    session_id: int | None,
    start_ts: float,
    exc: Exception,
    error_traceback: str,
    execution_id: str,
    trigger_fields: TriggerRecordFields | None = None,
) -> ExecutionRecord:
    """Build the 'error' ExecutionRecord for a listener or job whose predicate raised, so its handler never ran.

    The duration is the time from ``start_ts`` to this call.

    Args:
        kind: 'handler' for a listener's predicate, 'job' for a scheduled job's.
        listener_id: The listener's database ID, or None for a job.
        job_id: The job's database ID, or None for a listener.
        app_key: The app key that owns the listener or job.
        source_tier: Whether the listener or job belongs to a user app or the framework.
        session_id: The current session ID, or None if not yet created.
        start_ts: Unix timestamp when predicate evaluation began.
        exc: The exception the predicate raised.
        error_traceback: ``exc``'s formatted traceback, which the caller also passes to its error handler.
        execution_id: UUIDv7 string for this execution instance.
        trigger_fields: The triggering event's summary from :func:`summarize_trigger`, or None for a job.
    """
    # Widened to Any: pyright rejects unpacking a union of the TypedDict and an empty dict.
    trigger_kwargs: dict[str, Any] = {**trigger_fields} if trigger_fields is not None else {}
    return ExecutionRecord(
        kind=kind,
        listener_id=listener_id,
        job_id=job_id,
        session_id=session_id,
        execution_start_ts=start_ts,
        duration_ms=(time.time() - start_ts) * 1000,
        status=ExecutionStatus.ERROR,
        app_key=app_key,
        source_tier=source_tier,
        error_type=type(exc).__name__,
        error_message=exception_message(exc),
        error_traceback=error_traceback,
        execution_id=execution_id,
        **trigger_kwargs,
    )


def build_skipped_job_record(job: "Job", *, session_id: int | None) -> ExecutionRecord:
    """Build the 'skipped' ExecutionRecord for a job whose predicate returned False.

    A skip has no meaningful invocation to time, so ``duration_ms`` is 0.0; average, min and max
    job durations leave skipped runs out (see ``ran_duration_sql`` in ``database/queries/helpers.py``).

    Args:
        job: The job whose predicate returned False.
        session_id: The current session ID, or None if not yet created.
    """
    return ExecutionRecord(
        kind="job",
        listener_id=None,
        job_id=job.db_id,
        session_id=session_id,
        execution_start_ts=time.time(),
        duration_ms=0.0,
        status=ExecutionStatus.SKIPPED,
        app_key=job.app_key,
        source_tier=job.source_tier,
        execution_id=str(uuid_utils.uuid7()),
    )


def summarize_trigger(event: "AnyEvent", listener: "Listener", *, is_synthetic: bool) -> TriggerRecordFields:
    """Summarize which event, entity and value change fired ``listener``. Never raises.

    The event's id, origin, parent id and topic are read directly. The entity and old/new values
    depend on the payload's shape, so a failure there leaves only those three None and is logged,
    without the event's values, once per failed row instead of failing the run.

    A row whose event was built from the cached state (``is_synthetic``: an immediate-fire run, or a
    predicate that raised on an immediate fire or a duration fire-time recheck) keeps the event's real
    context but is labelled with ``SYNTHETIC_ORIGIN``, since Home Assistant didn't send that event.
    """
    payload = event.payload
    fields: TriggerRecordFields = {
        "trigger_context_id": payload.event_id or None,
        "trigger_origin": SYNTHETIC_ORIGIN if is_synthetic else payload.origin,
        "trigger_parent_id": payload.context.parent_id if isinstance(payload, HassPayload) else None,
        "trigger_topic": str(event.topic),
        "trigger_entity_id": None,
        "trigger_old_value": None,
        "trigger_new_value": None,
    }
    try:
        entity_id, old_value, new_value = extract_change(event, listener)
    except Exception:
        LOGGER.exception("Failed to summarize the triggering event for %s; entity and values left empty", listener)
        return fields
    return {**fields, "trigger_entity_id": entity_id, "trigger_old_value": old_value, "trigger_new_value": new_value}


def extract_change(event: "AnyEvent", listener: "Listener") -> tuple[str | None, str | None, str | None]:
    """The event's ``(entity_id, old_value, new_value)``; may raise on an unexpected payload shape.

    Values come from a state-change payload: the state, or the listener's tracked attribute.
    """
    payload = event.payload
    if not isinstance(payload, HassPayload):
        return None, None, None
    data = payload.data
    if not isinstance(data, RawStateChangePayload):
        return payload.entity_id, None, None
    attribute = listener.entity_watch.attribute if listener.entity_watch is not None else None
    return payload.entity_id, tracked_value(data.old_state, attribute), tracked_value(data.new_state, attribute)


def tracked_value(state: "HassStateDict | None", attribute: str | None) -> str | None:
    """The state value, or ``attribute`` under ``attributes``, as a capped display string.

    None when the state or attribute is missing; an explicit JSON null is ``"null"``.
    """
    if state is None:
        return None
    if attribute is None:
        value: Any = state.get("state", _MISSING)
    else:
        attributes = state.get("attributes") or {}
        value = attributes.get(attribute, _MISSING)
    if value is _MISSING:
        return None
    return format_trigger_value(value)


def format_trigger_value(value: Any) -> str:
    """Strings as-is, anything else as compact JSON; cut to ``TRIGGER_VALUE_MAX_CHARS`` with a trailing ``…``."""
    return format_display_value(value, TRIGGER_VALUE_MAX_CHARS)


def format_display_value(value: Any, max_chars: int) -> str:
    """Strings as-is, anything else as compact JSON; cut to ``max_chars`` code points with a trailing ``…``.

    ``default=str`` renders values JSON can't encode by their ``str()``, so a ``SecretStr`` stores masked.
    """
    text = (
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    )
    if len(text) <= max_chars:
        return text
    return text[: max_chars - len(TRUNCATION_MARK)] + TRUNCATION_MARK
