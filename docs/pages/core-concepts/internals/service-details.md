# System Internals: Per-Service Details

Each section explains one service's internal mechanics and the handoffs around it. The Bus section follows an inbound Home Assistant event through dispatch; later sections focus on scheduler, state, API, database, and web-layer behavior.

## `Bus` Internals

Each app gets a [`Bus`][hassette.bus.bus.Bus] handle — a lightweight per-app object that delegates to the shared [`BusService`][hassette.core.bus_service.BusService] singleton. The `Bus` translates `on_*()` calls into [`Listener`][hassette.bus.listeners.Listener] objects. `BusService` indexes those listeners by topic and drives dispatch.

```mermaid
flowchart TD
    accTitle: Bus Event Routing
    accDescr: From app subscription through predicate filtering to handler invocation

    subgraph registration["Registration"]
        on["Bus.on_*()"]
        pca["Predicates (P)<br/>Conditions (C)<br/>Accessors (A)"]
        L["Listener"]
        on --> pca --> L
    end

    subgraph routing["BusService Router"]
        exact["Exact topics<br/><i>light.kitchen</i>"]
        glob["Glob topics<br/><i>light.*</i>"]
    end

    subgraph dispatch["Dispatch"]
        match["Predicate check"]
        exec["CommandExecutor"]
        handler["App handler"]
        match --> exec --> handler
    end

    L -- "add_listener()<br/>exact topic" --> exact
    L -- "add_listener()<br/>glob topic" --> glob
    exact & glob -- "event arrives" --> match

    style registration fill:#e8f0ff,stroke:#6688cc
    style routing fill:#f0f8e8,stroke:#88aa66
    style dispatch fill:#fff0e8,stroke:#cc8844
```

### Event Dispatch Pipeline

`BusService.dispatch()` runs these steps on every inbound event.

A `state_changed` event for `light.office` expands into three candidate topics in specificity order:

1. `hass.event.state_changed.light.office` (entity-exact)
2. `hass.event.state_changed.light.*` (domain-glob)
3. `hass.event.state_changed` (base topic)

Events with other `event_type` values expand to only the base topic.

`BusService` iterates the three topics in order and collects matching listeners from the `Router`. The router stores two separate indexes: one for exact topics, one for glob topics. A listener is collected at most once, deduplicated by `listener_id`.

Each collected listener runs `Listener.evaluate(event)`. Predicates registered via `P.*` and conditions registered via `C.*` are evaluated here. The result is `MATCHED`, `OUT_OF_SCOPE`, or the index of the first filter that rejected the event. An out-of-scope event is skipped silently. A filter rejection is also skipped, but it is recorded as a `filter` near-miss in `listener_misses`. A predicate that *raises* an exception is logged, recorded as an `ExecutionRecord` with `status="error"`, and routed to the listener's `on_error` handler (or the app-level fallback). The raising listener is skipped, but sibling listeners in the same fanout are unaffected.

Each passing listener enters a [`TaskBucket`][hassette.task_bucket.task_bucket.TaskBucket] dispatch task. Non-duration listeners run the handler through `CommandExecutor.execute()` in a child task that the dispatch task spawns and awaits. Duration listeners start a hold timer instead; only the later timer callback invokes the handler if the predicate still matches. Matching listener dispatch tasks for a given event are spawned independently.

### `Listener` Internal Structure

`Listener` composes four sub-structs:

| Sub-struct | Holds |
|---|---|
| [`ListenerIdentity`][hassette.bus.listeners.ListenerIdentity] | Ownership and telemetry fields (owner ID, app key, instance name, listener name, handler names, source location/source, source tier) |
| [`ListenerOptions`][hassette.bus.listeners.ListenerOptions] | Behavioral timing parameters (debounce, throttle, once, timeout, timeout disablement, execution mode, backpressure) |
| [`HandlerInvoker`][hassette.bus.invoker.HandlerInvoker] | Handler invocation, dispatch, and rate limiting |
| [`EntityWatch`][hassette.bus.listeners.EntityWatch] | The entity a listener tracks, plus its duration hold and timer lifecycle |

Registration is synchronous with the database. `sub.listener.db_id` is a valid integer immediately when the awaited `bus.on_*()` call returns.

### Rate Limiting

`HandlerInvoker` delegates to `RateLimiter` when `debounce` or `throttle` is set.

`RateLimiter.debounced_call()` cancels any pending debounce task before spawning a replacement. Each replacement captures the current event in its closure. Only the most recent event fires after the quiet window elapses. The previous task's closure is discarded entirely.

`RateLimiter.throttled_call()` drops the handler if fewer than `throttle` seconds have elapsed since the last call it let through, and records the time only when it lets a call through. The check-and-set is atomic under asyncio's single-threaded event loop. The clock defaults to `time.monotonic` but accepts an injectable `clock` callable, letting tests advance time deterministically instead of sleeping past the throttle window.

### Listener Behavior Options

| Option | Effect |
|---|---|
| `debounce=N` | Each event resets the timer and replaces the previous one; the handler fires once, with the latest event, after N seconds of quiet |
| `throttle=N` | The handler fires immediately, then further calls are suppressed for N seconds |
| `duration=N` | The handler fires only if the predicate still matches after N seconds |
| `once=True` | The listener auto-cancels after the first invocation attempt, even if the handler raises |
| `timeout=N` | Overrides the global handler timeout for this listener |
| `timeout_disabled=True` | Disables timeout enforcement for this listener |
| `mode=...` | Controls overlapping invocations for the same listener: `single`, `restart`, `queued`, or `parallel` |
| `backpressure=...` | Controls behavior when the global dispatch concurrency limit is saturated: `block` or `drop_newest` |

## `Scheduler` Internals

[`Scheduler`][hassette.scheduler.scheduler.Scheduler] wraps convenience methods (`run_in`, `run_once`, `run_every`, `run_daily`, `run_cron`, `schedule`) around trigger objects. Jobs with a concrete next occurrence (`schedule_status=SCHEDULED`) enter a shared min-heap inside [`SchedulerService`][hassette.core.scheduler_service.SchedulerService].

```mermaid
flowchart TD
    accTitle: Scheduler Job Pipeline
    accDescr: From convenience methods through triggers to the dispatch loop

    subgraph api["Scheduler API"]
        methods["run_*() / schedule()"]
    end

    subgraph triggers["Triggers"]
        T["Trigger<br/><i>implements TriggerProtocol</i>"]
    end

    subgraph engine["SchedulerService"]
        heap["Min-heap<br/>by fire_at"]
        loop["serve() loop"]
        exec["CommandExecutor"]
        heap -- "pop due" --> loop --> exec
    end

    methods --> T
    T -- "Job" --> heap
    exec -. "re-enqueue<br/>if recurring" .-> heap

    style api fill:#e8f0ff,stroke:#6688cc
    style triggers fill:#f0f8e8,stroke:#88aa66
    style engine fill:#fff0e8,stroke:#cc8844
```

### Trigger Evaluation Loop

`SchedulerService.serve()` loops indefinitely. Each iteration:

1. Calls `_ScheduledJobQueue.pop_due_and_peek_next(now)`: pops all jobs whose dispatch time (`fire_at`) is at or before `now`. It returns the next scheduled time. `now` comes from the instance's clock, `Hassette.clock`.
2. Spawns a `TaskBucket` task for each due job via [`CommandExecutor`][hassette.core.command_executor.CommandExecutor].
3. Sleeps on the clock until the next job's `fire_at` time, through `Clock.sleep_until()` (`src/hassette/clock.py`).

The production clock sleeps in steps of at most `MAX_SLEEP_SECONDS`. It re-reads wall time after each step. A system clock change or a suspend therefore delays a job by at most one step. When no jobs are queued, the loop sleeps until it is woken. The `kick()` method cancels the sleep immediately. It fires whenever a job is enqueued or a queued job is removed. The loop then sees schedule changes without waiting out the previous sleep.

`serve()` is the only code that pops the heap. In tests, the harness's manual clock wakes the same sleep when a test moves time. Jobs therefore fire through the production loop (see [Time control](../../testing/time-control.md)).

### Trigger-to-Job Translation

| Convenience method | Trigger object | Behavior |
|---|---|---|
| `run_in(fn, delay=N)` | [`After`][hassette.scheduler.triggers.After] | One-shot after N seconds |
| `run_once(fn, at=T)` | [`Once`][hassette.scheduler.triggers.Once] | One-shot at a specific time |
| `run_every(fn, seconds=N)` | [`Every`][hassette.scheduler.triggers.Every] | Recurring every N seconds |
| `run_daily(fn, at="HH:MM")` | [`Daily`][hassette.scheduler.triggers.Daily] | Wall-clock daily at HH:MM |
| `run_cron(fn, expression=E)` | [`Cron`][hassette.scheduler.triggers.Cron] | Croniter expression |
| `schedule(fn, trigger=T)` | Custom `T` | Implements [`TriggerProtocol`][hassette.types.types.TriggerProtocol] |

`Daily` uses `CronTrigger` internally rather than a 24-hour interval. A naive fixed interval would drift across DST transitions. `CronTrigger` computes `next_run` in the configured timezone and handles fall-back ambiguity by selecting the second (post-transition) occurrence.

### Missed-Job Handling

`SchedulerService` does not make up missed executions while it is running. A job whose dispatch time (`fire_at`) passed while the scheduler loop was blocked or paused in-process fires once on the next `pop_due_and_peek_next` call, not multiple times for the skipped interval. Scheduled jobs live in the in-memory heap and are not rehydrated from telemetry after a process restart. After a job fires, the scheduler calls the trigger's `next_run_time(previous_run, current_time)`. The recurring built-in triggers (`Every`, `Daily`, `Cron`) return a time strictly after `current_time`. `Every` steps forward by whole intervals. The job schedules forward from now rather than from its originally missed time.

### Jitter and Job Groups

`jitter=N` adds a random offset drawn from `[0, N]` seconds, rolled when each next run is set. Jobs in the same group share a `group=` label. `Scheduler.remove_group(group)` removes all jobs with that label. Named jobs (`name=`) support deduplication: `if_exists="skip"` returns the existing job only when the new registration matches its configuration; a changed configuration raises `ValueError`. `if_exists="replace"` removes the existing job and re-registers.

Only jobs with `schedule_status=SCHEDULED` (a concrete next automatic occurrence) sit in the heap. `SchedulerService._jobs_by_id` is the service-level live registry — the authority for whether a job exists at all, independent of heap membership. A `waiting` (an [`EntityTime`](../scheduler/triggers.md#entity-driven-times) job, whose time comes from a Home Assistant entity, with no usable time right now), `completed` (every automatic occurrence fired, or the trigger raised), or `manual` (registered through `Scheduler.register()`, which takes no trigger and never fires on its own) job stays in the registry and is fully addressable — for listing, removal, and manual submission — without ever occupying a heap slot.

## `StateManager` and `StateProxy`

`StateProxy` is a shared singleton maintaining an in-memory cache of all entity states. [`StateManager`][hassette.state_manager.state_manager.StateManager] is the per-app interface over it — the `self.states` handle — providing typed access with Pydantic model validation. App code never touches `StateProxy` directly.

```mermaid
flowchart TD
    accTitle: State Management
    accDescr: How entity states flow from HA through the cache to typed app access

    subgraph sources["Cache Population"]
        bus_sub["state_changed events<br/>(applied before dispatch)"]
        poll["Periodic poll<br/>(run_every)"]
    end

    subgraph proxy["StateProxy"]
        cache["In-memory dict<br/>entity_id to HassStateDict"]
    end

    subgraph access["StateManager (per-app)"]
        attr["self.states.light<br/><i>DomainStates[LightState]</i>"]
        item["self.states[CustomState]<br/><i>DomainStates[T]</i>"]
        get["self.states.get(entity_id)<br/><i>typed lookup</i>"]
    end

    subgraph convert["Type Conversion"]
        SR["StateRegistry<br/>domain to model class"]
        TR["TypeRegistry<br/>scalar conversion"]
    end

    bus_sub --> cache
    poll --> cache
    cache --> attr & item & get
    attr & item --> SR & TR
    get --> SR

    style sources fill:#f0f8e8,stroke:#88aa66
    style proxy fill:#fff0e8,stroke:#cc8844
    style access fill:#e8f0ff,stroke:#6688cc
    style convert fill:#f8f0ff,stroke:#8866cc
```

### Cache Population

`StateProxy` declares `depends_on: [ApiResource, SchedulerService]`. `WebsocketService` marks itself ready as soon as it initializes, whether or not Home Assistant is reachable, so its readiness says nothing about the connection. A dependency on it would therefore not mean a connection exists. `StateProxy` instead starts its initial cache load from the connection itself.

First, `start_event_intake()` lets `StateProxy` start writing `state_changed` events to its cache. `StateProxy` holds no bus subscription. Instead, `BusService.dispatch()` awaits `StateProxy.apply_state_change()` for each `state_changed` event before it starts any listener for that event.

A handler reading `self.states` therefore sees its own event's state or a newer one. The exception is an event the cache rejects, such as one from a superseded connection, or an update that raises. A raised error is logged and the event is still dispatched.

The same call registers WebSocket connect and disconnect observers, so `StateProxy` hears about every new connection.

Second, a background bootstrap task runs a synchronization pass if the WebSocket is already connected. Otherwise the connected observer `StateProxy` registered in the first step starts the pass when the connection arrives. The pass fetches all entity states via `get_states_raw()` and builds a candidate states dict from the result. It applies the `state_changed` events that arrived during the fetch on top of that candidate, so older fetched data never overwrites them. Then it replaces the `states` dict with the candidate. A periodic `run_every` job calls `load_cache()` at `state_proxy_poll_interval_seconds` intervals, which requests the same synchronization to recover from any missed events.

### Lock-Free Reads

`StateProxy.get_state()` reads from `self.states` without acquiring a lock. CPython dict reads are safe without locking because dict assignment replaces whole objects atomically. Writers use a `FairAsyncRLock` when updating the dict to prevent concurrent write corruption. Readers never contend with each other.

### Type Conversion and Model Caching

[`DomainStates`][hassette.state_manager.state_manager.DomainStates] wraps a `StateProxy` and a model class. On each entity access, `DomainStates._validate_or_return_from_cache()` checks whether the raw state dict is the same object it last converted for that entity. `StateProxy` stores a new dict for every event, fetch, and seed (the harness copies a seeded dict). It never edits a stored dict, so the same object means the same content, and the cached Pydantic model is returned without re-running validation.

A different dict is compared by value with the one the cache holds. Equal content reuses the cached model, and the cache entry then tracks the new dict, so the next read is an identity hit again. Only changed content triggers a full validation pass and replaces the cached entry. Neither `last_updated` nor `context_id` decides this: two seeded states can share a timestamp, and Home Assistant attaches one context to every state with the same cause.

Every full synchronization, including the periodic poll (`state_proxy_poll_interval_seconds`), replaces every stored dict. The first read of each entity after a poll, in each app's view, therefore pays a dict comparison rather than an identity check. An entity whose `last_reported` moved since the last read (a sensor that re-reported an unchanged value) converts again, because its `last_reported` really did change.

`StateManager.__getattr__` caches `DomainStates` instances by model class in `_domain_states_cache`. Accessing `self.states.light` multiple times returns the same `DomainStates` object.

### Disconnect and Reconnect

On WebSocket disconnect, `StateProxy` cancels any in-flight synchronization and marks the cache **stale** (or **unavailable** if the first synchronization never completed). It keeps `self.states` and keeps accepting `state_changed` events. State reads continue returning stale cached data while disconnected; [`ResourceNotReadyError`][hassette.exceptions.ResourceNotReadyError] is reserved for reads while the cache is unavailable. On reconnect, `StateProxy` runs a full synchronization pass for the new connection. Its event intake and WebSocket observers stay in place across the disconnect, so nothing is re-registered.

## Api Internals

The per-app [Api][hassette.api.api.Api] handle delegates all network I/O to two shared singletons: [`ApiResource`][hassette.core.api_resource.ApiResource] (REST) and [`WebsocketService`][hassette.core.websocket_service.WebsocketService] (WebSocket).

```mermaid
flowchart TD
    accTitle: Api Transport
    accDescr: How per-app Api delegates to shared REST and WebSocket transports

    subgraph app["Per-App"]
        Api
    end

    subgraph transport["Shared Singletons"]
        AR["ApiResource<br/>(aiohttp)"]
        WS["WebsocketService"]
    end

    subgraph ha["Home Assistant"]
        REST["REST API"]
        WSAPI["WebSocket API"]
    end

    Api -- "get_state(id)" --> AR
    Api -- "call_service()<br/>get_states()" --> WS
    AR -- "HTTP" --> REST
    WS -- "WS frame" --> WSAPI

    style app fill:#e8f0ff,stroke:#6688cc
    style transport fill:#fff0e8,stroke:#cc8844
    style ha fill:#f0f0f0,stroke:#999
```

### Transport Routing

| Method | Transport | Pattern |
|---|---|---|
| `get_state(entity_id)` | REST | `GET /api/states/{id}` |
| `get_state_raw(entity_id)` | REST | `GET /api/states/{id}` |
| `get_states()` | WebSocket | `get_states` command |
| `call_service()` | WebSocket | `call_service` command |
| `set_state()` | REST | `POST /api/states/{id}` |
| `fire_event()` | WebSocket | `fire_event` command |
| `ws_send_and_wait()` | WebSocket | Raw message, blocks for result |
| `ws_send_json()` | WebSocket | Raw message, fire-and-forget |
| `rest_request()` | REST | Raw `aiohttp` request |

`ws_send_and_wait()`, `ws_send_json()`, and `rest_request()` are the internal transport behind the typed methods. They are unsupported for app code.

### Authentication

`HassetteConfig.token` holds a long-lived access token. `ApiResource` injects it as a `Bearer` header on every REST request. The WebSocket auth handshake waits for HA's `auth_required` message, then sends an `auth` frame. Every rejected token gets three retries 60 seconds apart, whether or not it ever worked. The fourth consecutive rejection parks the WebSocket in `ConnectionState.AUTH_FAILED`, and the process stays up without reconnecting. The service stays ready throughout. Its ready reason carries the connection status. See [Rejected access token](../../operating/index.md#rejected-access-token) for what the user sees.

### Connection Management

`ApiResource` holds a single `aiohttp.ClientSession`. `WebsocketService.serve()` owns the WebSocket connection's only retry loop and never gives up on an unreachable HA; [Operating Hassette](../../operating/index.md#websocket-reconnection) covers its pacing. A connection counts as up (`CONNECTED`) only once HA reports, over the WebSocket, that its own startup state has reached `RUNNING`. On reconnect, `StateProxy` runs a full state synchronization; its event intake stays in place across the disconnect. Per-app `Api` instances share the same underlying connections. There is no per-app connection pool.

## Database Internals

[`DatabaseService`][hassette.core.database_service.DatabaseService] stores all telemetry in a local SQLite file. Schema management uses SQLite's native `PRAGMA user_version` with numbered `.sql` migration files.

### Schema

The database has ten tables:

| Table | Purpose |
|---|---|
| `sessions` | One row per Hassette process run; tracks start/stop time and error info |
| `listeners` | One row per registered bus listener; natural key `(app_key, instance_name, name, topic)` |
| `scheduled_jobs` | One row per registered scheduler job; natural key `(app_key, instance_name, job_name)` |
| `executions` | Handler/job execution outcomes, including predicate failures and skipped scheduler predicates; unified with `kind` discriminator |
| `log_records` | Captured log lines with `execution_id` linkage |
| `blocking_events` | Detected blocking-event records from watchdog and monkeypatch tiers |
| `api_writes` | One row per named `Api` write an app sent to Home Assistant, with how it ended |
| `lifecycle_events` | One row per app status, connection state, or block change, with a per-kind `details` JSON object |
| `listener_misses` | Hourly counts of events that reached an app listener without running it, per listener, reason and filter |
| `app_manifests` | Persisted app manifest metadata for dashboard and seed-database workflows |

`executions` stores one row per handler or job execution outcome. Most rows correspond to actual handler/job invocations, but the table also records pre-invocation outcomes such as predicate failures and scheduler predicates that return `False` (`status='skipped'`). The `kind` column holds `'handler'` or `'job'`. `listener_id` and `job_id` are nullable foreign keys into `listeners` and `scheduled_jobs` respectively. A `CHECK` constraint enforces that exactly one is non-null per row: `CHECK ((listener_id IS NOT NULL) + (job_id IS NOT NULL) = 1)`.

Six views (`active_listeners`, `active_app_listeners`, `active_framework_listeners`, and their scheduled-job equivalents) pre-filter retired registrations.

### Migration System

The migration runner reads `PRAGMA user_version` from the on-disk database and applies each numbered `.sql` file in order. Every migration runs inside `BEGIN IMMEDIATE` / `COMMIT`, with `PRAGMA user_version = N` as the final statement. A crash mid-migration leaves the version at N-1; the next startup retries from that point.

On a fresh database (`user_version = 0`), the runner sets `auto_vacuum = INCREMENTAL` via a separate connection before any transaction. `PRAGMA auto_vacuum` cannot be changed inside `BEGIN IMMEDIATE`, so it must precede the first transaction.

`DatabaseService.handle_schema_version()` runs before migrations:

| On-disk version | Code action |
|---|---|
| Matches expected head | No action |
| Older than expected head | Log info, keep database, allow pending migrations to apply incrementally |
| `0` on existing file | Treat as unversioned legacy schema, delete and recreate |
| Newer than expected head | Raise [`SchemaVersionError`][hassette.exceptions.SchemaVersionError]; manual intervention required |

`SchemaVersionError` fails `DatabaseService` at startup, which is fatal for any service, so a version-ahead database stops the process immediately.

### Write Pipeline

`DatabaseService` serializes all writes to `hassette.db` through its `WriteQueue` (`core/database_write_queue.py`): a bounded `asyncio.Queue` drained by one background worker task. Callers submit a coroutine to `DatabaseService.submit()` and await its result, or submit a fire-and-forget coroutine via `enqueue()`. The worker processes queue items one at a time. Internally, each item is a `(coroutine, future)` pair; when a future is present, the result or exception is delivered through it.

`hassette-state.db`, where app-declared entities keep their values, has its own `WriteQueue`, owned by `IntegrationService`'s `EntityStore`, so a backlog or stall on either file never holds up the other.

A dedicated read connection (`_read_db`) runs with `PRAGMA query_only = ON` and a 5-second busy timeout. Read queries never contend with the write worker.

### Synchronous Registration

`BusService` declares `depends_on: [DatabaseService, SyncExecutorService]`. `SchedulerService` declares the same two plus `BusService`, and `AppHandler` depends on `DatabaseService` through `AppBootstrapCoordinator`. The database is ready before any listener or job registration runs, and the dedicated sync-handler executor outlives Bus, Scheduler, and the App lifecycle hooks so it is torn down only after them at shutdown. Each `bus.on_*()` call awaits the `DatabaseService.submit()` call inline, so `sub.listener.db_id` is a valid integer when the awaited registration returns. `Scheduler` methods behave identically.

### Retention

A background loop in `DatabaseService.serve()` runs retention cleanup every `DatabaseConfig.retention_interval_seconds` seconds (default 3600s). `_RETENTION_TABLES` (in `core/retention_targets.py`) declares each managed table with its retention column. Each entry carries a `retention_days_getter` lambda that reads the configured value from `HassetteConfig`. The same loop also runs a size failsafe every `DatabaseConfig.size_failsafe_interval_seconds` seconds (default 3600s). When live data (in-use pages) exceeds a configured size threshold, it deletes old rows in batches from `_FAILSAFE_TABLES` (the subset of `_RETENTION_TABLES` not marked `failsafe_exempt`). The `log records` target is exempt, so INFO-and-above lines expire only by age; the `debug log records` target selects the same table's DEBUG rows by `level` and comes first in the failsafe order. After deleting, the failsafe reclaims free pages and truncates the WAL on a best-effort basis.

At startup, `on_initialize()` runs the size failsafe and then retention cleanup as one catch-up, bounded by half of `LifecycleConfig.startup_timeout_seconds`. Both passes commit per batch, so a restart in the middle of a backlog resumes where the last pass stopped. If the catch-up runs out of time, startup continues and the `serve()` loop picks up whatever is left.

## Web/UI Layer

[`WebApiService`][hassette.core.web_api_service.WebApiService] starts a uvicorn/FastAPI server. Two data source services provide live state and historical telemetry to the frontend.

```mermaid
flowchart TD
    accTitle: Web Layer
    accDescr: How the frontend connects to backend data sources

    subgraph browser["Browser"]
        SPA["React SPA"]
    end

    subgraph server["WebApiService"]
        rest["REST endpoints<br/>/api/health, /api/apps,<br/>/api/telemetry/*, ..."]
        ws["/api/ws<br/>WebSocket"]
        static["Static files<br/>SPA catch-all"]
    end

    subgraph data["Data Sources"]
        RQS["RuntimeQueryService<br/><i>live state,<br/>WS broadcast</i>"]
        TQS["TelemetryQueryService<br/><i>SQLite: listeners, jobs,<br/>errors</i>"]
    end

    SPA -- "fetch" --> rest
    SPA <-- "push events" --> ws
    rest --> RQS & TQS
    ws --> RQS

    style browser fill:#e8f0ff,stroke:#6688cc
    style server fill:#fff0e8,stroke:#cc8844
    style data fill:#f0f8e8,stroke:#88aa66
```

### WebApiService

`WebApiService.serve()` calls `create_fastapi_app()` and passes the result to `uvicorn.Server`. The uvicorn instance uses `ws="websockets-sansio"` and `lifespan="off"`. On `CancelledError` during shutdown, the service calls `asyncio.shield(server.shutdown())` to give uvicorn a graceful exit window before propagating cancellation.

When `config.web_api.run` is `False`, `serve()` blocks on `shutdown_event.wait()` without binding a port. The dependency graph remains intact, and services that depend on `WebApiService` being ready still start normally.

### RuntimeQueryService

`RuntimeQueryService` subscribes to bus events on initialization and broadcasts WebSocket-push-worthy events as they arrive. Service status changes, connectivity events, app-load completions, and batched execution completions are serialized by `build_and_broadcast()` or `broadcast_envelope()` and fanned out to all registered WebSocket clients. App status changes and declared entity state don't come through the bus: their writers call `publish_app_status()` and `publish_entity_state()` directly, so clients receive them in write order. Every message reaches the client queues through one synchronous `put_to_clients()`. It also wires the logging capture handler to the same broadcast path so live log records can stream to the UI.

Each connected client gets its own `asyncio.Queue` of bounded size (`WS_CLIENT_QUEUE_MAX`). When a broadcast finds a client's queue full, that client is unregistered, its backlog is discarded, and its socket is closed with code 1013 (Try Again Later) and a warning in the log. A client that stops accepting data entirely is closed the same way once a single send has waited `WS_SEND_TIMEOUT_SECONDS`. The client reconnects and refetches, so it never keeps an open socket after missing a message. Other clients are unaffected. Clients register via `register_ws_client()` and deregister via `unregister_ws_client()`.

### TelemetryQueryService

`TelemetryQueryService` serves all historical data: listener registrations, job registrations, execution records, and log lines. Queries run against `DatabaseService.read_db` (the dedicated read connection) to avoid contending with the write worker.

### SPA Routing

`create_fastapi_app()` reads the built `index.html` once and checks the build is servable (`load_spa_shell` in `hassette/web/spa.py`). If it isn't, Hassette logs an error and mounts no SPA routes, while the API keeps running. That happens when:

- `index.html` is missing or can't be read
- `index.html` lacks the `<base href="/" />` marker (a stale build)
- the `assets/` directory is missing

Otherwise it mounts `/assets` via `StaticFiles`, and a `spa_catch_all` handler covers all remaining non-API paths (its route excludes `/api`, so unknown API paths get the router's own 404): it serves files from the SPA build directly, returns 404 for other filenames matching `_STATIC_EXTENSIONS`, and renders the shell for everything else, `index.html` included. This enables client-side routing inside the React SPA.

The shell's `<base href>` is set per request. `X-Ingress-Path` (Home Assistant ingress) or `X-Forwarded-Prefix` from a `trusted_proxies` peer names the prefix the proxy stripped, and the frontend resolves every URL against it. A base header that is present but rejected (untrusted peer, malformed or repeated value, or auth disabled) gets a 403 page naming the cause instead of the shell; [Serving under a sub-path](../../web-ui/index.md#serving-under-a-sub-path) covers the setup and each fix.
