# Database & Telemetry

Hassette stores operational telemetry in a local SQLite database: every [bus](bus/index.md) handler invocation, every [scheduled job](scheduler/index.md) execution, and app health metrics. The [web UI](../web-ui/index.md) reads this data for its panels — the Apps page, the Error Spotlight, and the handler health grid all draw from it.

## What Is Collected

Hassette records seven types of data automatically, with no configuration required.

**Handler invocations.** Every app-tier bus listener firing produces a row in the `executions` table. Each row captures the start time, wall-clock duration, and outcome (`success`, `error`, `cancelled`, or `timed_out`). `error` and `timed_out` rows include the exception type and message. An `error` row also includes a traceback, unless an app's handler or job failed with one of Hassette's own exceptions (a `HassetteError` subclass). Framework-tier handler invocations are filtered by default — errors and slow executions are always recorded, while routine successes are sampled at a configurable rate (see `framework_record_errors`, `framework_record_slow_ms`, and `framework_record_sample_rate` below).

Each handler row also records what fired it: the event's topic (such as `hass.event.state_changed`), the entity, and the old and new value. It also records the event's context id, parent context id, and origin. The values are the entity's state, or the tracked attribute for an [`on_attribute_change`](bus/methods.md) listener. They're stored for reading, not parsing: a string as Home Assistant reports it, anything else as compact JSON. Either form is cut to 255 characters with a trailing `…`.

Values are stored without redaction. A listener on an entity that holds private data, such as a person's location or an `input_text`, keeps those values in the database for as long as the row lives. `retention_days` (below) sets how long that is; lower it to keep them for less time.

A duration listener's row describes the event that started the hold. A debounced listener's row describes the last event before the quiet period. Either can differ from the state when the handler ran. An `immediate=True` run has no old value and has origin `HASSETTE_SYNTHETIC`. It carries the context of the change that set the current state. A `where=` or hold predicate can raise while checking the current state, on an immediate fire or when a duration listener's hold ends. Its error row has the same old value, context, and origin. Rows written before this field was added have only the context id and origin.

**Job executions.** Every app-tier scheduled job run produces a row in the same `executions` table. A `kind` column distinguishes handler rows from job rows. Jobs support one additional outcome: `skipped`, recorded when a [`where=` predicate](scheduler/index.md#conditional-execution) returns `False` at dispatch time. Skipped executions have zero duration. Framework-tier jobs follow the same filtering rules as handler invocations.

**API writes.** Every write an app sends to Home Assistant through `self.api` produces a row in the `api_writes` table: `call_service` (including `turn_on`, `turn_off`, `toggle`, `notify` and the counter helpers), `fire_event`, `set_state`, `delete_entity`, and helper `create`, `update` and `delete`. That includes the action methods of an entity fetched with `self.api.get_entity`, such as `unlock`. The row is written when the call is sent, so a call still in flight already shows, and updated once Hassette learns how it ended. `hassette execution <id>` lists the writes a handler or job run made.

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
    Alarm and lock `code` values, password-mode helper values and tokens passed as plain strings land in the database unmasked. `hassette execution --json` prints them. Wrap them in `SecretStr` before the call.

A typical write row takes about 500 bytes, counting the `api_write_targets` row that indexes each id it targets. An app making 1,000 writes a day keeps about 30,000 rows under the default 30-day `retention_days`, roughly 15 MB. Long `data` adds up to about 2 KB a row.

**Listener near-misses.** When an event reaches an app listener and the handler doesn't run, Hassette counts it in the `listener_misses` table. Each row covers one listener, one hour, one reason and, for `filter`, the filter that said no. It holds the count, the first and last time, and the last such event's entity, old and new value, context and origin, stored the same way as a handler row's trigger. `hassette listener <id> --misses` lists them, newest first.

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

An empty `--misses` result means no drops are stored for that listener in the window, not that it saw no events. Three things leave it empty. The subscription itself dropped the events, which records nothing (above). The drops happened in the last 30 seconds and aren't written yet. Or the listener ID doesn't exist, which also returns an empty list. Check the ID with `hassette listener --app <key>` first.

Counts are kept in memory and written about every 30 seconds and at shutdown, so a miss can take about 30 seconds to show, and a crash loses about that long. A failed write isn't retried: it drops that batch, adds it to the flush-failure count, and logs a WARNING. Drops after a listener is cancelled and drops after the final shutdown flush aren't recorded, and don't add to the flush-failure count. A restart or app reload within the hour adds to the same row. A listener that's gone after a reload or restart is retired, not deleted, even if it never ran, so misses recorded just before the reload still land and stay readable until retention removes them (`database.retention_days`, by each row's last drop).

**Lifecycle history.** [`hassette timeline`](../cli/commands.md#hassette-timeline) lists these rows together with runs, near misses, writes and restarts. Every change to an app instance's status, to the Home Assistant connection, and to an app's block state, and each of Hassette's own services failing or recovering, produces a row in the `lifecycle_events` table, so "what happened around 05:00" stays answerable after a restart. Each row records the session, a `kind`, the previous and new status, a time, and a `details` JSON object.

| Kind | Written when | Subject | `details` |
| --- | --- | --- | --- |
| `app` | An instance's status changes, for example `starting` to `running` or `running` to `failed` | App key and instance name | The exception type on `failed`; the reason and pending tasks when the instance needs a Hassette restart |
| `connection` | The connection state changes: `disconnected`, `connecting`, `waiting_for_core`, `connected` or `auth_failed` | None | The failure's cause on a reconnect or `auth_failed`, the core state on `waiting_for_core`, and the close code when the socket drops |
| `service` | One of the services `GET /api/health` lists moves to `failed` or `crashed`, or to `running` again afterwards | None | The service name, and the exception type and message on a failure |
| `block` | An app outside the `run --app` filter is `blocked`, is `unblocked` when the filter changes, or is `removed` when it leaves the enabled config while blocked | App key | The block reason |

A session starts with a `connecting` row, and each blocked app gets a `blocked` row at every start. A failure repeated with a new exception writes a row each time.

Rows within a session are in `id` order. The `ts` column is wall-clock time for display and filtering; a host whose clock steps after boot can make it tie or run backward. An app row's previous status matches the instance's row before it, and a connection row's matches the session's connection row before it, so a break in that chain marks a dropped row. One break is normal: an app row with previous status `not_started` right after a `stopped` row, since stopping an instance removes it and a removed instance reads as `not_started` when it starts again. Block rows have no previous status.

Recording is best-effort. A row the write queue can't take is dropped, counted, and logged as a WARNING, and the lifecycle change goes ahead regardless.

!!! warning "A missing row doesn't mean nothing happened"
    Lifecycle history can lose rows, so an absent row is not proof that no transition occurred. Rows still queued when a slow shutdown abandons the write queue are lost, so a session's last rows can be missing. Two transitions write no row at all: the removal of an app instance that a runtime start registered after shutdown collected the instances to stop (its history ends without a `stopped` row), and a core-state change while the connection waits in `waiting_for_core`. A dropped run of rows that ends back in its starting status also leaves the previous-status chain intact, so an unbroken chain doesn't prove nothing was lost. To see how a session ended, read its `session_end` row in `hassette timeline` (from the `sessions` table) instead of inferring it from the last lifecycle row.

Rows are small, about 150 bytes. An app crash-looping once a minute adds about 25 MB over 30 days. A connection that drops right after every reconnect, at the 5-second backoff cap, writes three or four rows about every 10 seconds (four when each reconnect waits on Home Assistant's core), up to about 175 MB over 30 days, all of it evidence of that outage.

**Listener registrations.** Every registered bus listener is stored by name and topic in the `listeners` table.

**Job registrations.** Every scheduled job is stored in the `scheduled_jobs` table.

### Source Tier

Framework-internal handlers (telemetry workers, WebSocket service, scheduler services) are stored in the same tables as app handlers, marked as framework-tier. The Apps page, the Error Spotlight, and the Handler health grid exclude them. `hassette listener --source-tier framework` and `hassette job --source-tier framework` list them.

??? note "Internal detail"
    Framework handlers are stored with `source_tier='framework'` and an `app_key` of the form `__hassette__.<ClassName>`, built from the component's Python class name, for example `__hassette__.BusService` or `__hassette__.Hassette`.

## Configuration

All database settings are optional and live in `hassette.toml` (see [Configuration](configuration/index.md)). The defaults work well for most setups.

```toml
--8<-- "pages/core-concepts/snippets/database-telemetry/db_config.toml"
```

| Field | Type | Default | Description |
|---|---|---|---|
| `path` | path or null | `null` | Location of the SQLite database file. When null, Hassette stores the database at `{data_dir}/hassette.db` (`~/.local/share/hassette/v0/hassette.db` on Linux). |
| `retention_days` | integer | `30` | Days of app-tier execution records to retain. Records older than this value are deleted automatically. Minimum: 1. Lowering it below 30 also requires lowering `framework_retention_days` and `logging.log_retention_days` to at most the new value. `log_retention_days` belongs to `[hassette.logging]` (see [Log Levels](../operating/log-levels.md)). Hassette refuses to start with a validation error when `framework_retention_days` or `logging.log_retention_days` exceeds `retention_days`. |
| `framework_retention_days` | integer | `30` | Days of framework-tier execution records to retain. Framework-internal handlers (telemetry workers, WebSocket service, scheduler services) are tracked separately from app handlers, so lowering this window trims framework history without touching app records. Must be `<= retention_days`. |
| `max_size_mb` | float | `500` | Maximum live data in megabytes: the in-use pages of the database, not the file on disk. Free pages and the WAL don't count, so the file can sit above this value until unused pages are reclaimed. When exceeded, the oldest records are deleted in batches, in this order: persisted DEBUG log lines, then listener near-misses, then framework executions, then blocking events, then app executions together with the API writes they made. Log lines at INFO and above are never deleted by this failsafe — only by `logging.log_retention_days`. Lifecycle history is never deleted by it either — only by `retention_days`. A value of `0` disables the size limit. |
| `framework_record_errors` | bool | `true` | Always persist framework-tier executions with any non-success status (errors, timeouts, cancellations, skips). When `false`, framework errors are sampled at the same rate as routine successes. |
| `framework_record_slow_ms` | float or null | `100.0` | Persist framework-tier executions whose duration exceeds this threshold (in milliseconds), regardless of status. `null` disables duration-based persistence. |
| `framework_record_sample_rate` | float | `0.0` | Fraction of routine (successful, fast) framework-tier executions to persist. `0.0` drops all routine framework executions; `1.0` persists everything. Values between 0 and 1 sample randomly. |

??? note "Advanced: queue, interval, and failsafe tuning"
    The remaining `[hassette.database]` fields tune internals. They rarely need changing; the symptoms below name the cases that do.

    **Write queues.** `write_queue_max` (default 2000) bounds the pending write queue; when full, some telemetry writes are dropped and logged at ERROR — automations are not affected. `telemetry_write_queue_max` (default 1000) bounds the telemetry record queue the same way. `max_flush_interval_seconds` (default 5.0) forces a batch flush even when the batch-size threshold has not been reached. Raise the queue bounds when sustained event bursts log `Write queue full` or `DB write queue full` errors and memory headroom exists.

    `write_submit_timeout_seconds` (default 60.0) caps how long an awaited write waits in the queue before it starts. A long retention or size-failsafe pass holds the queue, and writes queued behind it would otherwise wait for the whole pass. On expiry, Hassette withdraws the write without running it. Telemetry batches retry later. A write that has already started always runs to completion. A higher value tolerates slower storage during maintenance passes.

    As the telemetry write queue fills, Hassette logs a rate-limited capacity WARNING. Two `[hassette.lifecycle]` fields tune the WARNING: `command_executor_capacity_warn_threshold` (default `0.75`) is the fraction of `telemetry_write_queue_max` that must be filled before the WARNING fires, and `command_executor_capacity_warn_rate_limit_seconds` (default `30.0`) is the minimum seconds between repeated WARNINGs. Once the queue is full, each dropped record logs a `Write queue full` ERROR and counts toward `dropped_overflow` in `hassette telemetry`. These fields are independent from the sync-handler pool's saturation WARNING (see [Sync-handler pool](../operating/index.md#sync-handler-pool)) — the two govern different subsystems and can be tuned separately.

    **Health and reads.** `heartbeat_interval_seconds` (default 30) is the gap between database health checks. A failed check counts toward `max_consecutive_heartbeat_failures` (default 3) only when no database write completed since the previous check. A long retention pass that keeps committing batches therefore never trips the limit. Reaching the limit fails the database service. That service is required, so Hassette shuts down and exits non-zero (see [Degraded Mode](#degraded-mode)). `read_timeout_seconds` (default 10.0) caps telemetry reads. They run one at a time, and the limit counts from when a read starts. A read that reaches it is stopped and fails with `TelemetryUnavailableError`. So does one that waits three times the limit for its turn. `migration_timeout_seconds` (default 120) caps schema migrations at startup — raise it on slow storage with a large database.

    **Retention cadence.** `retention_interval_seconds` (default 3600) and `size_failsafe_interval_seconds` (default 3600) set how often the two maintenance routines run. Retention deletes `retention_delete_batch` rows per batch (default 1000), up to `retention_max_batches_per_target` batches per retention target per run (default 100); the next run picks up any remainder. The size failsafe deletes `size_failsafe_delete_batch` rows per batch (default 1000), up to `size_failsafe_max_iterations` batches per run (default 10). Shorter intervals keep the database closer to `max_size_mb` between runs.

### How Retention Works

Two maintenance routines run every hour in the background.

Time-based retention deletes from nine targets independently: framework-tier execution records older than `framework_retention_days` (default: 30), app-tier execution records older than `retention_days` (default: 30), [blocking-event](blocking-io-detection.md) records, API writes, listener near-misses, lifecycle history and [loss counts](#checking-telemetry-health) older than `retention_days`, and log records older than `logging.log_retention_days` (default: 30), with DEBUG log lines as a target of their own. Each target commits in its own batches, so a failure or a large backlog on one target does not block the others. After those deletes succeed, the same pass removes session records (one per Hassette start, including crash details) that ended more than `retention_days` ago and no longer have any execution, blocking-event, API write, lifecycle or loss-count records pointing at them. The current session is never removed.

Listener and job registrations that are no longer active are cleaned up separately, after every one of the nine targets above has fully cleared its own cutoff window for the current cycle. If any target fails or leaves a backlog past the per-cycle batch cap, the registration cleanup is skipped for that cycle and retried on the next one — this prevents deleting a registration whose child execution records have not actually been fully removed yet.

Registration cleanup also clears out apps removed from config, so it runs only on the same cycles. Once a removed app is no longer running, the next cycle retires its listener and job registrations. The app is dropped after everything it left behind has aged out: those registrations, its executions, its log records, its blocking events, its API writes, and its lifecycle history. Jump to stops listing a removed app as soon as it leaves config. The Apps page does too, unless one of the app's instances is flagged as needing a Hassette restart. Its history stays in the database until it ages out: its detail page still opens from a direct link, and an app added back to config picks up whatever of its history has not aged out yet.

Hassette decides which apps were removed from its own config and running apps, so a database belongs to one running Hassette process. Don't point two instances at the same `path` or `data_dir`.

In the hourly cycle, size-based retention runs after time-based retention; the one-time catch-up at startup runs it first. When live data (the database's in-use pages, excluding free pages and the WAL) exceeds `max_size_mb`, the oldest records are deleted in priority order: DEBUG log lines first, then listener near-misses, then framework executions, then blocking events, then app executions. An app execution and its API writes are deleted together, so a run that is still listed still has its calls. API writes made outside any run go at the same time as executions of their age. A run is saved when it ends, so the API writes of a run that isn't saved yet are kept for an hour.

Each cleanup that deletes app executions also records how far back it reached. The app page and [`hassette timeline`](../cli/commands.md) then say `History before <time> was removed to stay under the size limit`, instead of implying that nothing ran.

DEBUG log lines are stored whenever a logger runs at `DEBUG`: a `logging.*` field, an app's `log_level` or `framework_log_level`, or [debug capture](../operating/log-levels.md#debug-capture-for-one-app). They can outgrow everything else in the database, so they go first. Log lines at INFO and above are exempt from this failsafe entirely: only the time-based pass deletes them, on `logging.log_retention_days`. Without DEBUG lines the table stays small next to executions, so deleting from it would reclaim little space while destroying the records most needed to work out what filled the database in the first place.

Keeping DEBUG lines is best-effort against `max_size_mb`. On a database near the limit, a DEBUG line may last only about one failsafe interval. Each run deletes at most `size_failsafe_max_iterations` × `size_failsafe_delete_batch` rows (10 × 1,000 by default), so the database stays over the limit while DEBUG lines arrive faster than that, or while more DEBUG lines are stored than one run can delete. That second case happens once after upgrading a database that already held many DEBUG lines: they drain at one run's worth per failsafe interval even with capture off. Until they do, executions are not trimmed: the run stops at the DEBUG tier rather than moving on to them. Raise either setting to delete faster.

Lifecycle history and loss counts are exempt for the same reason as INFO log lines: they're small, and they explain what led up to the overage. Session records are never deleted by the failsafe either. They're tiny next to the size limit, and the time-based pass removes them once nothing references them.

A tier fully drains before the next tier starts — as long as its deletes succeed. If a tier hits its per-cycle iteration cap with records still remaining, the run stops there for this cycle instead of touching lower-priority tiers; the next hourly run retries the capped tier first. A DELETE failure marks that one tier incomplete instead and moves on to the next tier, so a transient error on one tier doesn't block the whole cycle — the failed tier retries next hour. This means a higher-priority backlog can be left behind while lower-priority data is deleted, but only when that tier's own processing failed; a tier that hits the iteration cap never yields to a lower-priority one. Deletion continues until live data is back under the limit or every tier has drained, capped, or been skipped. After a run that deleted rows, the failsafe makes a best-effort attempt to return the freed pages to the filesystem and truncate the WAL; this never changes what gets deleted. Reclaiming pages shrinks the file only on databases using `auto_vacuum = INCREMENTAL`, which every database created by current Hassette is; older files keep their free pages on disk, which is fine because the limit applies to live data.

Both routines are non-blocking and do not interrupt automations or telemetry collection.

## Registration Persistence

Listener and job registrations survive restarts. On startup, Hassette matches existing registrations against the database by natural key. A listener's natural key combines the app key, instance name, `name=` value, and topic. A job's natural key combines the app key, instance name, and `name=` value, since jobs have no topic. Predicate configuration is stored as display metadata and does not affect matching. Matched registrations are updated in place via upsert semantics. Listeners absent from the new session receive a `retired_at` timestamp rather than being deleted, whether or not they ever ran. Retention deletes a retired listener once its retirement, executions and near-misses are all older than `database.retention_days`. A listener that was cancelled, or whose `once=True` run is over, goes the same way, counting from when it ended. Absent jobs with execution history are retired the same way; absent jobs with no execution history are deleted outright.

Activity counts stay accurate after a restart because of this persistence. Retired registrations stay in the database until they age out (default 30 days), but the handler list and counts leave them out. Their past executions still count in an app's activity totals until those records age out. During development, changing a listener's `name=` or topic retires the old registration. Renaming a job that never ran is the exception: its old registration is deleted at the next start.

## Checking Telemetry Health

Two commands check health, each with an API equivalent: `hassette telemetry` and `hassette status`. The commands under **Execution history** below drill into individual runs.

**Telemetry pipeline health.** `hassette telemetry` queries `/api/telemetry/status` and reports whether a row of history can be read from the database file. A slow query on a page doesn't affect the answer. Failed writes and some corruption don't set `degraded`. Runs lost to failed writes raise `dropped_exhausted`, and the logs report the errors (see [Degraded Mode](#degraded-mode)). Diagnostics counts every kind of lost record.

**What was lost, and when.** Hassette counts the records and log lines it couldn't save, and error handlers of yours that failed. It saves those counts every 30 seconds in 5-minute slices, and once more while stopping. `GET /api/diagnostics/counters` returns them for a time range (`since`, `until`) or since the last start (`current_session=true`). Counts made while the database can't be written are kept and saved when it can. They're lost if Hassette stops first.

| Response | HTTP status | Meaning |
|---|---|---|
| `{"degraded": false}` | 200 | The file can be read |
| `{"degraded": true}` | 503 | The file can't be read, or not within `read_timeout_seconds` |

**System-level health.** `hassette status` queries `/api/health`, which reports the overall status of the Hassette process. The endpoint returns HTTP 200 in all states while the process can serve. It never returns 503 from the handler itself:

| `status` body field | HTTP | Meaning |
|---|---|---|
| `ok` | 200 | WebSocket currently connected and app bootstrap released (per-service health is in the `services` field) |
| `degraded` | 200 | Connected at least once, but not fully healthy: either disconnected now (e.g. HA restarting), or connected with app bootstrap not yet released. Check the [`websocket_connected` and `bootstrap_released` fields](../web-ui/health-endpoints.md#aggregate-status-apihealth) to tell which |
| `starting` | 200 | Has not finished the initial connection yet |

A fatal crash (a required service failing after startup, or a startup failure) records a `failure` status to the current telemetry session before Hassette exits with a non-zero exit code. A clean operator shutdown (SIGTERM / `docker stop`) exits 0.

For container restart automation, use `/api/health/live` or rely on the non-zero exit and a restart policy. Use `/api/health` for the human-readable aggregate view and use `/api/health/ready` for load-balancer routing. See [Configure Health Checks](../web-ui/health-endpoints.md) for the full reference.

!!! note "Choosing the right endpoint"
    Use `/api/health/live` (or the non-zero exit + restart policy) for restart automation. Use `/api/health/ready` for traffic routing. Use `/api/health` for the aggregate human view. Use `/api/telemetry/status` to monitor specifically whether the telemetry database is functional.

**Execution history.** `hassette log --app <key>` shows recent log entries for an app. `hassette execution <uuid>` shows a specific invocation's outcome, what triggered it, and the log lines it emitted. Error tracebacks appear in the `--json` output of `hassette listener <id>` and `hassette job <id>`; the table shows the error type and message. The table shortens execution IDs in a terminal, so the full UUID comes from the `execution_id` field of `hassette listener <id> --json` or `hassette job <id> --json`.
With no argument, `hassette listener` and `hassette job` list every app listener or job with its ID. `--source-tier all` includes Hassette's own. [Command Reference](../cli/commands.md) covers each command, and [Workflows](../cli/workflows.md) walks through the full drill-down.

## Degraded Mode

Disk exhaustion, a permissions error, or corruption can make the database unavailable. The effect on Hassette depends on what fails:

- **Reads fail.** Telemetry panels lose data. Failed reads alone don't stop automations. `/api/telemetry/status` reports `degraded` when it can't read one row of history from the file, so some corruption breaks panels without setting it.
- **Writes keep failing.** The database service fails after `max_consecutive_heartbeat_failures` health checks in a row (default 3) with no write progress. It is a required service, so Hassette exits non-zero. Automations stop until a restart policy or a manual start brings Hassette back. Each counted check logs an ERROR such as `Failed to update heartbeat with no write progress`.
- **The database can't be opened at startup**, for example because of its permissions or a full disk. Hassette exits non-zero before any app starts, and logs the reason. A restart policy repeats the failure until the cause is fixed.
- **The database is damaged at startup, or a newer version changed its format.** Hassette [sets it aside](#set-aside) and starts with an empty history. Apps start as usual.

Failed reads change the web UI until the database recovers:

- The Apps page says it couldn't check every app, or fails to load. [Registration data](#registration-persistence) lives in the same SQLite file.
- An app's page shows an error message.
- When the status endpoint reports `degraded`, "Can't read history" appears in the sidebar, or in the header menu on a phone. A banner on every page but Diagnostics says some of it may be missing or old.

### A Database That Can't Be Used {#set-aside}

When SQLite reports the file as damaged while Hassette opens it, or a newer version of Hassette changed its format, Hassette moves the file to `hassette.db.set-aside` in the same folder, with its `-wal` file if there is one. It then starts a new database and logs a WARNING that names both paths. Only one copy is kept: the next file set aside replaces it. The copy doesn't count toward `max_size_mb`, and you can delete it, along with `hassette.db.set-aside-wal` if that's there.

After a rollback, the copy holds the history from before it. Once you've upgraded again, these commands put it back in place of the current history. The runs recorded since the rollback are lost, and rows older than `retention_days` are deleted at the next start.

=== "Docker"

    ```bash
    --8<-- "pages/core-concepts/snippets/database-telemetry/db_restore_docker.sh"
    ```

=== "Local"

    ```bash
    --8<-- "pages/core-concepts/snippets/database-telemetry/db_restore_local.sh"
    ```

The Home Assistant add-on keeps the copy in its private `/data` folder, which you can't open, so these commands don't work there.

The files that hold your apps' own data are never moved. See [Store File Refused](../troubleshooting.md#store-file-refused).

### Recovery

Three steps resolve most database failures. The commands assume the default paths (`/data` in Docker); a configured `database.path` replaces them. The Docker commands use `docker compose run`, which works even when the Hassette container has exited. `docker compose logs hassette`, or the terminal for a local install, shows which failure occurred.

1. **Disk space.** Run `df -h` on the directory that holds the database. Usage near 100% means the disk is full: free some space, or point `database.path` at a larger volume. In Docker, the new path must be on a mounted volume. A new path starts with empty history.
    - Docker: `docker compose run --rm --entrypoint df hassette -h /data`
    - Local: `df -h ~/.local/share/hassette/v0`
2. **File permissions.** Run `ls -l` on the database path. The user that runs Hassette (UID 1000 in the Docker image) needs write access to the file and its directory.
    - Docker: `docker compose run --rm --entrypoint ls hassette -la /data`
    - Local: `ls -la ~/.local/share/hassette/v0`
3. **Damage Hassette didn't set aside.** Startup checks only part of the file. Damage elsewhere shows up in the logs as `database disk image is malformed`. Stop Hassette, delete the database file with its `-wal` and `-shm` files, and start Hassette again. Only telemetry history is lost; app code and configuration are unaffected.

=== "Docker"

    ```bash
    --8<-- "pages/core-concepts/snippets/database-telemetry/db_recovery_docker.sh"
    ```

=== "Local"

    ```bash
    --8<-- "pages/core-concepts/snippets/database-telemetry/db_recovery_local.sh"
    ```

Hassette recreates the database on next startup. When step 1 or 2 fixes the problem, only a restart is needed: `docker compose restart hassette`, or `hassette run`. An edited compose file needs `docker compose up -d hassette` instead.

`hassette telemetry` confirms that reads recovered: `degraded` reads `false`, and `/api/telemetry/status` returns HTTP 200. The degraded indicator and banner also disappear. Writes have recovered when the logs show no new `Failed to update heartbeat` or `Heartbeat write timed out` errors after a few minutes.

## Related Resources

- [Global Configuration](configuration/index.md), all configuration fields
- [App Store](store/index.md), the durable store for app data (separate from telemetry)
- [Command Reference](../cli/commands.md), every CLI command for querying telemetry
