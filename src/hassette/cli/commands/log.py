"""Log-related CLI commands: recent log entries, and one execution's detail (record, API writes, logs)."""

from typing import Any

from hassette_wire import CausingWrite, Execution, ExecutionDetailResponse, LogEntry

import hassette.cli.output as cli_output
from hassette.cli.client import execution_path, make_client, parse_wire_list, query_params
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContextParam
from hassette.cli.formatters import (
    EMPTY_VALUE,
    fmt_date_clock,
    fmt_duration_ms,
    fmt_log_author,
    fmt_log_location,
    fmt_log_message,
    fmt_relative_time,
    fmt_value_change,
)
from hassette.cli.types import (
    AppKeyArg,
    AroundArg,
    AuthorArg,
    InstanceArg,
    LevelArg,
    LimitArg,
    SinceArg,
    WindowArg,
    left_out_hint,
    window_bounds,
)
from hassette.schemas.query_constants import MAX_LOG_LIMIT

API_WRITES_TRUNCATED_MESSAGE = "{shown} API writes shown; more were omitted. Raise --limit to see them."

EXECUTION_NOT_FOUND_MESSAGE = (
    "Execution record not found: not recorded yet (rows are written in batches) or removed by "
    "retention; retry in a few seconds."
)

LOG_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("timestamp", "When", formatter=fmt_relative_time),
    cli_output.Column("level", "Level"),
    cli_output.Column("author", "Author", formatter=fmt_log_author),
    cli_output.Column("app_key", "App"),
    cli_output.Column("instance_name", "Instance"),
    cli_output.Column("func_name", "Function"),
    cli_output.Column("message", "Message", wrap=True, overflow="fold", row_formatter=fmt_log_message),
]

WINDOW_LOG_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("timestamp", "When", formatter=fmt_date_clock),
    *LOG_COLUMNS[1:],
]
"""``LOG_COLUMNS`` with the time of each line, for a listing of a window rather than of what just happened."""

EXECUTION_LOG_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("timestamp", "When", formatter=fmt_relative_time),
    cli_output.Column("level", "Level"),
    cli_output.Column("author", "Author", formatter=fmt_log_author),
    cli_output.Column("func_name", "Function"),
    cli_output.Column("lineno", "Location", row_formatter=fmt_log_location),
    cli_output.Column("message", "Message", wrap=True, overflow="fold", row_formatter=fmt_log_message),
]


def fmt_write_target(target: dict[str, list[str]] | None) -> str:
    """A write's target ids: bare entity ids, other keys prefixed with their name; ``—`` when there is none."""
    if not target:
        return EMPTY_VALUE
    parts: list[str] = []
    for key, ids in target.items():
        joined = ", ".join(ids)
        parts.append(joined if key == "entity_id" else f"{key}: {joined}")
    return "; ".join(parts)


API_WRITE_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("sent_ts", "Sent", formatter=fmt_relative_time),
    cli_output.Column("kind", "Kind"),
    cli_output.Column("operation", "Operation"),
    cli_output.Column("target", "Target", wrap=True, overflow="fold", formatter=fmt_write_target),
    cli_output.Column("outcome", "Outcome"),
    cli_output.Column("error_code", "Error"),
]


def cmd_log(
    app: AppKeyArg = None,
    instance: InstanceArg = None,
    since: SinceArg = None,
    around: AroundArg = None,
    window: WindowArg = None,
    limit: LimitArg = None,
    author: AuthorArg = None,
    level: LevelArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show recent log entries, or those around a moment, newest first (GET /api/logs/recent)."""
    client = make_client(ctx)
    if instance is not None and app is None:
        client.error_usage("--instance requires --app")
    in_window = around is not None or window is not None
    if in_window and since is not None:
        client.error_usage("--since can't be combined with --around or --window")

    until: float | None = None
    if in_window:
        since, until = window_bounds(around, window)
        # The newest lines fill the limit first, so a low one would leave out the start of the window.
        limit = MAX_LOG_LIMIT if limit is None else limit
    raw: list[Any] = client.get(
        "/api/logs/recent",
        list,
        params=query_params(
            app_key=app,
            instance_name=None if app is None else client.known_instance_or_none(app, instance),
            since=since,
            until=until,
            limit=limit,
            author=author,
            level=level,
        ),
    )
    entries = parse_wire_list(LogEntry, raw)
    if until is not None and entries and entries[0].timestamp > until:
        client.error_usage("This server is too old for --around. Upgrade Hassette there, or use --since")
    cli_output.render_table(entries, WINDOW_LOG_COLUMNS if in_window else LOG_COLUMNS, json_mode=ctx.json_mode)
    if in_window and entries and len(entries) == limit:
        start = fmt_date_clock(entries[-1].timestamp)
        fix = left_out_hint(can_raise_limit=len(entries) < MAX_LOG_LIMIT, app=app)
        cli_output.stderr_console.print(
            f"Lines before {start} may have been left out. {fix}", highlight=False, markup=False
        )


def cmd_execution(
    execution_id: str,
    limit: LimitArg = None,
    author: AuthorArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show an execution's summary, its trigger, the API writes it made, and its logs.

    Reads GET /api/executions/{execution_id}. ``--limit`` caps the writes and the logs separately, and
    ``--author`` filters the logs only. ``--json`` prints the response as served; its ``execution`` is null
    while the record isn't written yet.
    """
    client = make_client(ctx)

    detail = client.get(
        execution_path(execution_id),
        ExecutionDetailResponse,
        params=query_params(limit=limit, author=author),
    )

    if ctx.json_mode:
        cli_output.render_detail_dict(detail.model_dump(mode="json"), "Execution", json_mode=True)
        return

    if detail.execution is not None:
        cli_output.render_detail_dict(execution_summary(detail.execution), "Execution", json_mode=False)
    else:
        cli_output.stderr_console.print(EXECUTION_NOT_FOUND_MESSAGE, highlight=False)
    if detail.api_writes:
        cli_output.render_table(detail.api_writes, API_WRITE_COLUMNS, json_mode=False)
    if detail.api_writes_truncated:
        cli_output.stderr_console.print(
            API_WRITES_TRUNCATED_MESSAGE.format(shown=len(detail.api_writes)), highlight=False
        )
    cli_output.render_table(detail.logs, EXECUTION_LOG_COLUMNS, json_mode=False)


def execution_summary(execution: Execution) -> dict[str, Any]:
    """The human-mode summary block: outcome and timing, plus a Trigger section for handler runs."""
    summary: dict[str, Any] = {
        "kind": execution.kind,
        "status": execution.status,
        "started": fmt_relative_time(execution.execution_start_ts),
        "duration": fmt_duration_ms(execution.duration_ms),
    }
    if execution.trigger_mode is not None:
        summary["trigger_mode"] = execution.trigger_mode
    if (error := fmt_error(execution)) is not None:
        summary["error"] = error
    trigger = execution.trigger
    if trigger is not None:
        summary["trigger"] = {
            "topic": trigger.topic,
            "entity": trigger.entity_id,
            "change": fmt_value_change(trigger.old_value, trigger.new_value),
            "context_id": trigger.context_id,
            "parent_id": trigger.parent_id,
            "origin": trigger.origin,
            "caused_by": fmt_caused_by(trigger.caused_by) if trigger.caused_by is not None else None,
        }
    return summary


def fmt_error(execution: Execution) -> str | None:
    """``Type: message``, or the type alone when there is no message; ``None`` for a run with no error."""
    if execution.error_type is None:
        return None
    message = execution.error_message
    return f"{execution.error_type}: {message}" if message else execution.error_type


def fmt_caused_by(caused_by: CausingWrite) -> str:
    """Which app's write fired the run: ``app/instance kind operation (execution id)``."""
    text = f"{caused_by.app_key}/{caused_by.instance_name} {caused_by.kind}"
    if caused_by.operation is not None:
        text += f" {caused_by.operation}"
    if caused_by.execution_id is not None:
        text += f" (execution {caused_by.execution_id})"
    return text
