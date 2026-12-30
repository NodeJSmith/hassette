"""Log query endpoints."""

import logging
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Query, Request
from hassette_wire import (
    LogCountGroup,
    LogCounts,
    LogEntry,
    LogLevelRequest,
    LogLevelResponse,
    LogPage,
    ProblemCode,
    QueryLogSort,
)

from hassette.exceptions import InvalidLogCursorError
from hassette.schemas.query_constants import LOG_PAGE_DEFAULT_LIMIT, RECENT_LOGS_DEFAULT_LIMIT
from hassette.web.dependencies import (
    VALID_LOG_LEVEL_NAMES,
    AuthorQuery,
    InstanceNameQuery,
    SinceQuery,
    TelemetryDep,
    is_log_level,
)
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.utils import peer_address_or_unknown

LOGGER = logging.getLogger(__name__)

RECENT_LOGS_LIMIT_CAP = 2000
"""Upper bound a client may request via the `limit` query parameter of `/logs/recent` and `/logs`."""

UntilQuery = Annotated[float | None, Query(allow_inf_nan=False, description="Only records at or before this time.")]
LogAppKeyQuery = Annotated[
    str | None, Query(description="Only this app's records. `__hassette__` selects the records no app owns.")
]
LogSearchQuery = Annotated[
    str | None,
    Query(
        max_length=500,
        description="Only records whose message, traceback, function, logger, app key or running handler or job "
        "contains this text, ignoring case.",
    ),
]

router = APIRouter(tags=["logs"])


def _validate_choice(
    value: str | None, valid: frozenset[str], param_name: str, transform: Callable[[str], str]
) -> str | None:
    """Normalize and validate an optional query param against a fixed set of choices; raises 422 if invalid."""
    if value is None:
        return None
    value = transform(value)
    if value not in valid:
        raise WebApiError(
            ProblemCode.VALIDATION_FAILED,
            f"Invalid {param_name} {value!r}. Must be one of: {', '.join(sorted(valid))}",
        )
    return value


def validate_log_level(level: str | None) -> str | None:
    """Uppercase and validate an optional ``level`` query param; raises 422 if invalid."""
    return _validate_choice(level, VALID_LOG_LEVEL_NAMES, "level", str.upper)


@router.get(
    "/logs/recent",
    response_model=list[LogEntry],
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_logs(
    telemetry: TelemetryDep,
    limit: Annotated[int, Query(ge=1, le=RECENT_LOGS_LIMIT_CAP)] = RECENT_LOGS_DEFAULT_LIMIT,
    app_key: str | None = None,
    level: Annotated[
        str | None,
        Query(
            description="Only records at this level. Without 'author', framework lines below WARNING stay excluded "
            "whatever level this asks for; pass author=all to see them."
        ),
    ] = None,
    since: SinceQuery = None,
    execution_id: str | None = None,
    author: AuthorQuery = None,
    instance_name: InstanceNameQuery = None,
) -> list[LogEntry]:
    """Return recent log records from the database with optional filtering."""
    level = validate_log_level(level)
    require_app_key_for_instance(app_key, instance_name)
    raw = await telemetry.get_log_records(
        limit=limit,
        since=since,
        app_key=app_key,
        level=level,
        execution_id=execution_id,
        author=author,
        instance_name=instance_name,
    )
    return [LogEntry.model_validate(r) for r in raw]


def require_app_key_for_instance(app_key: str | None, instance_name: str | None) -> None:
    """Raise 422 for an ``instance_name`` with no ``app_key``: instance names are only unique within an app."""
    if instance_name is not None and app_key is None:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, "instance_name requires app_key")


@router.get(
    "/logs",
    response_model=LogPage,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_log_page(
    telemetry: TelemetryDep,
    limit: Annotated[int, Query(ge=1, le=RECENT_LOGS_LIMIT_CAP)] = LOG_PAGE_DEFAULT_LIMIT,
    sort: QueryLogSort = "newest",
    cursor: Annotated[
        str | None, Query(description="The previous page's next_cursor. Send the same filters and sort with it.")
    ] = None,
    since: SinceQuery = None,
    until: UntilQuery = None,
    app_key: LogAppKeyQuery = None,
    instance_name: InstanceNameQuery = None,
    level: Annotated[list[str] | None, Query(description="Only records at one of these levels. Repeatable.")] = None,
    handler: Annotated[
        list[str] | None,
        Query(description="Only records written while a handler or job with one of these handler_method values ran."),
    ] = None,
    search: LogSearchQuery = None,
    author: AuthorQuery = None,
) -> LogPage:
    """Return one page of the log records that match the filters, however many match in all."""
    require_app_key_for_instance(app_key, instance_name)
    levels = [name for name in (validate_log_level(item) for item in level or []) if name is not None]
    try:
        rows, next_cursor, last_id = await telemetry.get_log_page(
            sort=sort,
            cursor=cursor,
            limit=limit,
            since=since,
            until=until,
            app_key=app_key,
            instance_name=instance_name,
            levels=levels,
            handlers=handler,
            search=search,
            author=author,
        )
    except InvalidLogCursorError as exc:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, str(exc)) from exc
    return LogPage(entries=[LogEntry.model_validate(row) for row in rows], next_cursor=next_cursor, last_id=last_id)


@router.get(
    "/logs/counts",
    response_model=LogCounts,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_log_counts(
    telemetry: TelemetryDep,
    since: SinceQuery = None,
    until: UntilQuery = None,
    app_key: LogAppKeyQuery = None,
    instance_name: InstanceNameQuery = None,
    search: LogSearchQuery = None,
    after_id: Annotated[int | None, Query(ge=0, description="Only records stored after this id.")] = None,
    up_to_id: Annotated[int | None, Query(ge=0, description="Only records stored up to this id.")] = None,
) -> LogCounts:
    """Count every matching log record by app, handler, level and author."""
    require_app_key_for_instance(app_key, instance_name)
    groups, last_id = await telemetry.get_log_counts(
        since=since,
        until=until,
        app_key=app_key,
        instance_name=instance_name,
        search=search,
        after_id=after_id,
        up_to_id=up_to_id,
    )
    return LogCounts(groups=[LogCountGroup.model_validate(group) for group in groups], last_id=last_id)


@router.put("/logs/level", response_model=LogLevelResponse)
async def set_log_level(
    body: LogLevelRequest,
    request: Request,
) -> LogLevelResponse:
    """Change a logger's effective level at runtime without restarting.

    The change takes effect immediately for both structlog and stdlib callers on that logger.
    """
    if not body.logger:
        raise WebApiError(ProblemCode.VALIDATION_FAILED, "logger name must not be empty")
    level_upper = body.level.upper()
    if not is_log_level(level_upper):
        raise WebApiError(
            ProblemCode.VALIDATION_FAILED,
            f"Invalid log level {body.level!r}. Must be one of: {', '.join(sorted(VALID_LOG_LEVEL_NAMES))}",
        )
    target_logger = logging.getLogger(body.logger)
    target_logger.setLevel(level_upper)
    # Read the level back rather than echoing the request, so the response reports the logger's real state.
    # The raise guards an invariant, not an input: level_upper is one of the five standard names, so
    # the effective level can only differ if something replaces logging's level handling.
    effective = logging.getLevelName(target_logger.getEffectiveLevel())
    if not is_log_level(effective):
        raise RuntimeError(f"Logger {body.logger!r} reports non-standard effective level {effective!r}")
    LOGGER.info(
        "Changed log level for %s to %s (source=%s)",
        body.logger,
        effective,
        peer_address_or_unknown(request),
    )
    return LogLevelResponse(logger=body.logger, effective_level=effective)
