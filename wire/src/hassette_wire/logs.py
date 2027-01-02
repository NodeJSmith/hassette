from pydantic import BaseModel, ConfigDict, Field

from hassette_wire.blocking import HandlerRef
from hassette_wire.literals import LogAuthor, LogLevel, OpenExecutionKind
from hassette_wire.telemetry import ApiWrite, Execution


class LogEntry(BaseModel):
    """One captured log record.

    ``id`` identifies the stored record; ``seq`` orders records emitted by one server run. ``app_key``
    and ``instance_*`` are set for records an app emitted and ``None`` for framework records.
    ``execution_*``, ``listener_id``, ``job_id`` and ``handler`` are set only for records emitted while a handler
    or job was running. ``author`` says who wrote the line: ``"app"`` for an app's own code, ``"framework"`` for
    Hassette's, including its lines about an app.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    id: int
    seq: int
    timestamp: float
    level: LogLevel
    logger_name: str
    func_name: str | None = None
    file_name: str | None = None
    """The name of the source file the line was logged from, without its directory. ``None`` for a record stored
    before file names were saved."""
    lineno: int | None = None
    message: str
    stack: str | None = None
    """The call stack the line was logged with, such as by ``stack_info=True``. ``None`` without one, and for a
    record stored before stacks were saved apart, which has it at the end of ``message``."""
    exc_info: str | None = None
    app_key: str | None = None
    execution_id: str | None = None
    instance_name: str | None = None
    author: LogAuthor | None = None
    execution_kind: OpenExecutionKind | None = None
    listener_id: int | None = None
    job_id: int | None = None
    handler: HandlerRef | None = None
    """The handler or job that was running, including one removed since. ``None`` outside a run, and while the
    run's record isn't written yet."""


class LogPage(BaseModel):
    """One page of log records, served by ``GET /api/logs``.

    Exists only for the web UI and may change with it; ``GET /api/logs/recent`` is the route for other programs.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    entries: list[LogEntry]
    next_cursor: str | None
    """Send as ``cursor``, with the same filters and sort, for the next page. ``None`` on the last page."""
    snapshot_id: int
    """The newest record id stored when the first page was read; no page of this listing holds a later one. Send it
    to ``GET /api/logs/counts`` as ``after_id`` to count what has been logged since."""


class LogCountGroup(BaseModel):
    """How many records share an app, handler, level and author."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    app_key: str | None
    """``None`` for lines no app owns."""
    handler_method: str | None
    """``None`` for lines written outside a handler or job."""
    handler_kind: OpenExecutionKind | None
    level: LogLevel
    author: LogAuthor
    count: int
    latest_timestamp: float
    """When the newest record in the group was emitted."""


class LogCounts(BaseModel):
    """Log record counts by every dimension a log view filters on, served by ``GET /api/logs/counts``.

    Exists only for the web UI and may change with it.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    groups: list[LogCountGroup]
    """Sum the groups that match a filter to get its count."""
    snapshot_id: int
    """The newest record id these counts include: ``up_to_id`` when the request gave one."""


class ExecutionDetailResponse(BaseModel):
    """One handler or job execution: its record, the API writes it made, and its log records.

    Served by ``GET /api/executions/{execution_id}``. ``api_writes`` and ``logs`` are each capped by the request's
    ``limit``.
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    execution: Execution | None
    """The execution record. None while it isn't recorded yet (records are written in batches, so it can lag the
    logs by a few seconds) or after retention removed it."""
    api_writes: list[ApiWrite]
    """The writes the execution sent to Home Assistant, oldest first."""
    api_writes_truncated: bool
    """``True`` when the execution made more writes than the request's limit; the rest are omitted."""
    logs: list[LogEntry]
    """The log records the execution emitted, oldest first."""
    logs_truncated: bool
    """``True`` when the execution emitted more records than the request's limit; the rest are omitted."""
    retention_expired: bool
    """``True`` when ``logs`` is empty and the execution is older than the server's log retention window:
    its records may have been deleted, or it may never have logged."""


class LogLevelRequest(BaseModel):
    """Request body for PUT /api/logs/level."""

    logger: str
    level: str = Field(
        description="Level name to set: DEBUG, INFO, WARNING, ERROR, or CRITICAL. Case-insensitive.",
    )


class LogLevelResponse(BaseModel):
    """Response for PUT /api/logs/level."""

    logger: str
    effective_level: LogLevel
