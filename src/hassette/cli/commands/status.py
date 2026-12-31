"""System-level CLI commands: status, telemetry, dashboard."""

from collections.abc import Sequence

from hassette_wire import (
    AppGridResponse,
    AppInstance,
    AppListResponse,
    ConfigReloadError,
    SystemStatusResponse,
    TelemetryStatusResponse,
    UnreadFile,
)
from rich.text import Text

import hassette.cli.formatters as cli_formatters
import hassette.cli.output as cli_output
from hassette.cli.client import APP_GRID_PATH, make_client
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContextParam

HEALTH_FIELD_PATH = "activity.stats.health"

EDIT_FIELDS = ("config_reload_error", "unread_files", "settings_needing_restart")
"""What `hassette status` says in sentences under its panel, instead of as rows in it."""

DASHBOARD_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("app.app_key", "App", max_width=20),
    cli_output.Column("app.status", "Status", max_width=10, style=cli_output.status_style),
    cli_output.Column("activity.stats.total_invocations", "Invocations", max_width=11),
    cli_output.Column("activity.stats.total_errors", "Errors", max_width=6),
    cli_output.Column(
        f"{HEALTH_FIELD_PATH}.handler_avg_duration_ms",
        "Handler Avg",
        max_width=11,
        formatter=cli_formatters.fmt_duration_ms,
    ),
    cli_output.Column(
        f"{HEALTH_FIELD_PATH}.job_avg_duration_ms", "Job Avg", max_width=9, formatter=cli_formatters.fmt_duration_ms
    ),
    cli_output.Column(
        f"{HEALTH_FIELD_PATH}.last_activity_ts",
        "Last Active",
        max_width=11,
        formatter=cli_formatters.fmt_relative_time,
    ),
    cli_output.Column(f"{HEALTH_FIELD_PATH}.health_status", "Health", max_width=10, style=cli_output.status_style),
]

NEEDS_RESTART_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("app_key", "App", max_width=20),
    cli_output.Column("instance_name", "Instance", max_width=22),
    cli_output.Column("needs_restart.reason", "Reason", wrap=True),
    cli_output.Column("needs_restart.pending_tasks", "Pending Tasks", max_width=30, formatter=cli_formatters.fmt_names),
    cli_output.Column("needs_restart.flagged_at", "Flagged", max_width=11, formatter=cli_formatters.fmt_relative_time),
]


def flagged_instances(app_list: AppListResponse) -> list[AppInstance]:
    """Every instance in ``app_list`` flagged ``needs_restart``, in app order."""
    return [inst for app in app_list.apps for inst in app.instances if inst.needs_restart is not None]


def print_reload_error(error: ConfigReloadError) -> None:
    """Say that the last config reload was rejected, what was wrong, and in which file."""
    rejected = cli_formatters.fmt_relative_time(error.rejected_at)
    lines = [
        f"Config reload rejected {rejected}. Hassette is still running the config it had before.",
        f"  {error.message}",
    ]
    if error.file is not None:
        saved = error.file_saved_at
        lines.append(
            f"  File: {error.file}"
            + (f" (saved {cli_formatters.fmt_relative_time(saved)})" if saved is not None else "")
        )
    cli_output.stdout_console.print(Text("\n".join(lines), style="red"))


def print_unread_files(files: Sequence[UnreadFile], *, rejected: bool) -> None:
    """List the files with edits that aren't in use, and how to load them. A ``rejected`` config must be fixed first."""
    how = "Fix the config, then run" if rejected else "To load them, run"
    lines = [f"Edits that aren't in use. {how}: hassette app reload --changed"]
    for unread in files:
        saved = (
            f"saved {cli_formatters.fmt_relative_time(unread.saved_at)}" if unread.saved_at is not None else "deleted"
        )
        lines.append(f"  {unread.file} ({saved})")
    cli_output.stdout_console.print(Text("\n".join(lines), style="yellow"))


def cmd_status(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """Show system status (GET /api/health), edits that aren't in use, and app instances that need a restart.

    The edits are a rejected config reload, files saved since Hassette loaded them, and settings that wait for a
    Hassette restart.

    The needs-restart section reads ``GET /api/apps`` best-effort and only in human mode: ``--json``
    stays the one health document, and the flag is on each instance in ``hassette app --json``. When
    the app list can't be read (``/api/apps`` returns 503 while telemetry is down), a stderr warning
    says the check was skipped rather than failing the status command.
    """
    # status is where a rejected config is reported, so the same mistake mustn't stop it from connecting
    client = make_client(ctx, tolerate_invalid_config=True)
    result = client.get("/api/health", SystemStatusResponse)
    cli_output.render_detail(result, json_mode=ctx.json_mode, exclude=EDIT_FIELDS)
    if ctx.json_mode:
        return

    if result.config_reload_error is not None:
        print_reload_error(result.config_reload_error)
    if result.unread_files is None:
        cli_output.stderr_console.print(
            "[yellow]Warning:[/yellow] Hassette could not check for edits that aren't in use", highlight=False
        )
    elif result.unread_files:
        print_unread_files(result.unread_files, rejected=result.config_reload_error is not None)
    if result.settings_needing_restart:
        waiting = ", ".join(result.settings_needing_restart)
        cli_output.stdout_console.print(Text(f"Settings that need a Hassette restart: {waiting}", style="yellow"))

    app_list = client.try_fetch_app_list()
    if app_list is None:
        cli_output.stderr_console.print(
            "[yellow]Warning:[/yellow] could not read the app list to check for instances that need a restart",
            highlight=False,
        )
        return

    flagged = flagged_instances(app_list)
    if not flagged:
        return
    cli_output.stdout_console.print(
        f"[red]{len(flagged)} app instance(s) need a hassette restart:[/red] work from their teardown may still be "
        "running, and only a restart stops it.",
        highlight=False,
    )
    cli_output.render_table(flagged, NEEDS_RESTART_COLUMNS, json_mode=False)


def cmd_telemetry(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """Show telemetry database status (GET /api/telemetry/status)."""
    client = make_client(ctx)
    result = client.get("/api/telemetry/status", TelemetryStatusResponse, tolerate_503=True)
    cli_output.render_detail(result, json_mode=ctx.json_mode)


def cmd_dashboard(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """Show the app grid with health columns and all-time counts (GET /api/telemetry/app-grid).

    ``hassette app`` reads the same grid over the last hour, with config columns instead of health.
    """
    client = make_client(ctx)
    result = client.get(APP_GRID_PATH, AppGridResponse)
    cli_output.warn_missing_activity(result)
    cli_output.render_table(result.apps, DASHBOARD_COLUMNS, json_mode=ctx.json_mode)
