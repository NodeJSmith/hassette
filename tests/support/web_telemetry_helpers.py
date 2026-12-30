"""Reusable factory functions for telemetry test data (executions, listeners, logs)."""

from typing import Literal

from hassette_wire import (
    ActivityFeedEntry,
    ApiWrite,
    ApiWriteKind,
    ApiWriteOutcome,
    BackpressurePolicy,
    Execution,
    ExecutionDetailResponse,
    ExecutionMode,
    ExecutionStatus,
    ExecutionTrigger,
    ListenerMiss,
    ListenerMissReason,
    ListenerSummary,
    LogAuthor,
    LogEntry,
    SourceTier,
)

from hassette.schemas.listener_models import ListenerSummaryRow
from hassette.testing.config import DEFAULT_TEST_APP_KEY, DEFAULT_TEST_INSTANCE_NAME, TEST_EPOCH_B, TEST_SOURCE_LOCATION
from hassette.types.enums import DEFAULT_BACKPRESSURE_POLICY, DEFAULT_OVERLAP_MODE


def make_activity_feed_entry(
    row_id: str = "h-1",
    status: ExecutionStatus = ExecutionStatus.SUCCESS,
    timestamp: float = TEST_EPOCH_B,
    app_key: str = DEFAULT_TEST_APP_KEY,
    handler_id: int = 1,
    handler_name: str = "on_state_change",
    duration_ms: float | None = 12.5,
    error_type: str | None = None,
    kind: str = "handler",
) -> ActivityFeedEntry:
    """Build an ActivityFeedEntry with sensible defaults."""
    return ActivityFeedEntry(
        row_id=row_id,
        status=status,
        timestamp=timestamp,
        app_key=app_key,
        handler_id=handler_id,
        handler_name=handler_name,
        duration_ms=duration_ms,
        error_type=error_type,
        kind=kind,  # pyright: ignore[reportArgumentType]
    )


def make_listener_summary_row(
    listener_id: int = 1,
    app_key: str = DEFAULT_TEST_APP_KEY,
    handler_method: str = "on_light_change",
    topic: str = "state_changed.light.kitchen",
    debounce: float | None = None,
    throttle: float | None = None,
    once: int = 0,
    predicate_description: str | None = None,
    human_description: str | None = None,
    source_location: str = TEST_SOURCE_LOCATION,
    registration_source: str | None = None,
    source_tier: SourceTier = "app",
    immediate: int = 0,
    duration: float | None = None,
    entity_id: str | None = None,
    mode: ExecutionMode = DEFAULT_OVERLAP_MODE,
    backpressure: BackpressurePolicy = DEFAULT_BACKPRESSURE_POLICY,
    total_invocations: int = 0,
    successful: int = 0,
    failed: int = 0,
    di_failures: int = 0,
    cancelled: int = 0,
    timed_out: int = 0,
    thread_leaked: int = 0,
    total_duration_ms: float = 0.0,
    avg_duration_ms: float = 0.0,
    min_duration_ms: float | None = None,
    max_duration_ms: float | None = None,
    last_invoked_at: float | None = None,
    last_error_type: str | None = None,
    last_error_message: str | None = None,
    last_error_traceback: str | None = None,
) -> ListenerSummaryRow:
    """Build a ListenerSummaryRow with sensible defaults.

    ``ListenerSummaryRow`` is what ``get_listener_summary()`` returns — the DB-side model routes
    consume. For the response-side model the routes emit, see ``make_listener_summary``.
    """
    return ListenerSummaryRow(
        listener_id=listener_id,
        app_key=app_key,
        instance_name=DEFAULT_TEST_INSTANCE_NAME,
        handler_method=handler_method,
        topic=topic,
        debounce=debounce,
        throttle=throttle,
        once=once,
        predicate_description=predicate_description,
        human_description=human_description,
        source_location=source_location,
        registration_source=registration_source,
        source_tier=source_tier,
        immediate=immediate,
        duration=duration,
        entity_id=entity_id,
        mode=mode,
        backpressure=backpressure,
        total_invocations=total_invocations,
        successful=successful,
        failed=failed,
        di_failures=di_failures,
        cancelled=cancelled,
        timed_out=timed_out,
        thread_leaked=thread_leaked,
        total_duration_ms=total_duration_ms,
        avg_duration_ms=avg_duration_ms,
        min_duration_ms=min_duration_ms,
        max_duration_ms=max_duration_ms,
        last_invoked_at=last_invoked_at,
        last_error_type=last_error_type,
        last_error_message=last_error_message,
        last_error_traceback=last_error_traceback,
    )


def make_listener_summary(
    listener_id: int = 1,
    app_key: str = DEFAULT_TEST_APP_KEY,
    topic: str = "light.kitchen",
    listener_kind: str = "state change",
    handler_method: str = "on_light_change",
    total_invocations: int = 10,
    successful: int = 9,
    failed: int = 1,
    avg_duration_ms: float = 25.0,
    last_invoked_at: float | None = TEST_EPOCH_B,
    last_error_type: str | None = None,
    last_error_message: str | None = None,
    target: str | None = None,
) -> ListenerSummary:
    """Build a ListenerSummary with sensible defaults."""
    return ListenerSummary(
        listener_id=listener_id,
        app_key=app_key,
        instance_name=DEFAULT_TEST_INSTANCE_NAME,
        topic=topic,
        listener_kind=listener_kind,  # pyright: ignore[reportArgumentType]
        handler_method=handler_method,
        total_invocations=total_invocations,
        successful=successful,
        failed=failed,
        di_failures=0,
        cancelled=0,
        avg_duration_ms=avg_duration_ms,
        last_invoked_at=last_invoked_at,
        last_error_type=last_error_type,
        last_error_message=last_error_message,
        target=target,
    )


def make_execution(
    kind: Literal["handler", "job"] = "handler",
    execution_start_ts: float = TEST_EPOCH_B,
    duration_ms: float = 12.5,
    status: ExecutionStatus = ExecutionStatus.SUCCESS,
    error_type: str | None = None,
    error_message: str | None = None,
    execution_id: str | None = None,
    listener_id: int | None = None,
    job_id: int | None = None,
    trigger: ExecutionTrigger | None = None,
) -> Execution:
    """Build an Execution with sensible defaults."""
    return Execution(
        kind=kind,
        execution_start_ts=execution_start_ts,
        duration_ms=duration_ms,
        status=status,
        error_type=error_type,
        error_message=error_message,
        execution_id=execution_id,
        listener_id=listener_id,
        job_id=job_id,
        trigger=trigger,
    )


def make_listener_miss(
    reason: ListenerMissReason = "filter",
    filter: str | None = "→ on",
    *,
    count: int = 3,
    hour_ts: float = TEST_EPOCH_B - TEST_EPOCH_B % 3600,
    first_ts: float = TEST_EPOCH_B - 60,
    last_ts: float = TEST_EPOCH_B,
    trigger: ExecutionTrigger | None = None,
) -> ListenerMiss:
    """Build a ListenerMiss with sensible defaults: three ``light.kitchen`` events rejected by ``→ on``."""
    return ListenerMiss(
        hour_ts=hour_ts,
        reason=reason,
        filter=filter,
        count=count,
        first_ts=first_ts,
        last_ts=last_ts,
        trigger=trigger
        if trigger is not None
        else ExecutionTrigger(
            topic="hass.event.state_changed", entity_id="light.kitchen", old_value="off", new_value="dim"
        ),
    )


def make_log_entry(
    id: int = 1,
    seq: int = 1,
    timestamp: float = TEST_EPOCH_B,
    level: str = "INFO",
    logger_name: str = "hassette.app.test_app",
    func_name: str | None = "on_state_change",
    file_name: str | None = None,
    lineno: int | None = 42,
    message: str = "Handler invoked",
    exc_info: str | None = None,
    stack: str | None = None,
    app_key: str | None = DEFAULT_TEST_APP_KEY,
    execution_id: str | None = None,
    instance_name: str | None = None,
    author: LogAuthor | None = "app",
) -> LogEntry:
    """Build a LogEntry with sensible defaults."""
    return LogEntry(
        id=id,
        seq=seq,
        timestamp=timestamp,
        level=level,  # pyright: ignore[reportArgumentType]
        logger_name=logger_name,
        func_name=func_name,
        file_name=file_name,
        lineno=lineno,
        message=message,
        exc_info=exc_info,
        stack=stack,
        app_key=app_key,
        execution_id=execution_id,
        instance_name=instance_name,
        author=author,
    )


def make_api_write(
    write_id: str = "write-1",
    *,
    kind: ApiWriteKind = "call_service",
    operation: str | None = "light.turn_on",
    target: dict[str, list[str]] | None = None,
    data: str | None = None,
    outcome: ApiWriteOutcome = "success",
    error_code: str | None = None,
    error_message: str | None = None,
    context_id: str | None = None,
    sent_ts: float = TEST_EPOCH_B,
    resolved_ts: float | None = TEST_EPOCH_B,
    execution_id: str | None = None,
    app_key: str = DEFAULT_TEST_APP_KEY,
    instance_name: str = DEFAULT_TEST_INSTANCE_NAME,
) -> ApiWrite:
    """Build an ApiWrite with sensible defaults (a successful ``light.turn_on`` on ``light.kitchen``)."""
    return ApiWrite(
        write_id=write_id,
        app_key=app_key,
        instance_name=instance_name,
        execution_id=execution_id,
        kind=kind,
        operation=operation,
        target=target if target is not None else {"entity_id": ["light.kitchen"]},
        data=data,
        outcome=outcome,
        error_code=error_code,
        error_message=error_message,
        context_id=context_id,
        sent_ts=sent_ts,
        resolved_ts=resolved_ts,
    )


def make_execution_detail_response(
    *,
    execution: Execution | None = None,
    api_writes: list[ApiWrite] | None = None,
    api_writes_truncated: bool = False,
    logs: list[LogEntry] | None = None,
    logs_truncated: bool = False,
    retention_expired: bool = False,
) -> ExecutionDetailResponse:
    """Build an ExecutionDetailResponse; ``logs`` defaults to one entry, ``api_writes`` to none."""
    return ExecutionDetailResponse(
        execution=execution,
        api_writes=api_writes or [],
        api_writes_truncated=api_writes_truncated,
        logs=logs if logs is not None else [make_log_entry()],
        logs_truncated=logs_truncated,
        retention_expired=retention_expired,
    )
