# Operating Hassette

Hassette runs as a long-lived process. The runtime behaviors that matter in production: how it survives a Home Assistant restart, what happens when a handler raises, how timeouts work, and what degraded-database mode looks like.

The defaults cover typical deployments — nothing here is required reading before deploying. This page works best as a reference: jump to the section that matches a symptom rather than reading top to bottom.

## WebSocket Reconnection

Hassette talks to Home Assistant over a WebSocket — a persistent connection that lets HA push events instantly instead of being polled. That connection drops whenever HA restarts, the Supervisor restarts, or the network blips. Hassette never exits because Home Assistant is unreachable. [`WebsocketService`][hassette.core.websocket.service.WebsocketService], the framework component that owns the HA connection, retries in place until HA answers again. Apps never call it directly.

### Starting while Home Assistant is down

Hassette starts even when Home Assistant is unreachable. The web UI and health endpoints come up, and the connection retries on the schedule below. No app initializes until the first connection succeeds and the state cache holds a full snapshot. [`/api/health`](../web-ui/health-endpoints.md) reports `starting` until that first connection. Each failure summary logs at ERROR with a hint to check [`base_url`](../core-concepts/configuration/index.md#home-assistant-url), so a mistyped URL shows up in the log rather than as an exit. Both resolved Home Assistant URLs are logged at startup, before the first attempt.

### How fast Hassette reconnects

After a failure, the next attempt comes in about 1 second, then 2, then 4. From then on Hassette tries every 5 seconds until HA answers. Each delay varies randomly by up to 20% (jitter), so many clients restarting together don't all retry at the same instant. A typical HA restart (20–60 seconds) is back within about 5 seconds of HA listening again.

A connection that stays up for 2 minutes resets this sequence. A connection that drops sooner continues it where it left off, so a link that keeps dropping right after connecting settles at one attempt every 5 seconds instead of hammering HA.

These timings are fixed. No `hassette.toml` setting changes them.

### Failures a retry can't fix

Some failures repeat until something outside Hassette changes. Hassette retries these every 5 minutes instead of every 5 seconds, and logs an ERROR naming the cause each time:

- **HTTP 401, 403 or 429 during the WebSocket handshake.** A reverse proxy or firewall in front of HA sends these, not HA itself. A 429 waits for its `Retry-After` header when present, up to 30 minutes. A 404 retries on the normal schedule, since a proxy answers 404 while HA restarts.
- **A rejected TLS certificate**, such as an expired one, or a self-signed one while `verify_ssl` is on. Other TLS errors retry on the normal schedule. Setting `verify_ssl = false` under `[hassette]` accepts a self-signed certificate (see [Authentication](../core-concepts/configuration/index.md#authentication)).
- **Three oversized messages in a row.** A message over 16 MiB closes the connection with close code 1009. Only installs over roughly 35,000 entities hit this, since the full state list is HA's largest message.

The slower pace stays under fail2ban's default ban threshold. Once the cause is fixed upstream, the next scheduled attempt connects.

### Rejected access token

When Home Assistant rejects the token, Hassette retries 3 times, 60 seconds apart, then stops connecting and stays up. The retries cover an HA host whose clock is still behind after a reboot, which makes HA reject a valid token briefly. Hassette restarting alongside HA gets the same retries.

While stopped, the Diagnostics page shows Home Assistant as not connected, with the reason "Home Assistant rejected the access token", and the log has one CRITICAL line. The service itself stays running and ready. Only its reason changes. Each rejection adds a "Login attempt failed" notification in Home Assistant, up to 4 in total. Create a new long-lived token, update `HASSETTE__TOKEN` (see [Authentication](../core-concepts/configuration/index.md#authentication)), and restart the Hassette process or container.

### Waiting for Home Assistant to finish starting

A freshly restarted HA accepts connections before its integrations finish loading. Hassette does not report itself connected until HA's own startup state, which moves from `STARTING` to `RUNNING`, reaches `RUNNING`. Until then:

- Events from HA are not delivered to apps, so the burst of `unavailable` states during HA's boot never reaches handlers. The one exception is `homeassistant_started`. Hassette holds it and delivers it once the connection reports connected.
- Api calls that go over the WebSocket raise [`CommandNotSentError`][hassette.exceptions.CommandNotSentError], the same as during an outage.
- When Hassette itself is starting up, apps don't initialize yet. They start against a fully loaded HA.

HA reaches `RUNNING` within seconds of accepting connections. The Diagnostics page shows the wait under Home Assistant, as "Home Assistant core state is STARTING, waiting for RUNNING". The service itself stays ready.

The `homeassistant_started` event marks an actual HA restart. Hassette delivers it only when it observes HA starting, either while waiting for `RUNNING` or while already connected. A connection that finds HA already `RUNNING` sees no such event, which is always the case under the add-on. `hassette.event.websocket_connected` fires on every reconnect, including ones where HA never restarted.

Apps subscribe to it with [`on_homeassistant_start()`](../core-concepts/bus/methods.md#home-assistant-lifecycle-methods) in `on_initialize`:

```python
--8<-- "pages/operating/snippets/ha_started_event.py:subscribe"
```

The handler runs once per observed HA restart, always after Hassette reports itself connected. When Hassette itself is starting too, apps load after the event and miss it. WebSocket Api calls such as `call_service` work inside it.

### What the logs show

An outage produces a handful of lines, not one per attempt:

```
WARNING  Lost connection to Home Assistant at ws://homeassistant:8123/api/websocket: ClientConnectorError: ...; reconnecting
WARNING  Home Assistant at ws://homeassistant:8123/api/websocket still unreachable after 5m00s (61 attempts, 0 connections dropped within 120s)
INFO     Reconnected to Home Assistant at ws://homeassistant:8123/api/websocket after 7m12s
```

The "still unreachable" summary repeats every 5 minutes. Individual attempts log at DEBUG. The summary logs at ERROR instead of WARNING when the same unexpected error keeps recurring. Until Hassette has connected at least once, the first failure and each summary also log at ERROR, with a hint to check `base_url`.

A link that keeps dropping within 2 minutes of connecting logs its reconnects at DEBUG, and the 5-minute summary counts them ("N connections dropped within 120s"). A drop logs only the "Lost connection" WARNING. There is no separate "Disconnected from Home Assistant" INFO line.

### What apps see during reconnection

The bus, scheduler, and state manager stay active during a disconnect. Subscriptions remain registered. Handlers resume without re-registration when the connection restores.

What each call does while HA is unreachable:

- **`self.states` reads** keep working. [`StateProxy`][hassette.core.state_proxy.StateProxy], Hassette's local cache of HA states, serves the last-known (stale) values. It raises [`ResourceNotReadyError`][hassette.exceptions.ResourceNotReadyError] only if it has never synchronized.
- **[Api][hassette.api.api.Api] calls that go over the WebSocket**, such as `call_service`, raise [`CommandNotSentError`][hassette.exceptions.CommandNotSentError].
- **Api calls that go over REST**, such as `self.api.get_state()`, raise `CommandNotSentError` when the connection fails outright (refused, DNS or TLS failure), after retrying. An HA that never answers raises [`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError] once `rest_request_timeout_seconds` runs out, whether the connection never opened or HA stopped responding. That timeout is a top-level `[hassette]` setting, 30 seconds by default, and applies to each attempt. A connection that drops mid-request raises [`ResponseLostError`][hassette.exceptions.ResponseLostError]. Both are [`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError]s. A GET (`get_state`, `get_history`) retries them, so it can take a few minutes to raise. Hassette doesn't retry any other request (`set_state`, `delete_entity`, `render_template`), since a write may already have applied. `set_state` reads the entity first, and that read retries like any GET; if it never gets an answer, `set_state` raises `CommandNotSentError`, since the write never went out.

Events during the gap are not replayed. At reconnect, the state cache is replaced with HA's current states, and no state-change events fire for what changed while disconnected. Edge-triggered logic, such as a handler waiting for `light.kitchen` to turn off, misses a transition that happened during the outage. Apps that must reconcile do it in a `hassette.event.websocket_connected` handler by reading current states.

Code that calls HA during a disconnect catches those errors (skip the work, or retry after reconnection), or subscribes to the connection events below and pauses itself while HA is unreachable. This handler skips one refresh when HA is unreachable over either transport. `CommandNotSentError` and `OutcomeUnknownError` from `hassette.exceptions` cover connection and timeout failures on both. Two outage paths fall outside them: an HA restart can also surface as [`HttpRequestError`][hassette.exceptions.HttpRequestError] (a 503 on a read, once retries run out), and a response cut off while Hassette reads its body raises the raw `aiohttp.ClientError` or `TimeoutError`. [Errors and unknown outcomes](../core-concepts/api/methods.md#errors-and-unknown-outcomes) covers both:

```python
--8<-- "pages/operating/snippets/catch_ha_unreachable.py:imports"

--8<-- "pages/operating/snippets/catch_ha_unreachable.py:catch"
```

The bus delivers `hassette.event.websocket_disconnected` when the connection drops and `hassette.event.websocket_connected` when it restores. `websocket_connected` marks any reconnect. `homeassistant_started` marks an actual HA restart. The two connection events alternate, starting with connected. A connection that drops while it is being announced still produces both. Apps that need to pause or resume behavior based on HA reachability subscribe to these topics in `on_initialize` via [`on()`](../core-concepts/bus/methods.md), the generic topic subscription:

```python
--8<-- "pages/operating/snippets/ws_reconnect_events.py"
```

The disconnect handler sets a flag that the app's other handlers check before acting. The connect handler clears it and reconciles. It reads the current `binary_sensor.front_door` state and turns off `light.porch` if the door is closed. Events missed during the outage are not replayed, so the handler acts on current state instead of waiting for the next change.

Running apps keep reading the last-known states (marked stale) through an outage. Each Api call that fails while HA is down records an error in the telemetry database, so a long outage leaves a trail of failed invocations on each app's page.

!!! warning "`on_initialize` no longer reruns after an HA restart"
    `on_initialize` runs once per Hassette process, and Hassette stays up through an HA restart. Work that HA forgets on restart belongs in a `hassette.event.websocket_connected` handler like the one above. One example is an entity an app creates with `set_state`. That handler runs on every reconnect. Earlier releases exited on an HA restart, so the process restart reran `on_initialize`. Apps that relied on that need the handler. `on_homeassistant_start` can tell an app that HA itself restarted, but Hassette doesn't see every restart, so don't rely on it for recovery. Events missed during the gap are not replayed. A handler that depends on seeing a transition must re-read state on reconnect.

### Health and supervisors

`/api/health/live` stays 200 through any HA outage or a rejected token, and `/api/health` reports `degraded` (or `starting`, if HA never connected). A supervisor watching the liveness endpoint never restarts Hassette for an HA problem. See [Health Endpoints](../web-ui/health-endpoints.md).

### Per-operation timeouts

`connection_timeout_seconds` under `[hassette.websocket]` (default: 5s) caps how long opening the connection takes. Slow or high-latency HA hosts (remote instances, constrained hardware) are the usual reason to raise it. The other WebSocket timeouts are fixed: 10s for the auth handshake, 15s for a reply to one command, and 30s as the ceiling for one operation.

## Handler Exceptions

When a bus handler or scheduled-job handler raises an unhandled exception, Hassette catches it, logs it at ERROR level, and moves on. The exception does not crash the process, does not affect other handlers running concurrently, and does not prevent future invocations of the same handler.

The telemetry database records the invocation with `status='error'`, including the exception type, message, and traceback. The app's page in the monitoring UI surfaces these records.

The failure logs as one ERROR with its traceback. A note at the end of the traceback names the handler:

```
<owner> failed: <ExceptionType>: <message>
<traceback>
in handler <listener> (topic=<topic>, exec=<execution_id>)
```

A failed job ends with `in job '<name>' (job_db_id=<id>, exec=<execution_id>)` instead.

Error handlers run after Hassette logs the exception. `bus.on_error()` and `scheduler.on_error()` register one for the whole app, and `on_error=` sets one per subscription or job. Each receives a context object carrying the exception and its traceback. [Bus error handling](../core-concepts/bus/methods.md#error-handling) and [scheduler error handling](../core-concepts/scheduler/management.md#handle-errors) list its fields. An error handler gets `lifecycle.error_handler_timeout_seconds` (default 5s), and an exception it raises is not re-raised.

### Registration IDs and telemetry rows

The id of a listener or job (`sub.listener.db_id` or `job.db_id`, shown as `job_db_id` in the job failure line above) is assigned at registration. The database writer writes its row shortly after, so the row can lag the call that returned the id. The row can also be missing if that write failed, or if the database writer wasn't running when the listener or job registered, in which case the write is skipped. Hassette logs either case as one ERROR from its command executor, a framework line rather than the app's log, naming the listener or job, its app and the id. A failed or skipped row write does not undo the registration: the listener still routes events and the job still runs.

## Timeouts

Two global timeout defaults apply to all user code:

- **`lifecycle.event_handler_timeout_seconds`** (default: 600s). The maximum wall-clock time for a single bus handler invocation before it is cancelled and recorded as `timed_out`.
- **`scheduler.job_timeout_seconds`** (default: 600s). The maximum wall-clock time for a scheduled job handler.

Both default to 600 seconds. A handler or job that runs longer than its timeout is cancelled; the cancellation is recorded in telemetry and logged at WARNING.

The first lives under `[hassette.lifecycle]` in `hassette.toml`, the second under `[hassette.scheduler]`:

```toml
--8<-- "pages/operating/snippets/global_timeouts.toml"
```

Individual subscriptions and jobs override the global default with `timeout=` or `timeout_disabled=True`, passed where the app registers them in `on_initialize`:

```python
--8<-- "pages/operating/snippets/timeout_overrides.py:overrides"
```

Both keys accept only a positive number of seconds, so `hassette.toml` can't turn either global timeout off. TOML has no null value, and `0`, `"none"` and `""` all fail validation. A job or handler that needs no limit sets `timeout_disabled=True` on its own registration instead.

### Limitations

**Synchronous handlers.** A timed-out sync handler is recorded as `timed_out`, but its thread keeps running until the call returns. Python can't stop a running thread, so the thread holds its [pool](#sync-handler-pool) slot meanwhile. Making long-running work `async` lets the timeout stop it.

**Catching cancellation internally.** When the deadline fires, Hassette cancels the handler, which raises `asyncio.CancelledError` inside it. A handler that swallows `CancelledError` keeps running, and the record shows `status='success'`. A bare `except:` or `except BaseException:` swallows it too. Handlers that catch these re-raise `CancelledError` so the timeout takes effect. Catching `TimeoutError` doesn't interfere with the timeout.

**`TimeoutError` raised by your own code.** Only Hassette's own deadline expiring records `timed_out`. A `TimeoutError` that your handler or job raises itself — from `bus.wait_for`, an HTTP client timeout, or `asyncio.timeout()` in your code — is recorded as `error` with a traceback, like any other exception.

`lifecycle.run_sync_timeout_seconds` (default 6s) is unrelated to handlers. It bounds calls from threads outside the event loop into it via `task_bucket.run_sync()`.

### Sync-handler pool

Sync handlers, sync jobs, and `AppSync` lifecycle hooks run on a thread pool separate from the framework's own, so slow sync handlers can't starve logging or the database. When every worker is blocked, new sync work queues and no sync handler or job fires until a slot opens. Raising the pool size, fixing the slow handler, or converting it to `async` clears the backlog.

`[hassette.lifecycle]` fields control the pool and its saturation WARNING:

| Field | Default | Effect |
|---|---|---|
| `sync_executor_max_workers` | `min(32, cpu_count + 4)` | Pool ceiling — the maximum number of sync workers that can run concurrently. |
| `sync_executor_saturation_warn_threshold` | `0.75` | Fraction of the pool that must be occupied before the saturation WARNING fires. |
| `sync_executor_saturation_warn_rate_limit_seconds` | `30.0` | Minimum seconds between repeated saturation WARNINGs. |

The WARNING also fires from a periodic probe, so it appears even when a starved pool receives no new work.

At shutdown, Hassette joins workers for up to 10 seconds, then raises `SystemExit` in any thread still alive. That thread runs its `finally` blocks as it unwinds, so a `finally` that ran doesn't prove the handler finished. A thread blocked in C code, such as `time.sleep()`, can't be interrupted. Hassette logs it at ERROR and exits without waiting (see [How shutdown is bounded](#how-shutdown-is-bounded)).

## Startup and Shutdown Timeouts

Hassette starts its internal components — database, WebSocket connection, bus, scheduler, then apps — in dependency order, so each one is ready before anything that depends on it. Shutdown runs in reverse. Each phase has its own `[hassette.lifecycle]` ceiling:

| Field | Default | Caps |
|---|---|---|
| `startup_timeout_seconds` | 30s | Each startup wave, from starting its services until all have initialized and are ready. Must be ≥ `app_startup_timeout_seconds`, since app readiness is part of a wave. The database wave also gets `database.migration_timeout_seconds` on top, so a slow migration isn't cut short. |
| `app_startup_timeout_seconds` | 20s | A single app's `on_initialize`. A slow app times out individually without failing the whole wave budget. A timed-out `on_initialize` is cancelled and its instance shut down, without its own shutdown hooks. |
| `shutdown_timeout_seconds` | 10s | Each shutdown hook: an app's `before_shutdown`, `on_shutdown` and `after_shutdown`, and each framework component's. Closing an app's [store](../core-concepts/store/index.md) gets the same limit. |
| `total_shutdown_timeout_seconds` | 45s | The entire shutdown. Must be more than the foundation stage's fixed 25 seconds. |
| `task_cancellation_timeout_seconds` | 5s | Waiting for cancelled tasks to finish before they are abandoned. |

Apps that fetch external data or open slow connections in `on_initialize` are the common reason to raise `app_startup_timeout_seconds` — and `startup_timeout_seconds` with it:

```toml
--8<-- "pages/operating/snippets/lifecycle_timeouts.toml"
```

The [`LifecycleConfig`][hassette.config.models.LifecycleConfig] API reference lists every `[hassette.lifecycle]` field with its default. The shutdown ceilings matter on constrained hardware where cleanup runs slowly; raising them trades slower restarts for cleaner teardown.

### How shutdown is bounded

Shutdown runs in two stages:

1. **Stop stage.** Apps and every framework component except the telemetry writer, the database and the worker threads stop here. Apps stop concurrently, so a slow app never shortens another app's hooks. The stage gets `total_shutdown_timeout_seconds` minus the foundation stage's budget: 20 seconds by default.
2. **Foundation stage.** The telemetry writer flushes the execution records the stopped components left, the session record is finalized, the database drains and closes, and the worker threads join. This stage has a fixed 25-second budget (`FOUNDATION_SHUTDOWN_BUDGET_SECONDS`) and runs even when the stop stage ran out of time.

Each hook gets `shutdown_timeout_seconds`, or less when its stage has less time left. A hook that outlives its bound is cancelled. `AppSync`'s shutdown hooks (`before_shutdown_sync`, `on_shutdown_sync`, `after_shutdown_sync`) share the worker-thread pool, so when more of them run at once than there are workers, the wait for a thread counts against each hook's bound. When a stage runs out of time, Hassette stops waiting: it force-terminates whatever hasn't finished and logs one ERROR naming each component.

Stopping or reloading a single app at runtime gets the same limit as the stop stage. A stop that runs past it ends as a failed, timed-out stop: the app's listeners and jobs are removed, and the instance is flagged as [needing a restart](#instances-that-need-a-restart).

After shutdown, `hassette run` checks what is still alive before it exits. It cancels every remaining task and waits up to 5 seconds for them. A task still running then is named in one ERROR, and the process exits without waiting for it. Anything else that holds the process past that point — a thread that never returns, an exit handler that hangs — gets 1 more second. Then Hassette logs one ERROR naming every live thread with its stack, and exits. A process supervisor would otherwise have to kill it. An exit that abandons work this way exits 70 instead of 0, so your supervisor can tell it from a clean stop (systemd shows the unit as failed). An exit after a fatal error still exits 1, and a configuration error still exits 78.

A clean exit never waits on this check: finished tasks and idle worker threads end at once. Python's own exit handlers (`atexit`) don't run when Hassette exits this way, as when a supervisor kills the process. Embedded runs and test harnesses don't run the check at all; only `hassette run` does.

!!! warning "Give your supervisor more time than Hassette needs"
    Set your supervisor's stop grace period above `total_shutdown_timeout_seconds`, with some headroom. For Docker, that setting is `stop_grace_period`, and the [compose example](../getting-started/docker/index.md#step-2-create-docker-composeyml) sets it to 60 seconds. A shorter grace period kills Hassette mid-shutdown, which can skip the session record.

!!! warning "Upgrading from the old shutdown settings"
    `app_shutdown_timeout_seconds`, `resource_shutdown_timeout_seconds` and `sync_executor_shutdown_timeout_seconds` no longer exist. A config that still sets one fails to load, and Hassette won't start until you remove it. Use `shutdown_timeout_seconds` for the per-hook bound.

    `failed_instance_cleanup_timeout_seconds` no longer exists either, and fails to load the same way. An app whose `on_initialize` fails or times out is now shut down under the stop limit above, with its own shutdown hooks skipped, so the setting has nothing left to bound.

    `database.shutdown_snapshot_path` no longer exists. A config that still sets it loads, but Hassette ignores it and no longer writes a copy of the database at shutdown. If a Docker or pip install relied on that copy, stop Hassette and back up the stopped `hassette.db` yourself.

    `total_shutdown_timeout_seconds` now includes the foundation stage's fixed 25 seconds, so an explicit value leaves 25 seconds less for stopping apps than it used to, and must be greater than 25. A config that set it to 30 gets a 5-second stop stage. A supervisor grace period of 45 seconds, which older versions of the compose example used, can kill Hassette before it finishes stopping; use 60.

### Instances that need a restart

Python cancellation is cooperative. Hassette can cancel a hook or a task, but it can't stop one that catches the cancellation and keeps going. When an app instance's teardown ends and work from it may still be running, Hassette flags the instance as needing a restart. That happens when:

- a failed or timed-out `on_initialize` doesn't finish once it's cancelled,
- a task the instance started with [`self.task_bucket`](../core-concepts/apps/task-bucket.md) is still pending when its teardown ends,
- the teardown runs past its limit and Hassette force-terminates it, or the shutdown of one of its parts, such as its bus or scheduler, fails or times out,
- an exception escapes the stop's own steps, cutting the teardown short before Hassette's steps after the hooks have run. The usual cause is a `CancelledError` escaping `before_shutdown`, `on_shutdown` or `after_shutdown`: a hook that cancels its own task with `task.cancel()` and then `await`s the task directly. Wait for it with `await asyncio.wait([task])` instead. That returns once the task has finished without raising its `CancelledError`, and still lets a real cancellation of the hook through.

A shutdown hook that raised an ordinary exception or timed out, and then ended, doesn't flag the instance. Nothing from it is still running. Neither does a `cleanup()` or a [store](../core-concepts/store/index.md) close that fails or times out. Each is logged at ERROR, and the stop is reported as failed.

The flag doesn't cover worker threads. A synchronous handler, job or [`AppSync`](../core-concepts/apps/index.md#synchronous-apps) hook that is still running when it's cancelled keeps its thread until the call returns, and the instance isn't flagged for it (see [timeout limitations](#limitations)). Make long-running work `async` so cancellation stops it.

A flagged instance:

- logs one ERROR naming the instance and what may still be running, such as the pending task names
- reports `failed` with that reason until Hassette restarts, even after the app is stopped or removed from the config
- appears in `hassette status`, is counted in the `Restart` column of `hassette app`, and is listed on the web UI's Apps page as needing a look
- carries `needs_restart` (the reason, pending task names and when it was flagged) on its instance in `GET /api/apps` and on `app_status_changed` WebSocket events, and its app carries `needs_restart_count`
- isn't replaced until Hassette restarts, as described below

Hassette doesn't create a new instance at a flagged instance's place, because the old one's work may still be running. Hassette refuses a start, a reload, or a config or file change that would create one. A stop of a flagged instance is refused too: no live instance is left to stop, and nothing Hassette does can end work that ignored cancellation. The app's other instances still start, stop and reload as usual.

A refused action from the web UI, the CLI, or the REST API answers `409` `needs_restart`, naming the instance and why it was flagged. [Reload changed](../web-ui/manage-apps.md#reload-changed) and [Reload all](../web-ui/manage-apps.md#reload-all) list the refused instance in their result instead. Nothing is logged, since the response already carries the refusal. A refused start or reload with no one to answer, at startup or after a config or file change, logs one ERROR instead: it names the instance and why it was flagged, and says to restart Hassette. [API Error Responses](../web-ui/api-errors.md#app-action-outcomes) describes the per-instance outcomes an action reports.

Removing a flagged app or instance from the config and adding it back doesn't clear the flag either, so its start is still refused until Hassette restarts.

!!! warning
    The refusal is tracked by the app and the instance's name, so reordering `config` blocks doesn't move it. A renamed instance isn't refused: it starts while the old one's work may still be running, and the old name stays failed until Hassette restarts. A name moved to another app isn't refused either, and there the two instances share the name's listeners and jobs. Restart Hassette instead of renaming around a flagged instance.

Only a Hassette restart clears the flag. The usual cause is a hook or task that catches `asyncio.CancelledError`, or uses a bare `except:`, without re-raising. Fixing that code prevents a repeat.

## Scheduler Cadence

The scheduler checks for due jobs on a sleep-wake loop. It sleeps until the next due job, waking at least every 30 seconds to re-check the queue. Adding or removing a job wakes it immediately. The sleep cadence is not configurable.

A job that fires more than `scheduler.behind_schedule_threshold_seconds` (default 5) after its scheduled time logs a "behind schedule" WARNING. That warning means too many handlers are running at once or the host is overloaded.

## Database Degraded Mode

When telemetry database reads fail, the web UI loses its telemetry data. The Apps page says it couldn't check every app, or fails to load. Failed reads alone don't stop automations.

Sustained write failures do stop them. The database service fails after `max_consecutive_heartbeat_failures` health checks in a row (default 3) with no write progress. It is a required service, so Hassette exits non-zero. Automations stop until a restart policy or a manual start brings it back. A database that can't be opened at startup, for example because of its permissions, is fatal as well. One that is damaged or from a newer version is [set aside](../core-concepts/database-telemetry.md#set-aside) instead, and Hassette starts with an empty history.

Three signals show that the database is failing:

- **Logs.** A failed database health check with no write progress since the previous attempt logs an ERROR such as `Failed to update heartbeat with no write progress since the previous attempt (failure 1/3)`. A failure while other writes still complete logs a WARNING and doesn't count toward the limit.
- **Telemetry status.** When Hassette can't read a row of history from the database file, `/api/telemetry/status` returns HTTP 503 with `{"degraded": true}`, and `hassette telemetry` reports the same. The `status` field of `/api/health` ignores the database, so database monitoring polls this endpoint and watches the logs.
- **Web UI.** On that same 503, "Can't read history" appears in the sidebar, or in the header menu on a phone. A banner says some of the page may be missing or old, and the [Diagnostics page](../web-ui/diagnostics.md) says the history can't be read. Records lost to failed writes are counted on the Diagnostics page.

[Degraded Mode](../core-concepts/database-telemetry.md#degraded-mode) covers each kind of failure and the recovery steps.

For details on retention, migrations, and the telemetry schema, see [Database & Telemetry](../core-concepts/database-telemetry.md).
