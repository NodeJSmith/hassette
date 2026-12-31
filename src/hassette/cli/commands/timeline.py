"""The framework timeline CLI command."""

from typing import Any

from hassette_wire import (
    TimelineAppStatus,
    TimelineBlock,
    TimelineConnection,
    TimelineEntry,
    TimelineNearMiss,
    TimelineResponse,
    TimelineRun,
    TimelineService,
    TimelineSessionEnd,
    TimelineSessionStart,
    TimelineWrite,
)

import hassette.cli.output as cli_output
from hassette.cli.client import HassetteCLIClient, make_client, query_params
from hassette.cli.commands.log import fmt_caused_by, fmt_error, fmt_write_target
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContextParam
from hassette.cli.formatters import (
    fmt_clock,
    fmt_date_clock,
    fmt_duration_s,
    fmt_handler_short,
    fmt_value_change,
    now_epoch,
)
from hassette.cli.types import AppKeyArg, AroundArg, InstanceArg, LimitArg, WindowArg, left_out_hint, window_bounds
from hassette.schemas.query_constants import MAX_QUERY_LIMIT

TIMELINE_ROW_CEILING = 5000
"""The most rows one command reads, over as many pages as that takes."""

MISS_FLUSH_SECONDS = 30
"""How long a near miss can wait in memory before it's stored: ``FLUSH_INTERVAL_SECONDS`` in
``hassette.core.listener_miss_recorder``."""

UNFLUSHED_NOTE = f"Near misses from the last {MISS_FLUSH_SECONDS} seconds may not be stored yet."

TIMELINE_PATH = "/api/timeline"

PREVIOUS_END_WORDS = {
    "clean": "stopped normally",
    "fatal": "stopped on a fatal error",
    "unclean": "ended without stopping",
}


def fmt_app(entry: TimelineEntry) -> str:
    """``app_key``, or ``app_key/instance`` where the row names an instance; empty for rows about Hassette."""
    app_key = getattr(entry, "app_key", None)
    if app_key is None:
        return ""
    instance = getattr(entry, "instance_name", None)
    return app_key if instance is None else f"{app_key}/{instance}"


def describe_run(entry: TimelineRun) -> str:
    """The handler, how it ended, its trigger, its calls and its error, and its ID if it needs a look."""
    execution = entry.run.execution
    parts = [f"{fmt_handler_short(entry.run.handler.handler_method)} {execution.status}"]
    trigger = execution.trigger
    if trigger is not None and trigger.entity_id is not None:
        change = fmt_value_change(trigger.old_value, trigger.new_value)
        parts.append(trigger.entity_id if change is None else f"{trigger.entity_id} {change}")
    for call in entry.run.calls:
        ending = "" if call.outcome == "success" else f" ({call.outcome})"
        parts.append(f"called {call.operation or call.kind} {fmt_write_target(call.target)}{ending}")
    if (hidden := entry.run.call_count - len(entry.run.calls)) > 0:
        parts.append(f"and {hidden} more calls")
    if (error := fmt_error(execution)) is not None:
        parts.append(error)
    if trigger is not None and trigger.caused_by is not None:
        parts.append(f"same context as a write by {fmt_caused_by(trigger.caused_by)}")
    needs_a_look = execution.status in ("error", "timed_out") or execution.refused_call_count > 0
    if needs_a_look and execution.execution_id is not None:
        parts.append(f"execution {execution.execution_id}")
    return "; ".join(parts)


def describe_near_miss(entry: TimelineNearMiss) -> str:
    """The handler, why it did not run, how often and when."""
    miss = entry.miss
    why = miss.reason if miss.filter is None else f"{miss.reason}: {miss.filter}"
    spread = fmt_clock(miss.last_ts)
    if miss.count > 1:
        spread = f"{fmt_clock(miss.first_ts)} to {spread}"
    return f"{fmt_handler_short(entry.handler.handler_method)} did not run ({why}); {miss.count}x, {spread}"


def describe_write(entry: TimelineWrite) -> str:
    """What was written and how it ended."""
    write = entry.write
    return f"{write.operation or write.kind} {fmt_write_target(write.target)}: {write.outcome}"


def describe_app_status(entry: TimelineAppStatus) -> str:
    """The status change, with the failure or restart reason."""
    text = f"app {entry.to_status}"
    if entry.from_status is not None:
        text = f"app {entry.from_status} → {entry.to_status}"
    notes = [note for note in (entry.exception_type, entry.needs_restart_reason) if note is not None]
    return "; ".join([text, *notes])


def describe_connection(entry: TimelineConnection) -> str:
    """The connection change and what is known about why."""
    text = f"Home Assistant connection {entry.to_status}"
    if entry.from_status is not None:
        text = f"Home Assistant connection {entry.from_status} → {entry.to_status}"
    notes = [entry.cause, None if entry.core_state is None else f"core state {entry.core_state}"]
    return "; ".join([text, *[note for note in notes if note is not None]])


def describe_block(entry: TimelineBlock) -> str:
    """Blocked or unblocked, and why."""
    return f"app {entry.to_status}" + ("" if entry.reason is None else f" ({entry.reason})")


def describe_service(entry: TimelineService) -> str:
    """The service and its status change, with the failure."""
    text = f"{entry.service} {entry.to_status}"
    if entry.error is None and entry.exception_type is None:
        return text
    return f"{text}; {entry.exception_type}: {entry.error}"


def describe_session_start(entry: TimelineSessionStart) -> str:
    """A start, with how long Hassette was down and how the previous run ended."""
    if entry.previous_end is None or entry.down_seconds is None:
        return "Hassette started"
    ended = PREVIOUS_END_WORDS.get(entry.previous_end, entry.previous_end)
    return f"Hassette started after {fmt_duration_s(entry.down_seconds)} down; the previous run {ended}"


def describe_session_end(entry: TimelineSessionEnd) -> str:
    """How the run ended."""
    match entry.end:
        case "clean":
            return "Hassette stopped"
        case "fatal":
            return f"Hassette stopped on a fatal error: {entry.error_message}"
        case "unclean":
            return "Hassette ended without stopping (the time is its last heartbeat)"
        case _:
            return f"Hassette stopped ({entry.end})"


def describe(entry: TimelineEntry) -> str:
    """One line saying what the row records."""
    match entry:
        case TimelineRun():
            return describe_run(entry)
        case TimelineNearMiss():
            return describe_near_miss(entry)
        case TimelineWrite():
            return describe_write(entry)
        case TimelineAppStatus():
            return describe_app_status(entry)
        case TimelineConnection():
            return describe_connection(entry)
        case TimelineBlock():
            return describe_block(entry)
        case TimelineService():
            return describe_service(entry)
        case TimelineSessionStart():
            return describe_session_start(entry)
        case TimelineSessionEnd():
            return describe_session_end(entry)


TIMELINE_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("ts", "When", row_formatter=lambda entry: fmt_date_clock(entry.ts)),
    cli_output.Column("type", "Type"),
    cli_output.Column("app_key", "App", row_formatter=fmt_app),
    cli_output.Column("what", "What", wrap=True, overflow="fold", row_formatter=describe),
]


def read_window(client: HassetteCLIClient, params: dict[str, Any], limit: int) -> TimelineResponse:
    """The newest ``limit`` rows ``params`` asks for, read page by page into one response.

    Everything but the rows and the cursor is the first page's.
    """
    # Counted by what was asked for: a newer server's entry types are dropped as a page is parsed.
    asked = min(limit, MAX_QUERY_LIMIT)
    first = client.get(TIMELINE_PATH, TimelineResponse, params={**params, "limit": asked})
    page = first
    entries = list(first.entries)
    while page.next_cursor is not None and asked < limit:
        size = min(limit - asked, MAX_QUERY_LIMIT)
        page = client.get(TIMELINE_PATH, TimelineResponse, params={**params, "limit": size, "cursor": page.next_cursor})
        entries += page.entries
        asked += size
    return first.model_copy(update={"entries": entries, "next_cursor": page.next_cursor})


def timeline_notes(response: TimelineResponse, *, until: float | None, app: str | None, limit: int) -> list[str]:
    """What a reader needs to know before taking the table as the whole story."""
    notes: list[str] = []
    if response.next_cursor is not None:
        start = f"Rows before {fmt_date_clock(response.entries[-1].ts)}" if response.entries else "Older rows"
        notes.append(f"{start} were left out. {left_out_hint(can_raise_limit=limit < TIMELINE_ROW_CEILING, app=app)}")
    unclean = any(
        (isinstance(entry, TimelineSessionEnd) and entry.end == "unclean")
        or (isinstance(entry, TimelineSessionStart) and entry.previous_end == "unclean")
        for entry in response.entries
    )
    if unclean:
        notes.append(
            "A run that ended without stopping is timed at its last heartbeat. The crash came up to "
            f"{response.heartbeat_interval_seconds:g}s later (the current database.heartbeat_interval_seconds)."
        )
    if response.losses is None:
        notes.append("Hassette couldn't check whether any history was lost in this range, so rows may be missing.")
    elif response.losses:
        counted = ", ".join(f"{loss.name}: {loss.count}" for loss in response.losses)
        notes.append(f"Some history was lost in this range, from any app, so rows may be missing. {counted}.")
    if response.removed_before is not None:
        notes.append(
            f"History before {fmt_date_clock(response.removed_before)} was removed to stay under the size limit."
        )
    # Only a listing narrowed to one app has near misses.
    if app is not None and (until is None or until > now_epoch() - MISS_FLUSH_SECONDS):
        notes.append(UNFLUSHED_NOTE)
    return notes


def cmd_timeline(
    around: AroundArg = None,
    window: WindowArg = None,
    app: AppKeyArg = None,
    instance: InstanceArg = None,
    limit: LimitArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show what Hassette recorded around a moment, oldest first (GET /api/timeline).

    Lists runs, restarts, service failures and app, connection and block changes. --app adds that app's near
    misses and writes and leaves out other apps; restarts, service failures and connection changes are always
    listed. It reports what was recorded and draws no conclusions.
    """
    client = make_client(ctx)
    if instance is not None and app is None:
        client.error_usage("--instance requires --app")

    since, until = window_bounds(around, window)
    row_limit = TIMELINE_ROW_CEILING if limit is None else min(limit, TIMELINE_ROW_CEILING)
    params = query_params(
        since=since,
        until=until,
        app_key=app,
        instance_name=None if app is None else client.known_instance_or_none(app, instance),
    )
    response = read_window(client, params, row_limit)

    if ctx.json_mode:
        cli_output.render_detail(response, json_mode=True)
        return
    cli_output.render_table(list(reversed(response.entries)), TIMELINE_COLUMNS, json_mode=False)
    for note in timeline_notes(response, until=until, app=app, limit=row_limit):
        cli_output.stderr_console.print(note, highlight=False, markup=False)
