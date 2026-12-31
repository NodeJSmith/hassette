"""App CLI commands: the ``hassette app`` listing, instances, health, activity, config, source, actions, debug."""

import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from hassette_wire import (
    ActivityFeedEntry,
    AppAction,
    AppConfigResponse,
    AppGridResponse,
    AppHealth,
    AppSource,
    AppSummary,
    DebugCaptureRequest,
    DebugCaptureResponse,
    InstanceOutcome,
    ReloadResponse,
)

import hassette.cli.formatters as cli_formatters
import hassette.cli.output as cli_output
from hassette.cli.client import (
    APP_GRID_PATH,
    HassetteCLIClient,
    app_route_path,
    make_client,
    parse_wire_list,
    query_params,
    telemetry_app_path,
)
from hassette.cli.context import DEFAULT_CLI_CONTEXT, CLIContext, CLIContextParam
from hassette.cli.types import (
    AllAppsArg,
    ChangedAppsArg,
    InstanceActionArg,
    InstanceArg,
    LimitArg,
    SinceArg,
    SourceTierArg,
    YesArg,
)
from hassette.const.misc import SECONDS_PER_HOUR

#: Past-tense verb used in success messages, keyed by action. Lowercase for CLI message
#: construction; ``hassette.web.routes.apps`` keeps a capitalized copy for its log lines.
ACTION_PAST_TENSE: Mapping[str, str] = {"start": "started", "stop": "stopped", "reload": "reloaded"}

#: Actions that require interactive confirmation before executing. Kept in sync by hand with the
#: frontend's per-action `ACTIONS` map (``frontend/src/components/shared/action-buttons.tsx``,
#: `CAN_START`/`CAN_STOP` in ``frontend/src/utils/status.ts``) — no shared source of truth across
#: the CLI/frontend boundary for "which actions exist and what each one needs."
ACTIONS_REQUIRING_CONFIRMATION: frozenset[AppAction] = frozenset({"stop", "reload"})

#: Window for ``hassette app``'s activity column, which its "Invocations/<hours>h" header names.
APP_LIST_WINDOW_SECONDS = SECONDS_PER_HOUR

APP_LIST_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("app.app_key", "App", max_width=20),
    cli_output.Column("app.status", "Status", max_width=10, style=cli_output.status_style),
    cli_output.Column("app.display_name", "Display Name", max_width=22),
    cli_output.Column("app.instance_count", "Instances", max_width=9),
    cli_output.Column("app.needs_restart_count", "Restart", max_width=7, formatter=cli_formatters.fmt_nonzero_count),
    cli_output.Column("app.instances", "Debug", max_width=5, formatter=cli_formatters.fmt_debug_capture),
    cli_output.Column(
        "activity.stats.total_invocations",
        f"Invocations/{APP_LIST_WINDOW_SECONDS // SECONDS_PER_HOUR}h",
        max_width=14,
    ),
    cli_output.Column("app.enabled", "Enabled", max_width=7),
    cli_output.Column("app.autostart", "Autostart", max_width=9),
    cli_output.Column("app.filename", "File", max_width=20),
]

APP_INSTANCE_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("instance_name", "Instance", max_width=22),
    cli_output.Column("status", "Status", max_width=10, style=cli_output.status_style),
    cli_output.Column("in_current_config", "In Config", max_width=9),
    cli_output.Column("needs_restart", "Restart", max_width=7, formatter=cli_formatters.fmt_flagged),
    cli_output.Column("error_message", "Error", wrap=True),
]

APP_ACTIVITY_COLUMNS: list[cli_output.Column] = [
    cli_output.Column("row_id", "ID", max_width=10),
    cli_output.Column("kind", "Kind", max_width=8),
    cli_output.Column("status", "Status", max_width=10, style=cli_output.status_style),
    cli_output.Column("app_key", "App", max_width=20),
    cli_output.Column("handler_name", "Handler", max_width=22),
    cli_output.Column("duration_ms", "Duration", max_width=9, formatter=cli_formatters.fmt_duration_ms),
    cli_output.Column("timestamp", "When", max_width=11, formatter=cli_formatters.fmt_relative_time),
    cli_output.Column("error_type", "Error", max_width=16),
]


def cmd_app(*, ctx: CLIContextParam = DEFAULT_CLI_CONTEXT) -> None:
    """List all apps with their invocations over the last hour (GET /api/telemetry/app-grid).

    Reads the app grid rather than ``GET /api/apps`` because the app summary carries no activity:
    the grid is the one apps-with-activity view, the same the Apps page shows.
    """
    client = make_client(ctx)
    params = query_params(since=cli_formatters.now_epoch() - APP_LIST_WINDOW_SECONDS)
    result = client.get(APP_GRID_PATH, AppGridResponse, params=params)
    cli_output.warn_missing_activity(result)
    cli_output.render_table(result.apps, APP_LIST_COLUMNS, json_mode=ctx.json_mode)


def cmd_app_instances(
    key: str,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """List an app's instances with status and restart flag (GET /api/apps/{key}).

    ``--json`` prints the whole app summary, the same object ``GET /api/apps/{key}`` returns.
    """
    client = make_client(ctx)
    result = client.get(app_route_path(key), AppSummary)
    if ctx.json_mode:
        cli_output.render_detail(result, json_mode=True)
        return
    cli_output.render_table(result.instances, APP_INSTANCE_COLUMNS, json_mode=False)


def cmd_app_health(
    key: str,
    instance: InstanceArg = None,
    since: SinceArg = None,
    source_tier: SourceTierArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show health metrics for an app instance (GET /api/telemetry/app/{key}/health)."""
    client = make_client(ctx)
    params = query_params(
        instance_name=client.known_instance_or_none(key, instance),
        since=since,
        source_tier=source_tier,
    )
    result = client.get(telemetry_app_path(key, "health"), AppHealth, params=params)
    cli_output.render_detail(result, json_mode=ctx.json_mode)


def cmd_app_activity(
    key: str,
    instance: InstanceArg = None,
    since: SinceArg = None,
    limit: LimitArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show recent activity for an app (GET /api/telemetry/app/{key}/activity)."""
    client = make_client(ctx)
    params = query_params(
        instance_name=client.known_instance_or_none(key, instance),
        since=since,
        limit=limit,
    )
    raw: list[Any] = client.get(telemetry_app_path(key, "activity"), list, params=params)
    entries = parse_wire_list(ActivityFeedEntry, raw)
    cli_output.render_table(entries, APP_ACTIVITY_COLUMNS, json_mode=ctx.json_mode)


def cmd_app_config(
    key: str,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show app configuration (GET /api/apps/{key}/config).

    Renders the app's metadata and each instance's masked settings; ``--json`` adds where each
    setting came from. The fully-inlined ``config_schema`` is part of the response but is
    intentionally not shown: it is a large machine-oriented blob, not something a CLI reader needs.
    """
    client = make_client(ctx)
    result = client.get(f"{app_route_path(key)}/config", AppConfigResponse)
    # Dumping the model (rather than naming fields) keeps new AppConfigResponse fields visible automatically.
    detail = result.model_dump(mode="json", exclude={"config_schema"})
    if not ctx.json_mode:
        # One section per instance: a list of dicts would only say how many there are.
        for instance in detail.pop("instances"):
            # A stopped instance only has what its config entry sets, which must not read as all its settings.
            kind = "settings" if instance["complete"] else "config_entry_only"
            detail[f"{instance['instance_name']}_{kind}"] = instance["values"] or {"settings": "none set"}
    cli_output.render_detail_dict(detail, "App Config", json_mode=ctx.json_mode)


def cmd_app_source(
    key: str,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Show app source code (GET /api/apps/{key}/source)."""
    client = make_client(ctx)
    result = client.get(f"{app_route_path(key)}/source", AppSource)
    cli_output.render_detail(result, json_mode=ctx.json_mode)


def confirmation_prompt(action: AppAction, key: str, instance: str | None) -> str:
    """Return the question asked before ``action`` runs, naming the instance when one was targeted."""
    if instance is not None:
        return f"{action.capitalize()} instance {instance!r} of {key!r}?"
    return f"{action.capitalize()} app {key!r}?"


def action_message(action: AppAction, key: str, instance: str | None, outcomes: Sequence[InstanceOutcome] = ()) -> str:
    """Return the success message for a completed ``action``, naming the instance when one was targeted.

    Instances a reload left stopped are named when others reloaded. Any notes from ``outcomes`` follow in parentheses.
    """
    subject = f"Instance {instance!r} of {key!r}" if instance is not None else f"App {key!r}"
    left = [outcome.instance_name for outcome in outcomes if outcome.left_stopped]
    if not left:
        message = f"{subject} {ACTION_PAST_TENSE[action]}"
    elif len(left) == len(outcomes):
        message = f"{subject} left stopped"
    else:
        message = f"{subject} {ACTION_PAST_TENSE[action]}; {', '.join(left)} left stopped"
    if reasons := list(dict.fromkeys(outcome.reason for outcome in outcomes if outcome.reason)):
        message = f"{message} ({'; '.join(reasons)})"
    return message


def confirm_or_exit(client: HassetteCLIClient, action: AppAction, question: str, ctx: CLIContext) -> None:
    """Ask ``question`` and exit 0 unless the answer is yes. In ``--json`` mode, exit with a usage error instead."""
    if ctx.json_mode:
        # input() always writes its prompt to stdout, which would corrupt the
        # single-JSON-document stdout contract in --json mode. Require --yes instead of
        # ever prompting when JSON output is requested.
        client.error_usage(f"--yes is required to {action} in --json mode")
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() != "y":
        cli_output.stderr_console.print("Aborted.")
        sys.exit(0)


def run_app_action(key: str, action: AppAction, instance: str | None, yes: bool, ctx: CLIContextParam) -> None:
    """Shared implementation for ``start``/``stop``/``reload``: confirm, POST, render result."""
    client = make_client(ctx)
    if instance is not None:
        client.require_known_instance(key, instance)

    if action in ACTIONS_REQUIRING_CONFIRMATION and not yes:
        confirm_or_exit(client, action, confirmation_prompt(action, key, instance), ctx)

    result = client.post_with_instance_routing(key, action, instance)
    warn_on_instance_mismatch(key, instance, result.instance_name)

    message = action_message(action, key, instance, result.outcomes)
    detail = {
        "app_key": result.app_key,
        "action": result.action,
        "instance_name": result.instance_name,
        "message": message,
    }
    if ctx.json_mode:
        # The human panel gets one line, with any notes; scripts get what the action did to each instance.
        detail["outcomes"] = [outcome.model_dump(mode="json") for outcome in result.outcomes]
    cli_output.render_detail_dict(detail, "App Action", json_mode=ctx.json_mode)


def warn_on_instance_mismatch(key: str, requested: str | None, confirmed: str | None) -> None:
    """Warn on stderr when the server confirms a different instance than the one requested."""
    if requested is not None and confirmed != requested:
        cli_output.stderr_console.print(
            f"[bold yellow]Warning:[/bold yellow] requested instance {requested!r} of {key!r} "
            f"but server confirmed instance {confirmed!r}",
            highlight=False,
        )


def cmd_app_start(
    key: str,
    instance: InstanceActionArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Start an app or app instance (POST /api/apps/{key}/start)."""
    run_app_action(key, "start", instance, yes=False, ctx=ctx)


def cmd_app_stop(
    key: str,
    instance: InstanceActionArg = None,
    yes: YesArg = False,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Stop an app or app instance (POST /api/apps/{key}/stop)."""
    run_app_action(key, "stop", instance, yes=yes, ctx=ctx)


def cmd_app_reload(
    key: str | None = None,
    instance: InstanceActionArg = None,
    all_apps: AllAppsArg = False,
    changed: ChangedAppsArg = False,
    yes: YesArg = False,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Reload an app or app instance (POST /api/apps/{key}/reload), or several apps (POST /api/apps/reload).

    Naming an app restarts it on the code already loaded. No reload starts an app or instance that is
    stopped or was left idle; ``start`` does. ``--changed`` loads edited code and config from disk, and
    restarts only the apps an edit affects, without asking first. It and ``--all`` also start an app or instance
    just added to the config, unless its ``autostart`` is off. ``--all`` reads the config and all app code again,
    then restarts every running or failed app. Both exit 1 when an app they acted on failed, or was refused because it
    needs a hassette restart. ``--changed`` leaves an app that had already failed alone, unless an edit
    affects it.
    """
    if all_apps and changed:
        make_client(ctx).error_usage("Pass --changed or --all, not both")
    if all_apps or changed:
        if key is not None or instance is not None:
            flag = "--all" if all_apps else "--changed"
            make_client(ctx).error_usage(f"{flag} picks the apps itself, so it takes no app key or --instance")
        run_reload(changed_only=changed, yes=yes or changed, ctx=ctx)
        return
    if key is None:
        make_client(ctx).error_usage(
            "Name an app to reload, or pass --changed to reload the apps an edit affects, or --all to reload every app"
        )
    run_app_action(key, "reload", instance, yes=yes, ctx=ctx)


def run_reload(*, changed_only: bool, yes: bool, ctx: CLIContext) -> None:
    """Reload every app or the changed ones, confirming unless ``yes``, and render the result.

    Exits 1 unless every app in the result succeeded.
    """
    client = make_client(ctx)
    if not yes:
        confirm_or_exit(client, "reload", "Reload every app?", ctx)
    result = client.post_reload(changed_only=changed_only)
    nothing = "No app needed to restart" if changed_only else "No apps to reload"
    detail = result.model_dump(mode="json") if ctx.json_mode else {"message": reload_message(result, nothing)}
    title = "Reload Changed" if changed_only else "Reload All"
    cli_output.render_detail_dict(detail, title, json_mode=ctx.json_mode)
    # A newer server's unknown result counts as a problem too, though it raises neither failure count.
    if any(app.result != "succeeded" for app in result.apps):
        sys.exit(1)


def reload_message(result: ReloadResponse, nothing: str) -> str:
    """What the reload did to how many apps, then a line for each app that didn't succeed and for waiting settings.

    ``nothing`` is what to say when it acted on no app, unless a waiting setting explains that.
    """
    # An action or result this CLI doesn't know prints as sent.
    tally = Counter(
        ACTION_PAST_TENSE.get(app.action, app.action) if app.result == "succeeded" else app.result
        for app in result.apps
    )
    parts = [f"{count} {word}" for word, count in tally.items()]
    waiting = result.settings_needing_restart
    lines: list[str] = []
    if parts:
        lines.append(f"Apps: {', '.join(parts)}")
    elif not waiting:
        lines.append(nothing)
    for app in result.apps:
        if app.result != "succeeded":
            reasons = "; ".join(
                f"{outcome.instance_name}: {outcome.reason}"
                for outcome in app.outcomes
                if outcome.result != "succeeded"
            )
            lines.append(f"{app.app_key} {app.result}{f': {reasons}' if reasons else ''}")
    if waiting:
        lines.append(f"Needs a Hassette restart: {', '.join(waiting)}")
    return "\n".join(lines)


def cmd_app_debug(
    key: str,
    state: Literal["on", "off"],
    instance: InstanceActionArg = None,
    *,
    ctx: CLIContextParam = DEFAULT_CLI_CONTEXT,
) -> None:
    """Turn debug capture on or off for an app or app instance (PUT /api/apps/{key}/debug).

    While on, the instance and the framework loggers it owns log at DEBUG, and every line is stored and shows in
    ``hassette log``. It ends at ``off`` or a hassette restart. ``on`` for a stopped instance applies when it starts.
    """
    client = make_client(ctx)
    if instance is not None:
        client.require_known_instance(key, instance)
    body = DebugCaptureRequest(enabled=state == "on")
    result = client.put(f"{app_route_path(key, instance)}/debug", DebugCaptureResponse, body)
    warn_on_instance_mismatch(key, instance, result.instance_name)
    if ctx.json_mode:
        # Scripts get every targeted instance's state; the human panel is a one-line summary.
        cli_output.render_detail_dict(result.model_dump(mode="json"), "Debug Capture", json_mode=True)
        return
    if instance is None:
        names = ", ".join(entry.instance_name for entry in result.instances) or "none"
        message = f"Debug capture {state} for app {key!r} (instances: {names})"
    else:
        message = f"Debug capture {state} for instance {instance!r} of {key!r}"
    cli_output.render_detail_dict({"app_key": result.app_key, "message": message}, "Debug Capture", json_mode=False)
