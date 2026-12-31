# Database

Hassette keeps its history in a local SQLite database, `hassette.db`: what ran, what triggered it, what it sent to Home Assistant, and what was logged. The [web UI](../web-ui/index.md) and the [CLI](../cli/index.md) read it to show what happened, including before the last restart.

The database is a required part of Hassette, and no setting turns it off. Hassette won't start if it can't open or create the file, and it stops if writes keep failing. [Degraded Mode](#degraded-mode) covers each failure.

## Which File Holds What {#files}

Hassette writes three kinds of database file. Only `hassette.db` is safe to delete, with Hassette stopped.

| File | Holds | Deleting it costs |
|---|---|---|
| `hassette.db` | History: runs, API writes, logs, restarts, and the list of registered listeners and jobs | The history. Apps, listeners and jobs are registered again at the next start, and listener and job IDs can change. |
| `hassette-state.db` | The values of [entities that apps declare](apps/integration-entities.md) | Every declared switch, sensor and binary sensor goes back to its default. |
| `store.db`, one per app instance | What an app saved in [`self.store`](store/index.md) | Everything that app instance saved. |

The last two hold data that exists nowhere else, so Hassette never deletes or replaces them. When one is damaged or was written by a newer Hassette, the apps that use it don't start until the file is restored or deleted, or Hassette is upgraded (see [Store File Refused](../troubleshooting.md#store-file-refused) and [Entity State File Refused](../troubleshooting.md#entity-state-file-refused)).

| Install | `hassette.db` | `hassette-state.db` | `store.db` |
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

Values are stored without redaction. A listener on an entity that holds private data, such as a person's location or an `input_text`, keeps those values in the database for as long as the row lives. [`retention_days`](#configuration) sets how long that is, and a lower value keeps them for less time.

A duration listener's row describes the event that started the hold. A debounced listener's row describes the last event before the quiet period. Either can differ from the state when the handler ran. An `immediate=True` run has no old value and has origin `HASSETTE_SYNTHETIC`. It carries the context of the change that set the current state. A `where=` or hold predicate can raise while checking the current state, on an immediate fire or when a duration listener's hold ends. Its error row has the same old value, context, and origin. Rows written before this field was added have only the context id and origin.

### Job Runs

Every run of an app's [scheduled job](scheduler/index.md) produces a row in the same `executions` table. A `kind` column distinguishes handler rows from job rows. Jobs support one additional outcome: `skipped`, recorded when a [`where=` predicate](scheduler/index.md#conditional-execution) returns `False` at dispatch time. Skipped executions have zero duration.

### API Writes

Every write an app sends to Home Assistant through `self.api` produces a row in the `api_writes` table: `call_service` (including `turn_on`, `turn_off`, `toggle`, `notify` and the counter helpers), `fire_event`, `set_state`, `delete_entity`, and helper `create`, `update` and `delete`. That includes the action methods of an entity fetched with `self.api.get_entity`, such as `unlock`. The row is written when the call is sent, so a call still in flight already shows, and updated once Hassette learns how it ended. `hassette execution <id>` lists the writes a handler or job run made.

Each row records the app and instance, the run that made it (none for a write from `on_initialize`), the kind and operation (`light.turn_on`, the event type, or the helper domain), the target, the rest of the data, and the outcome. The target holds what Home Assistant acts on, whichever way the call passed it: `target={"entity_id": "light.porch"}` and `entity_id="light.porch"` both record `{"entity_id": ["light.porch"]}`. The data is a display string like the trigger values above, cut to 2,048 characters.

| Outcome | Meaning |
| --- | --- |
| `pending` | Sent, and no answer yet. |
| `success` | Home Assistant's handler returned. It doesn't mean the device changed state. |
| `rejected` | Home Assistant answered with an error. `error_code` holds its code, or the HTTP status for `set_state` and `delete_entity`. |
| `connection_lost` | Sent, then the connection ended (or the request was abandoned) before an answer. The call may or may not have applied. |
| `unresolved` | Sent, but how it ended wasn't recorded. This happens when Hassette restarts while the call is pending, or when more than 10,000 calls are waiting on an answer that no handler is still waiting for (fire-and-forget calls, or ones whose handler timed out) and this is the oldest. The call may or may not have applied. |
| `not_sent` | Never reached Home Assistant, for example because the connection was down. |

Recording is best-effort. If the database write queue is full when an outcome arrives, the outcome is dropped and counted, and the row stays `pending` until the next restart marks it `unresolved`.

A handler that times out or is cancelled doesn't stop Home Assistant from finishing the call, so its row keeps waiting for the answer. `set_state` and `delete_entity` are the exceptions: stopping an async handler abandons the request, so their rows become `connection_lost` right away. Writes made through the framework's own `Api` or through `FakeApi` in tests aren't recorded, and neither are the internal transport methods.

When a handler run's trigger context matches a recorded write's context, the run's `trigger.caused_by` names the app, instance, run, kind and operation of that write. An `immediate=True` run carries the context of whatever last set the state, so its `caused_by` is the write that set that state, not what fired the run. Only a direct match counts: a write that sets off a Home Assistant automation isn't reported on the automation's downstream runs. Once the write's row ages out, the match is gone.

A value wrapped in `SecretStr` is stored as `**********`, anywhere in a write's data. Home Assistant still receives the real value, so a lock code read from a `SecretStr` config field needs no unwrapping ([Passing secrets](api/methods.md#passing-secrets)). Every other value is stored as passed.

!!! warning "Unwrapped credentials are stored in plain text"
    Alarm and lock `code` values, password-mode helper values and tokens passed as plain strings land in the database unmasked. `hassette execution --json` prints them. Wrapping them in `SecretStr` before the call prevents both.

A typical write row takes about 500 bytes, counting the `api_write_targets` row that indexes each id it targets. An app making 1,000 writes a day keeps about 30,000 rows under the default 30-day `retention_days`, roughly 15 MB. Long `data` adds up to about 2 KB a row.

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
| `hold_recheck_failed` | A `duration=` hold ran out, but the state no longer matched when Hassette checked it again. That happens when the state changed without an event Hassette saw. The row records the end-of-hold state, built from the cache. |
| `hold_entity_missing` | A `duration=` hold ran out, but the entity was gone from Hassette's state cache. The row records the event that started the hold. |

Only events the listener could have handled count. An event for another entity on a glob subscription records nothing. So does one the default change check drops, such as an attribute-only update on `on_state_change`. See [which filters count](bus/filtering.md#near-misses). A `where=` predicate that raises records an error execution, not a miss. Framework listeners record nothing.

An empty `--misses` result means no drops are stored for that listener in the window, not that it saw no events. Three things leave it empty. The subscription itself dropped the events, which records nothing (above). The drops happened in the last 30 seconds and aren't written yet. Or the listener ID doesn't exist, which also returns an empty list. `hassette listener --app <key>` lists the valid IDs.

Counts are kept in memory and written about every 30 seconds and at shutdown, so a miss can take about 30 seconds to show, and a crash loses about that long. A failed write isn't retried: it drops that batch, adds it to the flush-failure count, and logs a WARNING. Drops after a listener is cancelled and drops after the final shutdown flush aren't recorded, and don't add to the flush-failure count. A restart or app reload within the hour adds to the same row. A listener that's gone after a reload or restart is retired, not deleted, even if it never ran, so misses recorded just before the reload still land and stay readable until retention removes them (`database.retention_days`, by each row's last drop).

### Lifecycle History

Every change to an app instance's status, to the Home Assistant connection, and to an app's block state, and each of Hassette's own services failing or recovering, produces a row in the `lifecycle_events` table, so "what happened around 05:00" stays answerable after a restart. Each row records the session, a `kind`, the previous and new status, a time, and a `details` JSON object. [`hassette timeline`](../cli/commands.md#hassette-timeline) lists these rows together with runs, near-misses, writes and restarts.

| Kind | Written when | Subject | `details` |
| --- | --- | --- | --- |
| `app` | An instance's status changes, for example `starting` to `running` or `running` to `failed` | App key and instance name | The exception type on `failed`; the reason and pending tasks when the instance needs a Hassette restart |
| `connection` | The connection state changes: `disconnected`, `connecting`, `waiting_for_core`, `connected` or `auth_failed` | None | The failure's cause on a reconnect or `auth_failed`, the core state on `waiting_for_core`, and the close code when the socket drops |
| `service` | One of the services `GET /api/health` lists moves to `failed` or `crashed`, or to `running` again afterwards | None | The service name, and the exception type and message on a failure |
| `block` | An app that `only_apps` or `run --app` leaves out is `blocked`, is `unblocked` when the filter changes, or is `removed` when it leaves the enabled config while blocked | App key | The block reason |
| `cleanup` | The [size limit](#by-size) removes app runs or API writes | None | How far back the removal reached |

A session starts with a `connecting` row, and each blocked app gets a `blocked` row at every start. A failure repeated with a new exception writes a row each time.

The `ts` column is wall-clock time for display and filtering; a host whose clock steps after boot can make it tie or run backward. Within a session, `id` gives the true order.

Recording is best-effort. A row the write queue can't take is dropped, counted, and logged as a WARNING, and the lifecycle change goes ahead regardless.

!!! warning "A missing row doesn't mean nothing happened"
    Lifecycle history can lose rows, so an absent row is not proof that no transition occurred. Rows still queued when a slow shutdown abandons the write queue are lost, so a session's last rows can be missing. Two transitions write no row at all: the removal of an app instance that a runtime start registered after shutdown collected the instances to stop (its history ends without a `stopped` row), and a core-state change while the connection waits in `waiting_for_core`. To see how a session ended, read its `session_end` row in `hassette timeline` (from the `sessions` table) instead of inferring it from the last lifecycle row.

Rows are small, about 150 bytes. An app crash-looping once a minute adds about 25 MB over 30 days. A connection that drops right after every reconnect, at the 5-second backoff cap, writes three or four rows about every 10 seconds (four when each reconnect waits on Home Assistant's core), up to about 175 MB over 30 days, all of it evidence of that outage.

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

Each kind is deleted in its own batches, so a failure or a large backlog in one doesn't block the others. Two more kinds go last, together, and only in a pass where every kind above was fully cleared. Otherwise they wait for the next pass, so nothing disappears before the records that point at it.

- **Registrations** of listeners and jobs that are no longer active.
- **Sessions**, one per Hassette start, including crash details. A session goes once it ended more than `retention_days` ago and none of its runs, blocking calls, API writes, lifecycle rows or loss counts remain. The current session is never removed.

An app removed from config has its listeners and jobs retired once it stops, or in the next pass if it was removed while Hassette was off. The app itself is dropped after everything it left behind has aged out. Until then:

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

API writes made outside any run go at the same time as runs of their age. A run is saved when it ends, so the API writes of a run that isn't saved yet are kept for an hour.

Deletion stops when live data is back under the limit. Each kind is emptied before the next one starts. One pass runs at most `size_failsafe_max_iterations` batches of `size_failsafe_delete_batch` rows (10 × 1,000 by default). A batch of app runs also takes the API writes those runs made. When the batches run out, the pass stops. The next pass starts again from the top of the list. A kind whose delete fails is skipped until the next pass, and the current pass moves on.

After a cleanup deletes app runs, the app page and [`hassette timeline`](../cli/commands.md#hassette-timeline) say `History before <time> was removed to stay under the size limit`.

**Never deleted by size.** Log lines at INFO and above, lifecycle history, loss counts and sessions expire only by age. They explain what filled the database, and are normally small. If they alone exceed the limit, the database stays over it.

**DEBUG log lines go first** because they can outgrow everything else. They're stored whenever a logger runs at `DEBUG`: a `logging.*` field, an app's `log_level` or `framework_log_level`, or [debug capture](../operating/log-levels.md#debug-capture-for-one-app). Near the limit, a DEBUG line may last only about one interval. When they arrive faster than one pass deletes them, or a large backlog is already stored, the database stays over the limit and app runs aren't trimmed. Raising `size_failsafe_max_iterations` or `size_failsafe_delete_batch` deletes them faster.

**The file on disk.** After deleting rows, Hassette tries to return the freed pages to the filesystem. Databases created by older versions, without `auto_vacuum = INCREMENTAL`, keep the free pages, so their file doesn't shrink. The limit still works, because it counts live data only.

**Timing.** The two routines have separate intervals, `retention_interval_seconds` and `size_failsafe_interval_seconds`. When both are due together, the size limit runs second. The one-time catch-up at startup runs it first.

## Registration Persistence

Listener and job registrations survive restarts. At startup, Hassette matches a listener by app, instance, `name=` and topic, and a job by app, instance and `name=`. A match keeps its ID and history. Changing a predicate doesn't break the match. Listeners absent from the new session receive a `retired_at` timestamp rather than being deleted, whether or not they ever ran. Retention deletes a retired listener once its retirement, executions and near-misses are all older than `database.retention_days`. A listener that was cancelled, or whose `once=True` run is over, goes the same way, counting from when it ended. Absent jobs with execution history are retired the same way; absent jobs with no execution history are deleted outright.

Activity counts stay accurate after a restart because of this persistence. Retired registrations stay in the database until they age out (default 30 days), but the handler list and counts leave them out. Their past executions still count in an app's activity totals until those records age out. During development, changing a listener's `name=` or topic retires the old registration. Renaming a job that never ran is the exception: its old registration is deleted at the next start.

## Checking Database Health {#checking-telemetry-health}

Two commands check health, each with an API equivalent: `hassette telemetry` and `hassette status`. The commands under **Execution history** below drill into individual runs.

**Database health.** `hassette telemetry` queries `/api/telemetry/status` and reports whether a row of history can be read from the database file. A slow query on a page doesn't affect the answer. Failed writes and some corruption don't set `degraded`. Runs lost to failed writes raise `dropped_exhausted`, and the logs report the errors (see [Degraded Mode](#degraded-mode)). Diagnostics counts every kind of lost record.

| Response | HTTP status | Meaning |
|---|---|---|
| `{"degraded": false}` | 200 | The file can be read |
| `{"degraded": true}` | 503 | The file can't be read, or not within `read_timeout_seconds` |

**What was lost, and when.** Hassette counts the records and log lines it couldn't save, and app error handlers that failed. It saves those counts every 30 seconds in 5-minute slices, and once more while stopping. `GET /api/diagnostics/counters` returns them for a time range (`since`, `until`) or since the last start (`current_session=true`). Counts made while the database can't be written are kept and saved when it can. They're lost if Hassette stops first.

**System-level health.** `hassette status` queries `/api/health`, which reports the overall status of the Hassette process. The endpoint returns HTTP 200 in all states while the process can serve. It never returns 503 from the handler itself:

| `status` body field | HTTP | Meaning |
|---|---|---|
| `ok` | 200 | WebSocket currently connected and app bootstrap released (per-service health is in the `services` field) |
| `degraded` | 200 | Connected at least once, but not fully healthy: either disconnected now (e.g. HA restarting), or connected with app bootstrap not yet released. Check the [`websocket_connected` and `bootstrap_released` fields](../web-ui/health-endpoints.md#aggregate-status-apihealth) to tell which |
| `starting` | 200 | Has not finished the initial connection yet |

A fatal crash (a required service failing after startup, or a startup failure) records a `failure` status to the current session before Hassette exits with a non-zero exit code. A clean operator shutdown (SIGTERM / `docker stop`) exits 0.

!!! note "Choosing the right endpoint"
    Use `/api/health/live` (or the non-zero exit + restart policy) for restart automation. Use `/api/health/ready` for traffic routing. Use `/api/health` for the aggregate human view. Use `/api/telemetry/status` to monitor specifically whether the database can be read. [Configure Health Checks](../web-ui/health-endpoints.md) is the full reference.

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
