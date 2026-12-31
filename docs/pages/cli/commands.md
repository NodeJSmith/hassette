# Command Reference

All commands except [`hassette run`](#hassette-run) support `--json` for structured output and `--debug` for verbose error details. `hassette --version` (or `-v`) prints the installed version. [Configuration & Scripting](configuration.md#output-modes) covers output modes in detail.

Every command except `run` and `account` queries a running instance: start the server with `hassette run`, then [log in](#hassette-login) once. Each command wraps a REST endpoint, noted per command for scripting and direct HTTP access.

Several commands take `--app <key>`. The app key is the `[hassette.apps.<key>]` section name from `hassette.toml`, and an instance is one running copy of an app class — [`hassette app`](#hassette-app) lists both.

## `hassette run`

Starts the Hassette framework server, connects to Home Assistant, loads apps, and starts the web API. The process runs in the foreground — keep the terminal open, or use a process manager like systemd or Docker. Press `Ctrl+C` to stop.

```bash
hassette run
```

### Flags

| Flag              | Description                                                            |
| ----------------- | ----------------------------------------------------------------------- |
| `--token`, `-t`   | Home Assistant access token. Overrides config file and environment.   |
| `--ha-url`, `-u`  | URL of the Home Assistant instance to connect to.                     |
| `--ha-verify-ssl` | Whether to verify SSL certificates for the Home Assistant connection. Overrides `verify_ssl` from the config. Pass `--ha-verify-ssl=false` to accept a self-signed certificate. The `=` is required: a separate `false` is read as the token. |
| `--dev-mode`      | Enables developer mode: extra logging, automatic app reloads on file changes, and deeper blocking-call detection. See [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging). |
| `--app`, `-a`     | Run only this app key, excluding all others. Repeatable.              |
| `--check`         | Validates the configuration, prints the resolved locations, and exits without starting. See [Checking the Resolved Locations](../core-concepts/configuration/index.md#check-config). |

All flags are optional. Values resolve from `hassette.toml` (see [Configuration](../core-concepts/configuration/index.md)) and environment variables when not provided on the command line.

`--app` isolates one app during development without editing `hassette.toml` or the app's source. Every other enabled app is excluded and reports status `blocked` in [`hassette app`](#hassette-app) — that is the expected result of the flag, not a failure. Disabled apps remain `disabled`. `app start` and `app reload` reject a blocked app outright rather than silently doing nothing — the isolation holds even if you target it directly. Repeat the flag or pass a comma-separated list to keep more than one app running:

```bash
hassette run --app kitchen_lights --app porch_motion
hassette run --app kitchen_lights,porch_motion
```

See [Restricting Which Apps Run](../core-concepts/apps/index.md#restricting-which-apps-run) for details.

`run` exits with one of these codes:

| Code | Meaning | Examples and what to do |
|---|---|---|
| 78 | The configuration must be edited before a restart can succeed. | Invalid values, unknown keys, invalid app keys, or `config_dir` set in a file (Hassette needs `config_dir` to find the files, so a value inside them is read too late). Fix the config, then restart. An app that can't load doesn't stop Hassette: it shows as `failed` once Hassette tries to start it. |
| 1 | A runtime failure. | The web API port already taken (`Web API could not bind to 0.0.0.0:8126`), a required service that failed, or an unexpected exception. An unreachable Home Assistant or a rejected token doesn't end the process: [Hassette stays up](../troubleshooting.md). |
| 70 | Hassette stopped, but exited without waiting for work that was still running. | A task that ignored its cancellation for 5 seconds after shutdown, a thread that never returned, or an exit handler that hung. The log names each one in an ERROR. See [How shutdown is bounded](../operating/index.md#how-shutdown-is-bounded). |

Under systemd, `RestartPreventExitStatus=78` keeps a config error from restart-looping. See [Exit Codes](../core-concepts/configuration/index.md#exit-codes).

## `hassette login`

Signs in to a Hassette server and saves the login on this computer, so later commands can use it. The server you last logged in to becomes the default for commands without `--server-url`, unless `cli.server_url` is set. [Signing In](configuration.md#signing-in) explains what is saved.

```console
$ hassette login http://nas:8126
Username: jess
Password:
Logged in to http://nas:8126. Commands without --server-url now go there.
```

| Argument or flag | Description |
|---|---|
| `[URL]` | The server's address. Without it, the server a plain command would use. |
| `--username` | The account's username. Without it, the command asks. |
| `--with-token` | Saves an API token made in the web UI, instead of signing in with a username and password. |

With no terminal, the password or token is read from standard input. `--username` is then required, unless you pass `--with-token`.

## `hassette logout`

Deletes a saved login, for `[URL]` or the server a plain command would use. If `hassette login` made the token, it is revoked too. When the server can't be reached, the login is still deleted, and a warning says that the token still works there.

## `hassette account`

Manages the web UI's account from the server itself. These commands open Hassette's files directly, so they need no login and work whether or not Hassette is running. Run them as the user Hassette runs as, with the same config.

| Command | What it does |
|---|---|
| `hassette account create --username <name>` | Creates the account. Fails if there is one. |
| `hassette account set-password` | Sets a new password and signs out every browser. API tokens keep working. Fails if there is no account. |

Both ask for the password twice, or read it from standard input when there's no terminal, and both print the file they changed.

## `hassette status`

Reports system health: connection state, uptime, app instance count, entity count, and version. The instance count covers every tracked instance (starting, running, or failed), so stopped and disabled apps, which have no instance, are left out. [`hassette app`](#hassette-app) lists every configured app.

A [rejected config reload](../core-concepts/configuration/index.md#rejected-reload) adds lines below the panel. They say what's wrong and in which file. With `--json`, read the `config_reload_error` object.

[Files with edits that aren't in use](../web-ui/manage-apps.md#edits-that-arent-in-use) are listed below the panel too, with the command that loads them, and so are settings that wait for a Hassette restart. With `--json`, read `unread_files` and `settings_needing_restart`.

`hassette status` still connects when the local config files are invalid. It warns, then ignores those files. Pass `--server-url` if the server isn't at the default address.

```console
$ hassette status
╭───────────────────── System Status ──────────────────────╮
│  status                  ok                              │
│  websocket_connected     true                            │
│  bootstrap_released      true                            │
│  uptime_seconds          2h 14m 33s                      │
│  entity_count            103                             │
│  app_count               3 tracked instances             │
│  services                EventStreamService, BusService  │
│  version                 0.72.0                          │
│  api_schema_version      8                               │
│  boot_issues             —                               │
│  log_queue_drops         0                               │
│  db_write_queue_drops    0                               │
│  log_persistence_active  true                            │
│  pending_wait_for_count  0                               │
╰──────────────────────────────────────────────────────────╯
```

`boot_issues` counts startup problems. `—` means there are none. The count covers:

- each app that failed to start, or has a failed instance
- each app blocked by [`--app`](#hassette-run)
- one entry while apps wait for Home Assistant to connect

`hassette status --json` names each one. For a failed app, `hassette app instances <key>` shows the error in its Error column.

`db_write_queue_drops` counts records that persistence could not hand off to the database.
The queue was full, or the database was not accepting writes.
Read this value with `log_persistence_active`; the counter changes only while persistence runs.

- `log_persistence_active: true` with `db_write_queue_drops: 0` — healthy. Every log record is reaching the database.
- `log_persistence_active: true` with a non-zero count — persistence is running but shedding records under load. Check the console logs for `DB write queue full`.
- `log_persistence_active: false` — persistence is not running at all. Nothing is being written and the drop count is frozen, so a `0` here says nothing about how many records were lost. This happens when the persistence handler failed to start (check the console logs for `Failed to create persistence handler`) or when the instance is shutting down.

`pending_wait_for_count` is the number of `bus.wait_for` calls currently waiting for an event, across all apps. It rises and falls as waits start and resolve or time out. A count that keeps climbing usually means an app is leaking waits, for example a retry loop that starts a new `wait_for` before the previous one has finished.

**API endpoint:** `GET /api/health`

## `hassette app`

`hassette app` and `hassette app list` are the same command. It lists every configured app with key, status, display name, instance count, restart flags, debug capture, handler invocations over the last hour, enabled state, autostart setting, and source file. **Restart** counts the app's instances that [need a Hassette restart](../operating/index.md#instances-that-need-a-restart), and is blank when none do. **Debug** reads `on` when any instance of the app has [debug capture](#hassette-app-debug-key-onoff) on. The app key is the `[hassette.apps.<key>]` section name from `hassette.toml`, and it is the identifier every `--app` flag takes. An instance is one running copy of an app class; most apps run a single instance, but the same class can run multiple times, each with its own config and `instance_name`.

```console
$ hassette app
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┓
┃ App             ┃ Status  ┃ Display Name    ┃ Instances ┃ Restart ┃ Debug ┃ Invocations/1h ┃ Enabled ┃ Autostart ┃ File               ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━┩
│ config_app      │ running │ ConfigApp       │ 1         │         │       │ 0              │ True    │ True      │ config_app.py      │
│ trivial_app     │ running │ TrivialApp      │ 1         │         │ on    │ 0              │ True    │ True      │ trivial_app.py     │
│ bus_handler_app │ running │ BusHandlerApp   │ 1         │         │       │ 0              │ True    │ True      │ bus_handler_app.py │
└─────────────────┴─────────┴─────────────────┴───────────┴─────────┴───────┴────────────────┴─────────┴───────────┴────────────────────┘
```

`--json` prints one object per app with two keys: `app` (the app's identity, status and instances) and `activity` (what it did). `activity` has these parts, all covering the last hour except the two runs:

- `stats`: run and error counts, plus the health rating.
- `activity_buckets`: run and error counts per time slice.
- `last_error`: the most recent error, if any, with the handler or job it came from and the names of the instances that failed.
- `blocking_event_count`: how many times the app's code [blocked the event loop](#hassette-blocking), counting only what `hassette blocking` reports.
- `newest_run`: the most recent run of any of the app's handlers or jobs, with its calls to Home Assistant, whether or not they succeeded (up to 100 in `calls`, and the total in `call_count`). Runs a job's predicate skipped don't count.
- `last_action`: the most recent run that failed, or that made a service call or another change (such as firing an event or setting a state), even if the call was refused or never sent. Reading states or history doesn't count.
- `refused_calls`: how many calls Home Assistant rejected, or that got no answer or were never sent. It also holds the latest one, with its error, and the names of the instances that made them.

`newest_run` and `last_action` go back as far as the [kept history](../core-concepts/database.md), and never show a run that's still going. Each holds `{"run": null}` when the app has no such run on record.

A part is `null` when the server couldn't compute it. Where the table shows a value from that part, the cell is blank rather than `0`, and a one-line warning on stderr names the missing parts.

### Subcommands

| Subcommand                    | Description                 | API endpoint                                    |
| ----------------------------- | --------------------------- | ----------------------------------------------- |
| `hassette app`                | Lists all apps.             | `GET /api/telemetry/app-grid` (last hour)       |
| `hassette app instances <key>` | Every instance of one app.  | `GET /api/apps/{key}`                           |
| `hassette app health <key>`   | Health metrics for one app. | `GET /api/telemetry/app/{key}/health`           |
| `hassette app activity <key>` | Recent activity feed.       | `GET /api/telemetry/app/{key}/activity`         |
| `hassette app config <key>`   | Resolved configuration.     | `GET /api/apps/{key}/config`                    |
| `hassette app source <key>`   | Source file contents.       | `GET /api/apps/{key}/source`                    |
| `hassette app start <key>`    | Starts an app or instance.  | `POST /api/apps/{key}/start`                    |
| `hassette app stop <key>`     | Stops an app or instance.   | `POST /api/apps/{key}/stop`                     |
| `hassette app reload <key>`   | Reloads an app or instance. | `POST /api/apps/{key}/reload`                   |
| `hassette app reload --changed` | Loads edits and restarts the apps they affect. | `POST /api/apps/reload`                 |
| `hassette app reload --all`   | Loads edits and restarts running and failed apps. | `POST /api/apps/reload`                 |
| `hassette app debug <key> on\|off` | Turns debug capture on or off. | `PUT /api/apps/{key}/debug`             |

The CLI routes `start`/`stop`/`reload` with `--instance` to a different endpoint: `POST /api/apps/{key}/instances/{instance_name}/{start,stop,reload}` instead of the app-level path shown above.

Each action finishes before the command returns. It first waits for any start, stop or reload already running, even one on another app, and for earlier ones on the same app. Actions queued together, on any app, finish together. When the command times out, the action can still run, so check `hassette app` before sending it again. If any instance fails or is refused, the command prints an error and exits 1. The error names each such instance and why.

With `--json`, the success object adds an `outcomes` list saying what the action did to each instance. Error documents carry `outcomes` too, unless the error came before any instance was touched. See [App action outcomes](../web-ui/api-errors.md#app-action-outcomes).

### `hassette app start <key>`

Starts a stopped or failed app, or a specific instance with `--instance`. The app runs on the code Hassette already loaded, except that an import that failed is read from disk again. When newer code is on disk, the success message says so.

```bash
hassette app start my-app
hassette app start my-app --instance office
```

### `hassette app stop <key>`

Stops a running app, or a specific instance with `--instance`. Prompts for confirmation unless `--yes` is passed. The app [stays stopped](../web-ui/manage-apps.md#how-long-a-stop-lasts) through later code and config edits, until it is started, its `enabled` setting changes, or Hassette restarts.

```bash
hassette app stop my-app
hassette app stop my-app --yes
```

### `hassette app reload <key>`

Stops an app and starts it again, or a specific instance with `--instance`. Prompts for confirmation unless `--yes` is passed. Like `start`, it uses the code Hassette already loaded, and works on a failed app too. A stopped app or instance, whether you stopped it or it never started, [stays stopped](../web-ui/manage-apps.md#how-long-a-stop-lasts), and the command says so. Use `start` to run it again. To load an edited file, use [`--changed`](#hassette-app-reload-changed). See [When Code Edits Take Effect](../web-ui/manage-apps.md#when-code-edits-take-effect).

```bash
hassette app reload my-app --yes
hassette app reload my-app --instance office --yes
```

!!! warning
    `stop` and `reload` prompt for confirmation by default, except `reload --changed`. In non-interactive
    contexts (scripts, cron, CI) pass `--yes`. Without it, the command exits 0
    without performing the action. With `--json`, it skips the prompt and exits 1
    with a usage error.

### `hassette app reload --changed` { #hassette-app-reload-changed }

Loads edited code and app config from disk, then restarts only the apps those edits affect. The command deploys a change, such as after a `git pull`, without restarting Hassette. Hassette stays connected to Home Assistant. It doesn't prompt.

```bash
hassette app reload --changed
```

The command prints how many apps were reloaded, started or stopped. A line follows for each app that failed or was refused. The exit code is 1 if any of those apps failed, or was refused because it [needs a Hassette restart](../operating/index.md#instances-that-need-a-restart). The other affected apps still run the new code. An app you stopped by hand isn't reported, even if it needs a restart.

An app that had already failed isn't tried again unless an edit affects it, so running the command again after a failed deploy exits 0. `hassette app` lists the failed apps, and `hassette app reload --all` tries them again.

If `hassette.toml` is invalid, nothing is reloaded. The error names the setting to fix.

It waits until every restart has finished, however long that takes. Pressing Ctrl-C stops the command, not the reload.

A setting that only a Hassette restart puts in use is named in the output. With `--json`, it prints `apps`, `counts` and `settings_needing_restart`. `apps` lists what happened to each app and its instances. See [Reload changed](../web-ui/manage-apps.md#reload-changed) for what it loads and which apps it leaves alone.

### `hassette app reload --all` { #hassette-app-reload-all }

Loads the same edits as `--changed`, then restarts every running or failed app, even when nothing changed. [Reload all](../web-ui/manage-apps.md#reload-all) says when that is needed. Prompts for confirmation unless `--yes` is passed. Its output and exit code are those of `--changed`.

```bash
hassette app reload --all --yes
```

### `hassette app instances <key>`

Lists every instance of an app, one row each. Columns: instance name, status, whether the instance is in the current config, the needs-restart flag, and the error message of a failed instance. Find instance names here for any `--instance` flag.

```bash
hassette app instances my-app
```

`In Config` is `False` for an instance still tracked after its config block was removed. Such an instance accepts only `stop`. `Restart` shows `yes` when a teardown left work running, and only a hassette restart clears it. [`hassette status`](#hassette-status) shows the reason and pending tasks for each flagged instance.

`--json` prints the app summary that `GET /api/apps/{key}` returns, with the full `instances` list.

### `hassette app debug <key> on|off` { #hassette-app-debug-key-onoff }

Turns debug capture on or off for an app, or for one instance with `--instance`. While capture is on, the app's own logger and the framework loggers it owns log at `DEBUG`, and every line is stored, so `hassette log --app <key> --author all` shows it. Capture ends at `off`, a Hassette restart, or a config change that disables or removes the app or instance. The command doesn't prompt, and it responds while another action on the app is still running. With `--instance`, it calls `PUT /api/apps/{key}/instances/{instance_name}/debug`. [Debug Capture for One App](../operating/log-levels.md#debug-capture-for-one-app) covers what it changes.

```bash
hassette app debug my-app on
hassette app debug my-app off --instance office
```

### `hassette app health <key>`

Reports health metrics for an app: error rate, overall health status, last activity, and average handler and job duration. An average shows `—` when nothing of that kind ran in the window. The job average leaves out skipped runs, so it also shows `—` when every job run was skipped.

```console
$ hassette app health bus_handler_app
╭───────────── App Health ─────────────╮
│  error_rate               0.0        │
│  error_rate_class         good       │
│  health_status            excellent  │
│  last_activity_ts         —          │
│  handler_avg_duration_ms  —          │
│  job_avg_duration_ms      —          │
╰──────────────────────────────────────╯
```

Health counts every run in the window, including runs of handlers and jobs removed since. `hassette dashboard` uses the same rule, so the two agree unless `--instance` or `--since` narrows `app health`.

??? note "Runs that drop out of health"
    Health reads stored executions. Retention deletes old ones, so those runs stop counting.

`--instance` and `--since` scope the metrics window:

```bash
hassette app health my-app --instance office --since 6h
```

### `hassette app activity <key>`

Recent handler invocations and job executions for an app, as a unified activity feed. Columns: ID, kind (`handler` or `job`), status, app key, handler name, duration, timestamp, and error type.

```bash
hassette app activity my-app --since 30m --limit 20
```

### `hassette app config <key>`

The settings of each configured instance of an app, with secrets masked. A running instance lists every declared field. A stopped one lists what its config entry sets.

```bash
hassette app config my-app
```

### `hassette app source <key>`

The source of an app: its filename, line count, and full file contents.

```bash
hassette app source my-app
```

### Flags

| Flag            | Applies to                        | Description                                              |
| --------------- | ---------------------------------- | -------------------------------------------------------- |
| `--instance`    | `health`, `activity`, `start`, `stop`, `reload`, `debug` | Filters to (read commands) or targets (action commands) a specific app instance by name. Without it, read commands cover every instance of the app. |
| `--since`       | `health`, `activity`               | Time window for metrics. See [formats](#--since-format). |
| `--source-tier` | `health`                           | Filters by source tier — `app` is your code, `framework` is Hassette internals. See [Shared Flags](#shared-flags). |
| `--limit`       | `activity`                         | Maximum records to return.                               |
| `--yes`         | `stop`, `reload`                   | Skip confirmation prompt.                                 |
| `--json`        | all                                 | Outputs as JSON.                                         |

## `hassette listener`

Lists all registered event bus listeners, or shows invocation history or near-misses for a specific listener. A listener is the registered subscription that connects a handler (a function in your app) to an event — see [Bus](../core-concepts/bus/index.md).

```console
$ hassette listener
┏━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━┳━━━━━━┳━━━━━┳━━━━━━┓
┃ ID ┃ App             ┃ Target             ┃ Kind         ┃ Handler         ┃ Total ┃ OK ┃ Fail ┃ Avg ┃ Last ┃
┡━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━╇━━━━━━╇━━━━━╇━━━━━━┩
│ 10 │ bus_handler_app │ light.kitchen_main │ state change │ on_light_change │ 0     │ 0  │ 0    │ 0ms │      │
└────┴─────────────────┴────────────────────┴──────────────┴─────────────────┴───────┴────┴──────┴─────┴──────┘
```

Each row shows the listener ID, app key, target, listener kind, handler, counts, duration, and last invocation time. State and attribute listeners use the entity ID as target; event listeners use the event name.

Passing a listener ID shows its invocation history:

```bash
hassette listener 10 --since 1h --limit 20
```

The invocation table shows status, duration, error type, error message, timestamp, and execution ID for each invocation.

Adding `--misses` shows the events that reached the listener but didn't run it, with one row per hour, reason, and filter:

```console
$ hassette listener 42 --misses --since 1h
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━┓
┃ Hour             ┃ Reason    ┃ Filter ┃ Count ┃ Last    ┃ Entity            ┃ Old → New        ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━┩
│ 2026-11-12 10:00 │ filter    │ → open │ 14    │ 3m ago  │ cover.garage_door │ closed → opening │
│ 2026-11-12 10:00 │ throttled │        │ 3     │ 25m ago │ cover.garage_door │ opening → open   │
└──────────────────┴───────────┴────────┴───────┴─────────┴───────────────────┴──────────────────┘
```

`Hour` is the start of the hour in local time. `Filter` names the filter that said no, for the `filter` reason. `Entity` and `Old → New` describe the last event dropped that way in that hour. [Listener Near-Misses](../core-concepts/database.md#listener-near-misses) lists every reason. `--since` keeps rows whose last drop is inside the window, and `--limit` caps the row count.

### Flags

| Flag                   | Description                                                    |
| ---------------------- | -------------------------------------------------------------- |
| `--app <key>`          | Filters to listeners belonging to this app.                    |
| `--instance <name>`    | Filters to a specific app instance. Requires `--app`.          |
| `--since <duration>`   | Time window for invocation counts and history.                 |
| `--source-tier <tier>` | Filters by `app`, `framework`, or `all`.                       |
| `--limit <n>`          | Maximum invocation records (when viewing a specific listener). |
| `--misses`             | Shows near-misses instead of invocations. Requires a listener ID. |
| `--json`               | Outputs as JSON.                                               |

`--app`, `--instance`, and `--source-tier` filter the listener list only. Passing any of them with a listener ID exits with a usage error.

**API endpoints:**

- `hassette listener` hits `GET /api/bus/listeners`
- `hassette listener --app <key>` hits `GET /api/telemetry/app/{key}/listeners`
- `hassette listener <id>` hits `GET /api/telemetry/listener/{id}/executions`
- `hassette listener <id> --misses` hits `GET /api/telemetry/listener/{id}/misses`

## `hassette job`

Lists all scheduled jobs, or shows execution history for a specific job. A job is a function registered with the [Scheduler](../core-concepts/scheduler/index.md) to run at a time or interval.

```console
$ hassette job
┏━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━┳━━━━━━┳━━━━━━━━━┳━━━━━┳━━━━━━━━━━┓
┃ ID ┃ App        ┃ Handler          ┃ Trigger  ┃ Status    ┃ Mode   ┃ Total ┃ OK ┃ Fail ┃ Skipped ┃ Avg ┃ Next Run ┃
┡━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━╇━━━━━━╇━━━━━━━━━╇━━━━━╇━━━━━━━━━━┩
│ 1  │ config_app │ refresh_forecast │ interval │ Scheduled │ single │ 0     │ 0  │ 0    │ 0       │ 0ms │ in <1m   │
└────┴────────────┴──────────────────┴──────────┴───────────┴────────┴───────┴────┴──────┴─────────┴─────┴──────────┘
```

Each row shows the job ID, app key, job name (under **Handler**), trigger type, schedule status (`scheduled`, `waiting`, `completed`, or `manual`), mode, execution counts, average duration, and next run time. `Skipped` counts runs where the job's predicate returned `False` and the handler never ran. Those runs still count toward `Total`, so a job showing `Total 68 / OK 0 / Fail 0 / Skipped 68` is being filtered out entirely rather than failing.

`Total` also counts two outcomes the table leaves out: `cancelled` (the run was cancelled before it finished) and `timed_out` (the run exceeded its job timeout). When `Total` is larger than `OK + Fail + Skipped`, the difference is cancelled or timed-out runs. A `restart`-mode job cancels its running invocation every time the next tick arrives first, so a busy `restart` job builds up cancelled runs during normal operation (see [execution modes](../core-concepts/scheduler/execution-modes.md#cancelled-counts)). Outside `restart` mode, cancellations usually come from Hassette or the app shutting down mid-run. `hassette job --json` reports both counters per job, and `hassette job <id>` shows the status of each individual run.

The Next Run column shows a relative time when one is scheduled. Otherwise it shows status-aware placeholder text: `Timing unavailable.`, `Waiting for entity time.`, `Schedule completed.`, `Schedule stopped after trigger error.`, `Legacy status unknown.`, or `Manual only.` The cell is blank only when the server reports a status this CLI version doesn't recognize.

Passing a job ID shows its execution history:

```bash
hassette job 1 --limit 20
```

The execution table shows status, duration, error type, error message, timestamp, and execution ID for each run.

### `hassette job trigger <id>`

Fires a job once, right now, outside its normal schedule. The job ID comes from the ID column of `hassette job`.

```console
$ hassette job trigger 1
╭──────── Job Trigger ─────────╮
│  status    accepted          │
│  job_id    1                 │
│  job_name  refresh_forecast  │
╰──────────────────────────────╯
```

`accepted` means the scheduler queued the run. The job's mode decides what happens when a run is already in progress. A job that was never registered, or has since been removed, fails with a 409 and exit code 1. `hassette job` lists the current IDs. `--json` prints the response object on success and a JSON error document on failure.

### Flags

| Flag                   | Description                                              |
| ---------------------- | -------------------------------------------------------- |
| `--app <key>`          | Filters to jobs belonging to this app.                   |
| `--instance <name>`    | Filters to a specific app instance. Requires `--app`.    |
| `--since <duration>`   | Time window for execution history.                       |
| `--source-tier <tier>` | Filters by `app`, `framework`, or `all`.                 |
| `--limit <n>`          | Maximum execution records (when viewing a specific job). |
| `--json`               | Outputs as JSON.                                         |

`--app`, `--instance`, and `--source-tier` filter the job list only. Passing any of them with a job ID exits with a usage error.

**API endpoints:**

- `hassette job` hits `GET /api/scheduler/jobs`
- `hassette job --app <key>` hits `GET /api/telemetry/app/{key}/jobs`
- `hassette job <id>` hits `GET /api/telemetry/job/{id}/executions`
- `hassette job trigger <id>` hits `POST /api/scheduler/jobs/{id}/trigger`

## `hassette log`

Recent log entries from the database. Log persistence is always enabled and has no setting to turn it off, but it can fail to start. If this returns nothing, check `log_persistence_active` in [`hassette status`](#hassette-status). Every line a logger writes at its current level is stored, so `DEBUG` lines appear once that logger is at `DEBUG`.

```console
$ hassette log --author all --limit 5
┏━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ When    ┃ Level   ┃ Author    ┃ App    ┃ Instance ┃ Function        ┃ Message                              ┃
┡━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 30s ago │ INFO    │           │ my_app │ my_app   │ on_initialize   │ Hello from Hassette!                 │
│ 31s ago │ INFO    │ framework │        │          │ run_forever     │ Hassette is running.                 │
│ 31s ago │ INFO    │ framework │        │          │ run_forever     │ All services started successfully.   │
│ 45s ago │ WARNING │           │ my_app │ my_app   │ on_light_change │ Kitchen light reported no brightness │
│ 50s ago │ ERROR   │ framework │ my_app │ my_app   │ call_service    │ Failed to call service light.turn_on │
└─────────┴─────────┴───────────┴────────┴──────────┴─────────────────┴──────────────────────────────────────┘
```

A line logged with an exception shows the exception's type and message, such as `ValueError: kaboom`, under its message. A line logged with `stack_info=True` shows its call stack there. `--json` has the full traceback in `exc_info` and the call stack in `stack`, and the dashboard's log detail shows both.

By default, the list holds app-authored lines plus Hassette's own lines at `WARNING` and above. `--author all` adds the rest of Hassette's lines. The Author column marks Hassette's lines `framework`. `--author app` and `--author framework` show only one side.

`--level error` shows only lines at that exact level, not that level and above. The level is case-insensitive, and an unknown level exits with the server's error. Hassette's own lines below `WARNING` stay hidden under `--level` too, so add `--author framework` or `--author all` to see its `INFO` lines.

`--around` shows what was logged around a past moment, with the time of each line. It takes the same times as [`hassette timeline`](#hassette-timeline), so the two can be read side by side:

```bash
hassette log --around 2026-05-22T05:00:00                      # 15 minutes either side of 5 AM
hassette log --around 2026-05-22T05:00:00 --window 1m --app porch
```

The list is newest first here too. If the window holds more lines than `--limit`, the oldest are left out and the command says where the list starts.

### Flags

| Flag                   | Description                              |
| ---------------------- | ---------------------------------------- |
| `--app <key>`          | Filters to log entries from this app.    |
| `--instance <name>`    | With `--app`, only this instance.        |
| `--since <duration>`   | Time window filter. Can't be combined with `--around` or `--window`. |
| `--around <time>`      | The moment to look around, in the [`--since` formats](#--since-format). |
| `--window <duration>`  | How far either side of `--around` to look (15 minutes by default), or how far back from now without it. An older server that can't end a list at a past moment gets an error. |
| `--limit <n>`          | Maximum number of entries to return. Defaults to 100, or with `--around` or `--window` to 2000, the most the server returns. |
| `--author <author>`    | Filters by `app`, `framework`, or `all`. |
| `--level <level>`      | Shows only lines at this level.          |
| `--json`               | Outputs as JSON.                         |

**API endpoint:** `GET /api/logs/recent`

## `hassette execution`

One execution, a single run of a handler or job identified by its UUID: its outcome, what triggered it, the writes it sent to Home Assistant, and its log entries. Get the UUID from the `Execution ID` column of `hassette listener <id>` or `hassette job <id>` output.

```bash
hassette execution a1b2c3d4-e5f6-7890-abcd-ef1234567890
```

The execution UUID appears in the Execution ID column of `hassette listener <id>` and `hassette job <id>` output. [Workflows](workflows.md) covers the full drill-down pattern.

A summary block comes first: kind, status, when it started, and how long it ran. For a handler run it also has a Trigger section with the event's topic, the entity, the change (`off → on`), the context id, parent id, and origin. When the run was set off by another app's write, `caused_by` names that app, its run, and the write (see [API writes](../core-concepts/database.md#api-writes)). Job runs have no Trigger section.

Next comes a table of the [API writes](../core-concepts/database.md#api-writes) the run sent: when each was sent, its kind, operation (such as `light.turn_on`), target, outcome, and error code. A `pending` outcome means Home Assistant hasn't answered yet. When the run made more writes than `--limit`, a notice on stderr says how many are shown. The table is left out when the run made no writes.

The last table shows timestamp, level, author, function name, location (file name and line number, such as `stair_lights.py:44`), and message for each log entry captured during that execution. Like `hassette log`, it leaves out Hassette's own lines below WARNING unless `--author all` is passed.

Execution records are written in batches, so a run from the last few seconds may not have one yet, and retention eventually removes old ones. When there's no record, the command still shows the writes and logs and prints "Execution record not found" on stderr. Retry in a few seconds if the run just happened.

With `--json`, the output is the server's response as served: `{"execution": {...}, "api_writes": [...], "api_writes_truncated": false, "logs": [...], "logs_truncated": false, "retention_expired": false}`. `execution` is `null` when there's no record yet, and the command still exits 0, so check for `null` rather than the exit code. The trigger is under `execution.trigger`, which is `null` for job runs. Each write includes its `data`, which the table leaves out; it's stored unredacted, so check it for credentials before sharing the output.

### Flags

| Flag                | Description                              |
| ------------------- | ---------------------------------------- |
| `--limit <n>`       | Maximum number of API writes, and separately of log entries, to return. |
| `--author <author>` | Filters log entries by `app`, `framework`, or `all`. Writes aren't filtered. |
| `--json`            | Outputs as JSON.                         |

**API endpoint:** `GET /api/executions/{execution_id}`

## `hassette blocking`

Blocking calls that stalled the event loop, grouped by the line of app code to fix. Without `--app`, it lists findings for every app, then the recent stalls that no app is credited with. Those are split by reason: `displaced` means a task belonging to no app held the loop while a handler or job was waiting. `framework` covers a Tier 2 call made outside every app's handlers, jobs and lifecycle hooks (a `where=` filter counts as outside), and a Tier 1 stall while the loop was running no task. [Blocking-Call Detection](../core-concepts/blocking-io-detection.md#finding-blocking-calls) explains what each column means.

```console
$ hassette blocking --since 7d
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┓
┃ App              ┃ Instances         ┃ Call site                    ┃ Calls into                   ┃ Count ┃ Max   ┃ Last seen ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━╇━━━━━━━━━━━┩
│ presence         │ bedroom, office   │ presence.py:44 in refresh    │ requests/api.py get          │ 4     │ 5.0s  │ 30m ago   │
│ car_climate      │ car_climate       │ calendar_service.py:98 in    │ gcsa/_services/events_servi… │ 9     │ 534ms │ 2h ago    │
│                  │                   │ get_calendar_events          │ get_events                   │       │       │           │
│ garage_proximity │ garage_proximity  │ call site not captured       │                              │ 3     │ 212ms │ 2d ago    │
│                  │                   │ (on_phone_arrive)            │                              │       │       │           │
└──────────────────┴───────────────────┴──────────────────────────────┴──────────────────────────────┴───────┴───────┴───────────┘

Loop stalls credited to no app: 3 (1 displaced, 2 framework)
┏━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ When    ┃ Reason    ┃ Stall      ┃ App code in stack         ┃
┡━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 30m ago │ displaced │ 5.0s       │ presence.py:44 in refresh │
│ 5h ago  │ framework │ 140ms      │                           │
│ 2d ago  │ framework │ time.sleep │                           │
└─────────┴───────────┴────────────┴───────────────────────────┘
```

With `--app`, only that app's findings are shown, across all its instances unless `--instance` names one. A call site that several instances hit is one row, and the Instances column names them. `--instance` without `--app` exits with a usage error. Counts are exact. When a window holds more call sites than one response returns, a note on stderr says the least recently seen call sites are omitted; narrow `--since` to see them.

The Stall column shows how long the loop was held. A [Tier 2](../core-concepts/blocking-io-detection.md) row records no duration, so it names the intercepted call instead, such as `time.sleep`.

### Flags

| Flag                   | Description                                         |
| ---------------------- | --------------------------------------------------- |
| `--app <key>`          | Shows only this app's findings.                     |
| `--instance <name>`    | With `--app`, selects the instance.                 |
| `--since <duration>`   | Time window filter. Without it, covers all retained events. |
| `--json`               | Outputs as JSON. Without `--app`, one document with `findings` and `unattributed` keys. With `--app`, the findings response: a `findings` array and a `truncated` flag. |

**API endpoints:** `GET /api/telemetry/blocking/findings` and `GET /api/telemetry/blocking/unattributed`; with `--app`, `GET /api/telemetry/app/{app_key}/blocking`

## `hassette timeline`

What Hassette recorded around a moment, oldest first: handler and job runs, restarts, Hassette's own services failing and recovering, and changes to apps, blocked apps and the Home Assistant connection. With `--app`, it narrows to that app and adds its near misses and its writes to Home Assistant; restarts, service failures and connection changes stay, since they affect every app.

It reports what was recorded and draws no conclusions about what was up. A missing row doesn't prove nothing happened: rows are written best-effort, age out with retention, and a near miss takes about 30 seconds to appear.

```bash
hassette timeline                                          # the last 15 minutes
hassette timeline --around 2026-05-22T05:00:00             # 15 minutes either side of 5 AM
hassette timeline --around 2h --window 5m --app porch      # around two hours ago, one app
```

A process that ended without stopping (a crash, a kill or a power loss) is shown at its last heartbeat. The crash itself came up to one [`database.heartbeat_interval_seconds`](../core-concepts/configuration/index.md) later, and the command says so. It also says when records in the range were lost or removed to stay under the size limit, and when older rows didn't fit. A run that failed, timed out or had a call refused ends with its execution ID, for [`hassette execution`](#hassette-execution).

### Flags

| Flag                  | Description                                         |
| --------------------- | --------------------------------------------------- |
| `--around <time>`     | The moment to look around, in the [`--since` formats](#--since-format). Without it, the command looks back from now. |
| `--window <duration>` | How far either side of `--around` to look, or how far back from now without it: `30s`, `15m` (the default), `2h`, `1d` or `1w`. |
| `--app <key>`         | Only this app, with its near misses and writes. |
| `--instance <name>`   | With `--app`, only this instance. |
| `--limit <n>`         | The most rows to list, newest kept. Defaults to 5000, which is also the most. When rows are left out, the command says where the list starts. |
| `--json`              | Outputs the response as JSON: `entries` (newest first), `next_cursor`, `losses` (what was lost in the range, or `null` when that couldn't be read), `removed_before` (how far back the [size limit](../core-concepts/database.md#how-retention-works) removed runs and calls, when that reaches into the range) and `heartbeat_interval_seconds`. |

**API endpoint:** `GET /api/timeline`. It also filters by entry type, handler, result and search text, and pages with `cursor`; `GET /api/timeline/counts` totals each handler's runs by result.

## `hassette dashboard`

Per-app health status, invocation counts, error counts, average handler and job duration, and last activity, across all of an app's instances. Reads the same data as the web UI's Apps page, with counts over all retained history. Use it for the long view; `hassette app` covers the last hour, and `hassette app health` breaks down one app. An average is blank when nothing of that kind ran.

```console
$ hassette dashboard
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━┓
┃ App             ┃ Status  ┃ Invocations ┃ Errors ┃ Handler Avg ┃ Job Avg ┃ Last Active ┃ Health    ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━┩
│ config_app      │ running │ 0           │ 0      │             │         │             │ excellent │
│ trivial_app     │ running │ 0           │ 0      │             │         │             │ excellent │
│ bus_handler_app │ running │ 0           │ 0      │             │         │             │ excellent │
└─────────────────┴─────────┴─────────────┴────────┴─────────────┴─────────┴─────────────┴───────────┘
```

`--json` rows have the same `app` and `activity` keys as [`hassette app`](#hassette-app). If the server couldn't compute an app's counts and health, those cells are blank (never `0` or `excellent`) and a warning on stderr names the missing parts. `activity_buckets` and `last_error` only exist for a time window, so they are always `null` here. `refused_calls` covers all kept history.

**API endpoint:** `GET /api/telemetry/app-grid`

## `hassette config`

The resolved Hassette configuration, as loaded from all sources (TOML, env vars, defaults). Renders as a key-value panel showing the full configuration tree, including nested sections like `web_api`, `apps`, and `lifecycle`.

```bash
hassette config
```

The panel appends `(default)` to each top-level entry that equals its default for the running mode (development or production). A nested group carries the mark on its section header, and only when the whole group matches. Fields with no fixed default, such as `config_dir` and `data_dir`, never get the mark, and neither does a group containing one. The `--json` output holds the raw values with no marks.

**API endpoint:** `GET /api/config`

## `hassette telemetry`

Hassette records every handler invocation and job execution to an internal database. This command shows its statistics: record counts, whether any records were dropped under load or shutdown, and error handler failures.

```console
$ hassette telemetry
╭─────── Telemetry Status ────────╮
│  degraded                false  │
│  dropped_overflow        0      │
│  dropped_exhausted       0      │
│  dropped_shutdown        0      │
│  dropped_filtered        0      │
│  error_handler_failures  0      │
╰─────────────────────────────────╯
```

`dropped_filtered` counts routine framework records skipped by sampling, so it grows on a healthy instance. The other counters should stay at zero: a non-zero `dropped_*` value means records were lost, and `error_handler_failures` counts error handlers that raised or timed out.

When the database is unreachable, the endpoint returns HTTP 503 with `degraded: true`. The command treats that as a valid status — it prints the response and exits 0, so scripts can read the degraded state instead of catching a CLI error.

**API endpoint:** `GET /api/telemetry/status`

## Shared Flags

These flags appear across multiple commands.

| Flag                   | Format                       | Commands                                                     | Description                                                                                                                                 |
| ---------------------- | ---------------------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `--app <key>`          | string                       | `listener`, `job`, `log`, `timeline`, `blocking`             | Filters results to a specific app key.                                                                                                      |
| `--instance <name>`    | string                       | `listener`, `job`, `log`, `timeline`, `blocking`, `app health`, `app activity`, `app start`, `app stop`, `app reload`, `app debug` | Filters to (read commands) or targets (action commands) a specific app instance by name. Requires `--app` for `listener`/`job`/`log`/`timeline`/`blocking`; requires the positional `<key>` for all `app` subcommands.         |
| `--since <duration>`   | relative or absolute         | `listener`, `job`, `log`, `blocking`, `app health`, `app activity` | Time window for filtering. See [`--since` format](#--since-format).                                                                         |
| `--limit <n>`          | integer                      | `log`, `timeline`, `execution`, `app activity`, per-ID commands | Maximum number of records to return.                                                                                                        |
| `--around <time>`      | relative or absolute         | `log`, `timeline`                                            | The moment to look around. |
| `--window <duration>`  | relative                     | `log`, `timeline`                                            | How far either side of `--around` to look (15 minutes by default), or how far back from now without it. |
| `--source-tier <tier>` | `app`, `framework`, or `all` | `listener`, `job`, `app health`                              | Filters by source tier. `app` returns user automation records. `framework` returns internal Hassette component records. `all` returns both. |
| `--author <author>`    | `app`, `framework`, or `all` | `log`, `execution`                                           | Filters log lines by who wrote them. `app` returns lines from app code. `framework` returns lines Hassette wrote. `all` returns both. Omitted, it returns app lines plus framework lines at WARNING and above. |
| `--json`               | n/a                          | all but `run`                                                | Outputs as JSON. See [Output Modes](configuration.md#output-modes).                                                                         |

### Global flags

These flags apply to every command and can go before or after the subcommand name, for example `hassette --json app` or `hassette app --json`.

| Flag              | Aliases       | Description                                                                                  |
| ----------------- | ------------- | ---------------------------------------------------------------------------------------------- |
| `--config-dir`    | n/a           | Directory to read `hassette.toml` and `.env` from, instead of searching. Also the default home of the apps directory. |
| `--config-file`   | `-c`          | Path to the TOML configuration file, instead of searching.                                    |
| `--env-file`      | `-e`, `--env` | Path to the `.env` file, instead of searching.                                                 |
| `--json`          | n/a           | Outputs results as JSON.                                                                       |
| `--debug`         | n/a           | Shows the full HTTP response on CLI errors.                                                    |
| `--server-url`    | `-s`          | Base URL of a remote Hassette instance to connect to. See [Discovery Order](configuration.md#discovery-order). |
| `--no-verify-ssl` | n/a           | Disables TLS certificate verification for the resolved target.                                |

### --since format { #--since-format }

`--since` accepts relative durations and absolute timestamps.

**Relative durations** use a number followed by a unit suffix:

| Suffix | Unit    | Example |
| ------ | ------- | ------- |
| `s`    | seconds | `30s`   |
| `m`    | minutes | `15m`   |
| `h`    | hours   | `1h`    |
| `d`    | days    | `7d`    |
| `w`    | weeks   | `2w`    |

Compound durations such as `1h30m` are not supported — use the closest single unit instead, like `--since 90m`. Month and year units are not supported; use days.

**Absolute timestamps** use ISO 8601 format:

| Format                 | Example                     | Interpretation          |
| ---------------------- | --------------------------- | ----------------------- |
| Date only              | `2026-05-22`                | Midnight in local time. |
| Date and time (naive)  | `2026-05-22T14:00:00`       | Local time.             |
| Date and time (UTC)    | `2026-05-22T18:00:00Z`      | UTC.                    |
| Date and time (offset) | `2026-05-22T14:00:00-04:00` | Explicit offset.        |

Invalid values cause a non-zero exit with an error listing accepted formats.

### `--instance` resolution

`--instance` requires `--app` (or a positional `<key>` argument on `app health`, `app activity`, `app start`, `app stop`, `app reload`, and `app debug`). It takes the instance name, and the CLI checks it against the app's instances first: if no instance matches, it exits non-zero and lists the available names. When the CLI can't read the app list, it skips the check and the server answers for the name.

The check also rejects the old name of a renamed or removed instance, even though the API keeps that instance's history readable until retention deletes it.

Without `--instance`, read commands cover every instance of the app, including runs under a name that was since renamed or removed, until retention deletes them.

`--instance` without an app context exits non-zero with a usage error.
