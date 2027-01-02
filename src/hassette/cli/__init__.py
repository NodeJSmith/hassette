"""Hassette CLI — cyclopts App setup and subcommand registration."""

from pathlib import Path
from typing import Annotated, Literal

from cyclopts import App, Group, Parameter

from hassette.cli.commands.account import cmd_account_create, cmd_account_set_password
from hassette.cli.commands.app import (
    cmd_app,
    cmd_app_activity,
    cmd_app_config,
    cmd_app_debug,
    cmd_app_health,
    cmd_app_instances,
    cmd_app_reload,
    cmd_app_source,
    cmd_app_start,
    cmd_app_stop,
)
from hassette.cli.commands.blocking import cmd_blocking
from hassette.cli.commands.job import cmd_job, cmd_job_trigger
from hassette.cli.commands.listener import cmd_listener
from hassette.cli.commands.log import cmd_execution, cmd_log
from hassette.cli.commands.login import cmd_login, cmd_logout
from hassette.cli.commands.misc import cmd_config
from hassette.cli.commands.run import cmd_run
from hassette.cli.commands.status import cmd_dashboard, cmd_status, cmd_telemetry
from hassette.cli.commands.timeline import cmd_timeline
from hassette.cli.context import CLIContext
from hassette.utils import get_version

# Root App

app = App(
    name="hassette",
    version=get_version(),
    version_flags=["--version", "-v"],
    help="Hassette — async-first Home Assistant automation framework.",
)

app.meta.group_parameters = Group("Global Options", sort_key=0)
app.register_install_completion_command(add_to_startup=False)


@app.command(name="--generate-completion")
def generate_completion(
    shell: Annotated[
        Literal["zsh", "bash", "fish"] | None,
        Parameter(help="Shell to generate completions for. Auto-detected if omitted."),
    ] = None,
) -> None:
    """Print shell completion script to stdout."""
    prog_name = app.name[0] if isinstance(app.name, tuple) else app.name
    script = app.generate_completion(shell=shell)
    if "#compdef" in script:
        script = normalize_zsh_completion(script, prog_name)
    print(script)


def normalize_zsh_completion(script: str, prog_name: str) -> str:
    """Strip the ``_cyclopts_`` namespace prefix from zsh completion functions.

    cyclopts >=4.16 namespaces zsh functions as ``_cyclopts_<prog>`` to avoid
    shadowing zsh builtins. That breaks ``compinit`` autoloading when the file
    is saved as ``_<prog>``. This replaces all occurrences of
    ``_cyclopts_<prog>`` with ``_<prog>`` so the function name matches the
    filename users will write to.
    """
    return script.replace(f"_cyclopts_{prog_name}", f"_{prog_name}")


run_app = App(name="run", help="Start the Hassette framework server.")
app.command(run_app)

login_app = App(name="login", help="Sign in to a Hassette server and save the login on this computer.")
app.command(login_app)

logout_app = App(name="logout", help="Delete a saved login, and revoke its token if `hassette login` made it.")
app.command(logout_app)

account_app = App(name="account", help="Create the web UI's account or reset its password, on the server itself.")
app.command(account_app)

status_app = App(name="status", help="Show system status.")
app.command(status_app)

apps_app = App(name="app", help="List and inspect apps.")
app.command(apps_app)

listener_app = App(name="listener", help="List listeners and invocation history.")
app.command(listener_app)

job_app = App(name="job", help="List scheduled jobs, show execution history, or trigger a job.")
app.command(job_app)

log_app = App(name="log", help="Show recent log entries, or those around a moment, newest first.")
app.command(log_app)

execution_app = App(name="execution", help="Show logs for a specific execution.")
app.command(execution_app)

blocking_app = App(name="blocking", help="Show blocking findings: calls that stalled the event loop.")
app.command(blocking_app)

timeline_app = App(
    name="timeline", help="Show what Hassette recorded around a moment. --app adds its near misses and writes."
)
app.command(timeline_app)

config_app = App(name="config", help="Show current configuration.")
app.command(config_app)

telemetry_app = App(name="telemetry", help="Show database status.")
app.command(telemetry_app)

dashboard_app = App(name="dashboard", help="Show app dashboard grid.")
app.command(dashboard_app)

run_app.default(cmd_run)
login_app.default(cmd_login)
logout_app.default(cmd_logout)
account_app.command(cmd_account_create, name="create")
account_app.command(cmd_account_set_password, name="set-password")
status_app.default(cmd_status)
telemetry_app.default(cmd_telemetry)
dashboard_app.default(cmd_dashboard)
config_app.default(cmd_config)

apps_app.default(cmd_app)
apps_app.command(cmd_app, name="list")
apps_app.command(cmd_app_instances, name="instances")
apps_app.command(cmd_app_health, name="health")
apps_app.command(cmd_app_activity, name="activity")
apps_app.command(cmd_app_config, name="config")
apps_app.command(cmd_app_source, name="source")
apps_app.command(cmd_app_start, name="start")
apps_app.command(cmd_app_stop, name="stop")
apps_app.command(cmd_app_reload, name="reload")
apps_app.command(cmd_app_debug, name="debug")

listener_app.default(cmd_listener)
job_app.default(cmd_job)
job_app.command(cmd_job_trigger, name="trigger")

log_app.default(cmd_log)
execution_app.default(cmd_execution)
blocking_app.default(cmd_blocking)
timeline_app.default(cmd_timeline)

# Meta app — global options that apply to all commands


@app.meta.default
def launcher(
    *tokens: Annotated[str, Parameter(show=False, allow_leading_hyphen=True)],
    config_dir: Annotated[
        Path | None,
        Parameter(
            name=["--config-dir"],
            help="Directory to read hassette.toml and .env from, and the default home of the apps directory.",
        ),
    ] = None,
    config_file: Annotated[
        Path | None,
        Parameter(name=["--config-file", "-c"], help="Path to the TOML configuration file, instead of searching."),
    ] = None,
    env_file: Annotated[
        Path | None,
        Parameter(name=["--env-file", "-e", "--env"], help="Path to the .env file, instead of searching."),
    ] = None,
    json: Annotated[bool, Parameter(name=["--json"], help="Output results as JSON.", negative=[])] = False,
    debug: Annotated[
        bool, Parameter(name=["--debug"], help="Show full HTTP response on CLI errors.", negative=[])
    ] = False,
    server_url: Annotated[
        str | None,
        Parameter(name=["--server-url", "-s"], help="Base URL of a remote Hassette instance to connect to."),
    ] = None,
    verify_ssl: Annotated[
        bool | None,
        Parameter(
            name=["--verify-ssl"],
            help="Verify TLS certificates for the resolved target. Pass --no-verify-ssl to disable.",
        ),
    ] = None,
) -> None:
    """Build the `CLIContext` from the global options, then dispatch the remaining tokens to their command."""
    ctx = CLIContext(
        json_mode=json,
        debug_mode=debug,
        config_dir=config_dir,
        config_file=config_file,
        env_file=env_file,
        server_url=server_url,
        verify_ssl=verify_ssl,
    )

    command, bound, _ignored = app.parse_args(tokens)
    bound.arguments["ctx"] = ctx
    command(*bound.args, **bound.kwargs)
