"""The framework timeline CLI command."""

from typing import Annotated

from cyclopts import Parameter
from hassette_wire import (
    TimelineAppStatus,
    TimelineBlock,
    TimelineConnection,
    TimelineEntry,
    TimelineNearMiss,
    TimelineResponse,
    TimelineRun,
    TimelineSessionEnd,
    TimelineSessionStart,
    TimelineWrite,
)
from whenever import SYSTEM_TZ, Instant

import hassette.cli.output as cli_output
from hassette.cli.client import make_client, query_params
from hassette.cli.commands.log import fmt_write_target
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContextParam
from hassette.cli.formatters import fmt_duration_s, fmt_handler_short, fmt_value_change, now_epoch
from hassette.cli.types import AppKeyArg, InstanceArg, LimitArg, convert_duration, convert_since

DEFAULT_WINDOW_SECONDS = 15 * 60
TIMELINE_CLI_LIMIT = 500
"""A window's rows are read together, so the CLI asks for the most one page holds."""

MISS_FLUSH_SECONDS = 30
"""How long a near miss can wait in memory before it's stored."""

TRUNCATED_NOTE = "Older rows in this range were left out. Narrow --window, or filter with --app."
UNFLUSHED_NOTE = f"Near misses from the last {MISS_FLUSH_SECONDS} seconds may not be stored yet."

PREVIOUS_END_WORDS = {
    "clean": "stopped normally",
    "fatal": "stopped on a fatal error",
    "unclean": "ended without stopping",
}

AroundArg = Annotated[
    float | None,
    Parameter(
        name=["--around"],
        converter=lambda _, tokens: convert_since(tokens[0].value),
        help="The moment to look around: a timestamp (2026-05-22T14:00:00, local time) or how long ago (2h). "
        "Omit to look back from now.",
    ),
]

WindowArg = Annotated[
    int | None,
    Parameter(
        name=["--window"],
        converter=lambda _, tokens: convert_duration(tokens[0].value),
        help="How far either side of --around to look, such as 30s, 15m (the default) or 2h.",
    ),
]


def fmt_when(entry: TimelineEntry) -> str:
    """The row's local date and time, to the second."""
    local = Instant.from_timestamp(entry.ts).to_tz(SYSTEM_TZ)
    return f"{local.month:02}-{local.day:02} {local.hour:02}:{local.minute:02}:{local.second:02}"


def fmt_clock(ts: float) -> str:
    """A time of day in the terminal's zone, to the second."""
    local = Instant.from_timestamp(ts).to_tz(SYSTEM_TZ)
    return f"{local.hour:02}:{local.minute:02}:{local.second:02}"


def fmt_app(entry: TimelineEntry) -> str:
    """``app_key``, or ``app_key/instance`` where the row names an instance; empty for rows about Hassette."""
    app_key = getattr(entry, "app_key", None)
    if app_key is None:
        return ""
    instance = getattr(entry, "instance_name", None)
    return app_key if instance is None else f"{app_key}/{instance}"


def describe_run(entry: TimelineRun) -> str:
    """The handler, how it ended, its trigger, its calls and its error."""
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
    if execution.error_type is not None:
        parts.append(f"{execution.error_type}: {execution.error_message}")
    if trigger is not None and trigger.caused_by is not None:
        parts.append(f"same context as a write by {trigger.caused_by.app_key}")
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
        case TimelineSessionStart():
            return describe_session_start(entry)
        case TimelineSessionEnd():
            return describe_session_end(entry)


TIMELINE_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("ts", "When", row_formatter=fmt_when),
    cli_output.Column("type", "Type"),
    cli_output.Column("app_key", "App", row_formatter=fmt_app),
    cli_output.Column("what", "What", wrap=True, overflow="fold", row_formatter=describe),
]


def timeline_notes(response: TimelineResponse, *, until: float | None, with_near_misses: bool) -> list[str]:
    """What a reader needs to know before taking the table as the whole story."""
    notes: list[str] = []
    if response.next_cursor is not None:
        notes.append(TRUNCATED_NOTE)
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
    if response.live_losses:
        counted = ", ".join(f"{name} {count}" for name, count in sorted(response.live_losses.items()))
        notes.append(
            f"The running Hassette has dropped {sum(response.live_losses.values())} records since it started "
            f"({counted}), so rows may be missing."
        )
    if with_near_misses and (until is None or until > now_epoch() - MISS_FLUSH_SECONDS):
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

    Lists runs, restarts and app, connection and block changes; --app adds that app's near misses and
    writes, and narrows the rest to it. It reports what was recorded and draws no conclusions.
    """
    client = make_client(ctx)
    if instance is not None and app is None:
        client.error_usage("--instance requires --app")

    reach = DEFAULT_WINDOW_SECONDS if window is None else window
    since = (now_epoch() if around is None else around) - reach
    until = None if around is None else around + reach
    params = query_params(
        since=since,
        until=until,
        app_key=app,
        instance_name=None if app is None else client.known_instance_or_none(app, instance),
        limit=TIMELINE_CLI_LIMIT if limit is None else limit,
    )
    response = client.get("/api/timeline", TimelineResponse, params=params)

    if ctx.json_mode:
        cli_output.render_detail(response, json_mode=True)
        return
    cli_output.render_table(list(reversed(response.entries)), TIMELINE_COLUMNS, json_mode=False)
    for note in timeline_notes(response, until=until, with_near_misses=app is not None):
        cli_output.stderr_console.print(note, highlight=False, markup=False)
