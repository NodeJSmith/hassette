# Database

Hassette keeps its history in a local SQLite database, `hassette.db`: what ran, what triggered it, what it sent to Home Assistant, and what was logged. The [web UI](../web-ui/index.md) and the [CLI](../cli/index.md) read it to show what happened, including before the last restart.

Records are kept for 30 days by default, set by [`retention_days`](#configuration). An hourly cleanup deletes older ones, and the oldest go sooner if the database passes [`max_size_mb`](#by-size).

The database is a required part of Hassette, and no setting turns it off. Hassette won't start if it can't open or create the file, and it stops if writes keep failing. [Degraded Mode](#degraded-mode) covers each failure.

## Which File Holds What {#files}

Hassette writes four kinds of database file. Only `hassette.db` is safe to delete, with Hassette stopped.

| File | Holds | Deleting it costs |
|---|---|---|
| `hassette.db` | History: runs, API writes, logs, restarts, and the list of registered listeners and jobs | The history. Apps, listeners and jobs are registered again at the next start, and listener and job IDs can change. |
| `hassette-state.db` | The values of [entities that apps declare](apps/integration-entities.md) | Every declared switch, sensor and binary sensor goes back to its default. |
| `hassette-auth.db` | The web UI's [account and API tokens](../web-ui/sign-in.md#where-the-account-is-kept) | The account and every token. Account setup is required again. |
| `store.db`, one per app instance | What an app saved in [`self.store`](store/index.md) | Everything that app instance saved. |

The last three hold data that exists nowhere else, so Hassette never deletes or replaces them. When `hassette-auth.db` is damaged or was written by a newer Hassette, nobody can log in, but every app runs (see [Account File Refused](../troubleshooting.md#account-file-refused)). When one of the other two is, the apps that use it don't start until the file is restored or deleted, or Hassette is upgraded (see [Store File Refused](../troubleshooting.md#store-file-refused) and [Entity State File Refused](../troubleshooting.md#entity-state-file-refused)).

| Install | `hassette.db` | `hassette-state.db` and `hassette-auth.db` | `store.db` |
|---|---|---|---|
| Local or Docker | `{data_dir}/` | `{data_dir}/` | `{data_dir}/{app_key}/{instance_name}/store/` |
| Home Assistant add-on | `/data/` | `/config/data/` | `/config/data/{app_key}/{instance_name}/store/` |

In Docker, [`data_dir`](configuration/index.md#data-directory-and-upgrades) is `/data`. [`database.path`](#configuration) moves `hassette.db`, except in the add-on. [`store_key`](store/index.md#instance-scoped-directories) changes an app's store folder.

The rest of this page is about `hassette.db`.

## What Is Collected

Recording is automatic and needs no configuration.

| Record | What it answers | Table |
|---|---|---|
| [Handler runs](#handler-runs) | Did the handler run, what triggered it, and did it fail? | `executions` |
| [Job runs](#job-runs) | Did the job run, was it skipped, and did it fail? | `executions` |
| [API writes](#api-writes) | What did the app send to Home Assistant, and was it accepted? | `api_writes` |
| [Near-misses](#listener-near-misses) | Why didn't the handler run? | `listener_misses` |
| [Lifecycle history](#lifecycle-history) | When did an app, a service or the connection go down or come back? | `lifecycle_events` |
| [Log lines](../operating/log-levels.md) | What was logged at the time? | `log_records` |
| [Blocking calls](blocking-io-detection.md) | What froze the event loop? | `blocking_events` |
| Sessions | When did Hassette start, and how did it stop? | `sessions` |
| [Loss counts](#checking-telemetry-health) | How many records couldn't be saved? | `counter_slices` |
| [Registrations](#registration-persistence) | Which apps, listeners and jobs exist? | `app_manifests`, `listeners`, `scheduled_jobs` |

### Handler Runs

Every run of an app's bus handler produces a row in the `executions` table. Each row captures the start time, wall-clock duration, and outcome (`success`, `error`, `cancelled`, or `timed_out`). `error` and `timed_out` rows include the exception type and message. An `error` row also includes a traceback, unless an app's handler or job failed with one of Hassette's own exceptions (a `HassetteError` subclass). Hassette's own handlers are [filtered](#source-tier).

Each handler row also records what fired it: the event's topic (such as `hass.event.state_changed`), the entity, and the old and new value. It also records the event's context id, parent context id, and origin. The values are the entity's state, or the tracked attribute for an [`on_attribute_change`](bus/methods.md) listener. They're stored for reading, not parsing: a string as Home Assistant reports it, anything else as compact JSON. Either form is cut to 255 characters with a trailing `…`.

Values are stored without redaction. A listener on an entity that holds private data, such as a person's location or an `input_text`, keeps those values in the database for as long as the row lives.

For a `duration=` listener, the row describes the event that started the hold. For a `debounce=` listener, it describes the last event before the quiet period. Either can differ from the state when the handler ran.

### Job Runs

Every run of an app's [scheduled job](scheduler/index.md) produces a row in the same `executions` table. A `kind` column distinguishes handler rows from job rows. Jobs support one additional outcome: `skipped`, recorded when a [`where=` predicate](scheduler/index.md#conditional-execution) returns `False` at dispatch time. Skipped executions have zero duration.

### API Writes

Every write an app sends to Home Assistant through `self.api` produces a row in the `api_writes` table: `call_service` (including `turn_on`, `turn_off`, `toggle`, `notify` and the counter helpers), `fire_event`, `set_state`, `delete_entity`, and helper `create`, `update` and `delete`. That includes the action methods of an entity fetched with `self.api.get_entity`, such as `unlock`. The row is written when the call is sent, so a call still in flight already shows, and updated once Hassette learns how it ended. `hassette execution <id>` lists the writes a handler or job run made.

Each row records the app and instance, the run that made it (none for a write from `on_initialize`), the operation (such as `light.turn_on`), the target, the rest of the data, and the outcome. The data is cut to 2,048 characters.

| Outcome | Meaning |
| --- | --- |
| `pending` | Sent, and no answer yet. |
| `success` | Home Assistant's handler returned. It doesn't mean the device changed state. |
| `rejected` | Home Assistant answered with an error. `error_code` holds its code, or the HTTP status for `set_state` and `delete_entity`. |
| `connection_lost` | Sent, then the connection ended (or the request was abandoned) before an answer. The call may or may not have applied. |
| `unresolved` | Sent, but how it ended wasn't recorded. Usually Hassette restarted while the call was pending. The call may or may not have applied. |
| `not_sent` | Never reached Home Assistant, for example because the connection was down. |

A handler that times out or is cancelled doesn't stop Home Assistant from finishing the call, so its row keeps waiting for the answer. `set_state` and `delete_entity` rows become `connection_lost` instead. Writes made through `FakeApi` in tests aren't recorded.

When a recorded write triggers a handler run, the run's `trigger.caused_by` names the app and run that made the write. Only a direct match counts: a write that sets off a Home Assistant automation isn't reported on the automation's downstream runs.

A value wrapped in `SecretStr` is stored as `**********`, anywhere in a write's data. Home Assistant still receives the real value, so a lock code read from a `SecretStr` config field needs no unwrapping ([Passing secrets](api/methods.md#passing-secrets)). Every other value is stored as passed.

!!! warning "Unwrapped credentials are stored in plain text"
    Alarm and lock `code` values, password-mode helper values and tokens passed as plain strings land in the database unmasked. `hassette execution --json` prints them. Wrapping them in `SecretStr` before the call prevents both.

### Listener Near-Misses

When an event reaches an app listener and the handler doesn't run, Hassette counts it in the `listener_misses` table. Each row covers one listener, one hour, one reason and, for `filter`, the filter that said no. It holds the count, the first and last time, and the last such event's entity, old and new value, context and origin, stored the same way as a handler row's trigger. `hassette listener <id> --misses` lists them, newest first.

| Reason | What dropped the event |
| --- | --- |
| `filter` | A `where=` predicate, or an explicit `changed_from`, `changed_to` or `changed=`, returned `False`. The row names that filter. |
| `throttled` | `throttle=` was still waiting out its interval. |
| `debounce_superseded` | A newer event replaced it while `debounce=` was waiting. |
| `once_spent` | A `once=True` listener had already fired. |
| `busy` | `mode="single"` and the handler was still running. |
| `queue_full` | `mode="queued"` and the queue was full. |
| `backpressure` | `backpressure="drop_newest"` and every bus dispatch slot was in use (see [backpressure](bus/backpressure.md)). |
| `hold_cancelled` | A `duration=` hold ended early because the entity left the matching state. The row records the event that ended it. |
| `hold_recheck_failed` | A `duration=` hold ran out, but the state no longer matched when Hassette checked it again. |
| `hold_entity_missing` | A `duration=` hold ran out, but the entity was gone from Hassette's state cache. |

Only events the listener could have handled count. An event for another entity on a glob subscription records nothing. So does one the default change check drops, such as an attribute-only update on `on_state_change`. See [which filters count](bus/filtering.md#near-misses). A `where=` predicate that raises records an error execution, not a miss. Framework listeners record nothing.

An empty `--misses` result means no drops are stored for that listener in the window, not that it saw no events. Three things leave it empty. The subscription itself dropped the events, which records nothing (above). The drops happened in the last 30 seconds and aren't written yet. Or the listener ID doesn't exist, which also returns an empty list. `hassette listener --app <key>` lists the valid IDs.

### Lifecycle History

Every change to an app instance's status, to the Home Assistant connection, and to an app's block state, and each of Hassette's own services failing or recovering, produces a row in the `lifecycle_events` table, so "what happened around 05:00" stays answerable after a restart. Each row records the session, a `kind`, the previous and new status, a time, and a `details` JSON object. [`hassette timeline`](../cli/commands.md#hassette-timeline) lists these rows together with runs, near-misses, writes and restarts.

| Kind | Written when | Subject | `details` |
| --- | --- | --- | --- |
| `app` | An instance's status changes, for example `starting` to `running` or `running` to `failed` | App key and instance name | The exception type on `failed`; the reason and pending tasks when the instance needs a Hassette restart |
| `connection` | The connection state changes: `disconnected`, `connecting`, `waiting_for_core`, `connected` or `auth_failed` | None | The failure's cause on a reconnect or `auth_failed`, the core state on `waiting_for_core`, and the close code when the socket drops |
| `service` | One of the services `GET /api/health` lists moves to `failed` or `crashed`, or to `running` again afterwards | None | The service name, and the exception type and message on a failure |
| `block` | An app that `only_apps` or `run --app` leaves out is `blocked`, is `unblocked` when the filter changes, or is `removed` when it leaves the enabled config while blocked | App key | The block reason |
| `cleanup` | The [size limit](#by-size) removes app runs or API writes | None | How far back the removal reached |

!!! warning "A missing row doesn't mean nothing happened"
    Rows can be lost when the write queue is full or a slow shutdown abandons it, so a session's last rows can be missing. To see how a session ended, read its `session_end` row in `hassette timeline`.

### Source Tier

Hassette's own handlers and jobs, such as its WebSocket and scheduler services, are stored in the same tables as those of apps, marked as framework-tier. Their errors and slow runs are always recorded by default, and routine successes aren't. The `framework_record_*` [settings](#configuration) change that.

The Apps page and each app's page leave framework-tier runs out. `hassette listener --source-tier framework` and `hassette job --source-tier framework` list them.

??? note "Internal detail"
    Framework handlers are stored with `source_tier='framework'` and an `app_key` of the form `__hassette__.<ClassName>`, built from the component's Python class name, for example `__hassette__.BusService` or `__hassette__.Hassette`.

## Configuration

Every database setting has a default, so a config without a `[hassette.database]` section works. Hassette reads them at startup, so a change takes effect after a restart. [Configuration](configuration/index.md) covers `hassette.toml` itself.

```toml
--8<-- "pages/core-concepts/snippets/database/db_config.toml"
```

| Field | Type | Default | Description |
|---|---|---|---|
| `path` | path or null | `null` | Location of the SQLite database file. When null, Hassette stores the database at `{data_dir}/hassette.db` (`~/.local/share/hassette/v0/hassette.db` on Linux). |
| `retention_days` | integer | `30` | Days to keep app runs and most other history ([full list](#by-age)). Minimum: 1. Lowering it below 30 also requires lowering `framework_retention_days` and `logging.log_retention_days` to at most the new value. `log_retention_days` belongs to `[hassette.logging]` (see [Log Levels](../operating/log-levels.md)). Hassette refuses to start with a validation error when `framework_retention_days` or `logging.log_retention_days` exceeds `retention_days`. |
| `framework_retention_days` | integer | `30` | Days of framework-tier execution records to retain. Hassette's own handlers are tracked separately from app handlers, so lowering this window trims framework history without touching app records. Must be `<= retention_days`. |
| `max_size_mb` | float | `500` | Maximum live data in megabytes, not file size. Above it, the oldest records are deleted ([By Size](#by-size)). `0` disables the limit. |
| `framework_record_errors` | bool | `true` | Always persist framework-tier executions with any non-success status (errors, timeouts, cancellations, skips). When `false`, framework errors are sampled at the same rate as routine successes. |
| `framework_record_slow_ms` | float or null | `100.0` | Persist framework-tier executions whose duration exceeds this threshold (in milliseconds), regardless of status. `null` disables duration-based persistence. |
| `framework_record_sample_rate` | float | `0.0` | Fraction of routine (successful, fast) framework-tier executions to persist. `0.0` drops all routine framework executions; `1.0` persists everything. Values between 0 and 1 sample randomly. |

??? note "Advanced: queue, interval, and failsafe tuning"
    The remaining `[hassette.database]` fields tune internals. They rarely need changing; the symptoms below name the cases that do.

    **Write queues.** `write_queue_max` (default 2000) bounds the pending write queue; when full, new records are dropped and logged at ERROR, and automations are not affected. `execution_queue_max` (default 1000) bounds the queue of run records waiting to be saved the same way. `max_flush_interval_seconds` (default 5.0) forces a batch flush even when the batch-size threshold has not been reached. Raise the queue bounds when sustained event bursts log `Write queue full` or `DB write queue full` errors and memory headroom exists.

    `write_submit_timeout_seconds` (default 60.0) caps how long an awaited write waits in the queue before it starts. A long retention or size-failsafe pass holds the queue, and writes queued behind it would otherwise wait for the whole pass. On expiry, Hassette withdraws the write without running it. Batches of run records retry later. A write that has already started always runs to completion. A higher value tolerates slower storage during maintenance passes.

    As the run record queue fills, Hassette logs a rate-limited capacity WARNING. Two `[hassette.lifecycle]` fields tune the WARNING: `command_executor_capacity_warn_threshold` (default `0.75`) is the fraction of `execution_queue_max` that must be filled before the WARNING fires, and `command_executor_capacity_warn_rate_limit_seconds` (default `30.0`) is the minimum seconds between repeated WARNINGs. Once the queue is full, each dropped record logs a `Write queue full` ERROR and counts toward `dropped_overflow` in `hassette telemetry`. These fields are independent from the sync-handler pool's saturation WARNING (see [Sync-handler pool](../operating/index.md#sync-handler-pool)) — the two govern different subsystems and can be tuned separately.

    **Health and reads.** `heartbeat_interval_seconds` (default 30) is the gap between database health checks. A failed check counts toward `max_consecutive_heartbeat_failures` (default 3) only when no database write completed since the previous check. A long retention pass that keeps committing batches therefore never trips the limit. Reaching the limit fails the database service. That service is required, so Hassette shuts down and exits non-zero (see [Degraded Mode](#degraded-mode)). `read_timeout_seconds` (default 10.0) caps reads of the history. They run one at a time, and the limit counts from when a read starts. A read that reaches it is stopped and fails with `DatabaseUnavailableError`. So does one that waits three times the limit for its turn. `migration_timeout_seconds` (default 120) caps schema migrations at startup — raise it on slow storage with a large database.

    **Retention cadence.** `retention_interval_seconds` (default 3600) and `size_failsafe_interval_seconds` (default 3600) set how often the two maintenance routines run. Retention deletes `retention_delete_batch` rows per batch (default 1000), up to `retention_max_batches_per_target` batches per retention target per run (default 100); the next run picks up any remainder. The size failsafe deletes `size_failsafe_delete_batch` rows per batch (default 1000), up to `size_failsafe_max_iterations` batches per run (default 10). Shorter intervals keep the database closer to `max_size_mb` between runs.

### How Retention Works

Two cleanup routines run every hour in the background. One deletes records by age. The other deletes the oldest records when the database grows past `max_size_mb`. Neither interrupts automations or recording.

#### By Age

Each kind of record expires on its own setting:

| Setting | Default | Expires |
|---|---|---|
| `retention_days` | 30 | App runs, API writes, near-misses, lifecycle history, [blocking calls](blocking-io-detection.md) and [loss counts](#checking-telemetry-health) |
| `framework_retention_days` | 30 | Runs of Hassette's own handlers and jobs |
| `logging.log_retention_days` | 30 | Log lines |

Registrations of listeners and jobs that are no longer active, and records of past sessions, go once they ended more than `retention_days` ago and nothing kept refers to them.

An app removed from config is dropped after everything it left behind has aged out. Until then:

- Jump to stops listing the app as soon as it leaves config. The Apps page does too, unless one of its instances is flagged as needing a Hassette restart.
- The app's page still opens from a direct link.
- An app added back to config picks up whatever history remains.

!!! warning "One database per Hassette process"
    Hassette decides which apps were removed from its own config and running apps. Two instances sharing a `path` or `data_dir` would clear out each other's apps. Each needs its own.

#### By Size

`max_size_mb` limits live data: the database's in-use pages, not free pages or the WAL (SQLite's write-ahead log, a file beside the database). Above the limit, the oldest records are deleted in this order:

1. DEBUG log lines
2. Listener near-misses
3. Runs of Hassette's own handlers and jobs
4. Blocking calls
5. App runs, together with the API writes they made

Deletion stops when live data is back under the limit. Each kind is emptied before the next one starts.

After a cleanup deletes app runs, the app page and [`hassette timeline`](../cli/commands.md#hassette-timeline) say `History before <time> was removed to stay under the size limit`.

**Never deleted by size.** Log lines at INFO and above, lifecycle history, loss counts and sessions expire only by age. They explain what filled the database, and are normally small. If they alone exceed the limit, the database stays over it.

**DEBUG log lines go first** because they can outgrow everything else. If they arrive faster than one pass deletes them, the database stays over the limit. Turn off the `DEBUG` level that writes them, or raise `size_failsafe_max_iterations`.

**The file on disk.** Databases created by older versions may keep their size after rows are deleted. The limit still works, because it counts live data only.

## Registration Persistence

Listener and job registrations survive restarts. At startup, Hassette matches a listener by app, instance, `name=` and topic, and a job by app, instance and `name=`. A match keeps its ID and history, even when its predicate changed.

Changing a listener's `name=` or topic, or a job's `name=`, starts a new registration. The old one leaves the handler list and counts. Its past runs still count in the app's activity totals until they age out.

## Checking Database Health {#checking-telemetry-health}

**Can the history be read?** `hassette telemetry` reports `degraded: true` when it can't read the database file, or not within `read_timeout_seconds`. Its endpoint, `/api/telemetry/status`, answers HTTP 503 then. Failed writes don't set `degraded`, so watch the logs for those (see [Degraded Mode](#degraded-mode)).

**What was lost, and when?** The [Diagnostics page](../web-ui/diagnostics.md) counts the records and log lines Hassette couldn't save, except those lost in a crash or a shutdown that was cut short. `GET /api/diagnostics/counters` returns the same counts for a time range.

**Is Hassette itself healthy?** `hassette status` covers the process, its connection and its services. It doesn't check that the history can be read. [Configure Health Checks](../web-ui/health-endpoints.md) lists every health endpoint and which one to use for restarts, routing and monitoring.

**Execution history.** The commands go from a list to one run:

1. `hassette listener` and `hassette job` list every app listener or job with its ID. `--source-tier all` includes Hassette's own.
2. `hassette listener <id>` and `hassette job <id>` list its runs, with the error type and message of each failure. `--json` adds the traceback and the full `execution_id`, which the table shortens.
3. `hassette execution <execution_id>` shows one run's outcome, what triggered it, and the log lines it emitted.

`hassette log --app <key>` shows an app's recent log lines. [Command Reference](../cli/commands.md) covers each command, and [Workflows](../cli/workflows.md) walks through the full drill-down.

## Why a Record Is Missing

| Cause | How it shows |
|---|---|
| The handler never ran. | `hassette listener <id> --misses` lists [near-misses](#listener-near-misses). |
| The record aged out, or the size limit removed it. | The app page and `hassette timeline` say when the size limit removed history. [How Retention Works](#how-retention-works) covers both. |
| It was a routine run of one of Hassette's own handlers. | These aren't saved by default ([Source Tier](#source-tier)). |
| The log line was below its logger's level. | The logger never emitted it ([Log Levels](../operating/log-levels.md)). |
| The write queue was full, or a write failed. | The [Diagnostics page](../web-ui/diagnostics.md) counts each loss. |
| Hassette was killed or crashed first. | Records still in memory are lost, and nothing counts them. |
| The database was set aside or deleted. | The history starts empty. A WARNING names the [set-aside copy](#set-aside). |

## Degraded Mode

Disk exhaustion, a permissions error, or corruption can make the database unavailable. The effect on Hassette depends on what fails:

- **Reads fail.** The web UI and CLI can't show history. Failed reads alone don't stop automations. `/api/telemetry/status` reports `degraded` when it can't read one row of history from the file, so some corruption breaks pages without setting it.
- **Writes keep failing.** The database service fails after `max_consecutive_heartbeat_failures` health checks in a row (default 3) with no write progress. It is a required service, so Hassette exits non-zero. Automations stop until a restart policy or a manual start brings Hassette back. Each counted check logs an ERROR such as `Failed to update heartbeat with no write progress`.
- **The database can't be opened at startup**, for example because of its permissions or a full disk. Hassette exits non-zero before any app starts, and logs the reason. A restart policy repeats the failure until the cause is fixed.
- **The database is damaged at startup, or a newer version changed its format.** Hassette [sets it aside](#set-aside) and starts with an empty history. Apps start as usual.

Failed reads change the web UI until the database recovers:

- The Apps page says it couldn't check every app, or fails to load. [Registration data](#registration-persistence) lives in the same SQLite file.
- An app's page shows an error message.
- When the status endpoint reports `degraded`, "Can't read history" appears in the sidebar, or in the header menu on a phone. A banner on every page but Diagnostics says some of it may be missing or old.

### A Database That Can't Be Used {#set-aside}

When SQLite reports the file as damaged while Hassette opens it, or a newer version of Hassette changed its format, Hassette moves the file to `hassette.db.set-aside` in the same folder, with its `-wal` file if there is one. It then starts a new database and logs a WARNING that names both paths. Only one copy is kept: the next file set aside replaces it. The copy doesn't count toward `max_size_mb`, and is safe to delete, along with `hassette.db.set-aside-wal` if that's there.

After a rollback, the copy holds the history from before it. Once you've upgraded again, these commands put it back in place of the current history. The runs recorded since the rollback are lost, and rows older than `retention_days` are deleted at the next start.

=== "Docker"

    ```bash
    --8<-- "pages/core-concepts/snippets/database/db_restore_docker.sh"
    ```

=== "Local"

    ```bash
    --8<-- "pages/core-concepts/snippets/database/db_restore_local.sh"
    ```

The Home Assistant add-on keeps the copy in its private `/data` folder, which can't be opened, so these commands don't work there.

`hassette-state.db` and the app stores are never moved. See [Store File Refused](../troubleshooting.md#store-file-refused).

### Recovery

Three steps resolve most database failures. The commands assume the default paths (`/data` in Docker); a configured `database.path` replaces them. The Docker commands use `docker compose run`, which works even when the Hassette container has exited. `docker compose logs hassette`, or the terminal for a local install, shows which failure occurred.

1. **Disk space.** Run `df -h` on the directory that holds the database. Usage near 100% means the disk is full: free some space, or point `database.path` at a larger volume. In Docker, the new path must be on a mounted volume. A new path starts with empty history.
    - Docker: `docker compose run --rm --entrypoint df hassette -h /data`
    - Local: `df -h ~/.local/share/hassette/v0`
2. **File permissions.** Run `ls -l` on the database path. The user that runs Hassette (UID 1000 in the Docker image) needs write access to the file and its directory.
    - Docker: `docker compose run --rm --entrypoint ls hassette -la /data`
    - Local: `ls -la ~/.local/share/hassette/v0`
3. **Damage Hassette didn't set aside.** Startup checks only part of the file. Damage elsewhere shows up in the logs as `database disk image is malformed`. Stop Hassette, delete the database file with its `-wal` and `-shm` files, and start Hassette again. Only [history](#files) is lost.

=== "Docker"

    ```bash
    --8<-- "pages/core-concepts/snippets/database/db_recovery_docker.sh"
    ```

=== "Local"

    ```bash
    --8<-- "pages/core-concepts/snippets/database/db_recovery_local.sh"
    ```

=== "Home Assistant add-on"

    The add-on's `/data` folder can't be opened, and `database.path` is fixed there. A [backup](../getting-started/addon/operating.md#backups) leaves `hassette.db` out, so restoring one starts a new database.

    1. Take a backup of the add-on while it's running. If the add-on won't stay running, its backup holds the `self.store` and entity values from the last backup taken while it ran, and restoring it loses the changes since then.
    2. Restore that backup.

Hassette creates a new database at the next start. When the cause was disk space or permissions, only a restart is needed: `docker compose restart hassette`, or `hassette run`. An edited compose file needs `docker compose up -d hassette` instead.

`hassette telemetry` confirms that reads recovered: `degraded` reads `false`, and `/api/telemetry/status` returns HTTP 200. The degraded indicator and banner also disappear. Writes have recovered when the logs show no new `Failed to update heartbeat` or `Heartbeat write timed out` errors after a few minutes.

## Related Resources

- [Global Configuration](configuration/index.md): all configuration fields
- [App Store](store/index.md): durable storage for an app's own data
- [Command Reference](../cli/commands.md): every CLI command that reads the history
