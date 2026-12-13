# Internals

!!! note "For contributors"
    This page explains how Hassette is put together. It's for people working on Hassette itself or writing a custom `Service`. A `Service` is a component that runs a background loop for the life of the process. App authors don't need this page to build automations. It describes the shape of the system, not a stable API. Implementation details change between releases. The source under `src/hassette/core/` and `src/hassette/resources/` is the authority.

Hassette is a tree of long-running services that share one event loop. A few services talk to Home Assistant, a few dispatch events and jobs, and the rest record telemetry and serve the web UI. Apps sit on top of that tree and reach it only through five handles each app gets:

- [`Bus`](../core-concepts/bus/index.md) subscribes the app's handlers to events.
- [`Scheduler`](../core-concepts/scheduler/index.md) runs the app's jobs at set times or intervals.
- [`Api`](../core-concepts/api/index.md) calls Home Assistant's REST and WebSocket APIs.
- [`StateManager`](../core-concepts/states/index.md) reads typed entity states from a shared cache.
- [`Integration`](../core-concepts/apps/integration-entities.md) declares entities that Home Assistant shows for the app.

## Event Pipeline

An event passes through four services before it reaches a handler.

[`WebsocketService`][hassette.core.websocket_service.WebsocketService] receives raw frames from Home Assistant over one persistent connection. It hands each event to [`EventStreamService`][hassette.core.event_stream_service.EventStreamService], whose bounded in-process channel decouples receiving from processing. [`BusService`][hassette.core.bus_service.BusService] reads that channel and expands each event into topics, most specific first. A `state_changed` event for `light.office` becomes `hass.event.state_changed.light.office`, then `hass.event.state_changed.light.*`, then `hass.event.state_changed`. Every listener subscribed to a matching topic is a candidate. [`CommandExecutor`][hassette.core.command_executor.CommandExecutor] runs each matching handler and records the result in the telemetry database.

```mermaid
flowchart TD
    accTitle: Event and Data Flow
    accDescr: Inbound event pipeline and outbound API calls

    subgraph ha_in["Home Assistant"]
        HA_IN(("Inbound<br/>WS events"))
    end

    subgraph inbound["Inbound Pipeline"]
        WS["WebsocketService<br/><i>receive loop</i>"]
        ESS["EventStreamService<br/><i>memory channel</i>"]
        BS["BusService<br/><i>topic expand + filter</i>"]
        CE["CommandExecutor<br/><i>invoke + record</i>"]
        WS --> ESS --> BS --> CE
    end

    subgraph cache["State Cache"]
        SP["StateProxy"]
    end

    subgraph app["App"]
        Handler["on_* handler"]
    end

    subgraph outbound["Outbound"]
        AR["ApiResource<br/>(REST)"]
        WSOut["WebsocketService<br/>(WS send)"]
    end

    subgraph ha_out["Home Assistant"]
        HA_OUT(("Outbound<br/>WS / REST"))
    end

    HA_IN --> WS
    BS -. "state_changed<br/>(applied before dispatch)" .-> SP
    CE --> Handler
    SP -. "self.states.*" .-> Handler
    Handler --> AR & WSOut
    AR & WSOut --> HA_OUT

    style ha_in fill:#f0f0f0,stroke:#999
    style ha_out fill:#f0f0f0,stroke:#999
    style inbound fill:#fff0e8,stroke:#cc8844
    style cache fill:#f0f8e8,stroke:#88aa66
    style app fill:#e8f0ff,stroke:#6688cc
    style outbound fill:#fff0e8,stroke:#cc8844
```

`BusService` writes each `state_changed` event into the [`StateProxy`][hassette.core.state_proxy.StateProxy] cache before it starts any listener for that event. A handler reading `self.states` therefore sees its own event's state or a newer one. Events dispatch one at a time. Each handler runs as its own task, so a slow handler can see a later event's state.

Outbound calls go through the app's [Api][hassette.api.api.Api] handle. Single-entity reads use [`ApiResource`][hassette.core.api_resource.ApiResource] over REST. Service calls and bulk state reads use `WebsocketService`.

## Services and Startup Order

Every framework component is a [`Resource`][hassette.resources.base.Resource]: Hassette initializes it, tracks its status, and shuts it down. A [`Service`][hassette.resources.service.Service] is a Resource with a `serve()` loop that runs for the life of the process.

A service names the services it needs in a `depends_on` class attribute. Hassette sorts the services into waves from those declarations. `DatabaseService` starts first, alone, so session tracking exists before anything else runs. The services in each later wave start concurrently. The next wave waits until every member of the current one has initialized and signaled readiness.

```mermaid
graph BT
    accTitle: Service Dependency Graph
    accDescr: Wave-based startup order, DatabaseService alone at the top, then wave 0

    subgraph dbwave["Starts First, Alone"]
        DB[DatabaseService]
    end

    subgraph wave0["Wave 0 — No Dependencies, After the Database"]
        SYNC[SyncExecutorService]
        API[ApiResource]
        WS[WebsocketService]
        INT[IntegrationService]
    end

    subgraph wave1["Wave 1"]
        BUS[BusService]
        CMD[CommandExecutor]
        LOG[LoggingService]
        TQS[TelemetryQueryService]
    end

    subgraph wave2["Wave 2"]
        SCHED[SchedulerService]
    end

    subgraph wave3["Wave 3"]
        SP[StateProxy]
    end

    subgraph wave4["Wave 4"]
        ABC[AppBootstrapCoordinator]
        RQS[RuntimeQueryService]
    end

    subgraph wave5["Wave 5 — Last to Start"]
        AH[AppHandler]
        WEB[WebApiService]
    end

    BUS --> DB & SYNC
    SCHED --> DB & SYNC & BUS
    CMD --> DB
    LOG --> DB
    TQS --> DB
    SP --> API & SCHED
    ABC --> API & BUS & SCHED & SP & SYNC & INT
    RQS --> BUS & SP & LOG
    AH --> ABC
    WEB --> RQS & TQS & SCHED

    style dbwave fill:#fff0e8,stroke:#cc8844
    style wave0 fill:#fff0e8,stroke:#cc8844
    style wave1 fill:#fff0e8,stroke:#cc8844
    style wave2 fill:#fff0e8,stroke:#cc8844
    style wave3 fill:#fff0e8,stroke:#cc8844
    style wave4 fill:#fff0e8,stroke:#cc8844
    style wave5 fill:#fff0e8,stroke:#cc8844
```

[`startup_timeout_seconds`](../operating/index.md#startup-and-shutdown-timeouts) bounds each wave. The database's wave also gets `migration_timeout_seconds` from `[hassette.database]` on top, so a slow migration can finish. A service that fails to start, or a wave that runs past its timeout, fails startup. Hassette then exits and names each failed service. Shutdown runs the waves in reverse, so `WebApiService` and `AppHandler` stop first. A final stage then stops the database and, last of all, the thread pool behind synchronous handlers.

Readiness is not the same as a working Home Assistant connection. `WebsocketService` signals readiness as soon as it initializes, before it tries to connect, so startup never blocks on an unreachable Home Assistant. The connection status travels separately, as the service's ready reason on the Diagnostics page.

## Required and Optional Services

Hassette never restarts a service inside the process. Each service declares `required`, and that decides what its failure does.

- **Required:** Hassette can't usefully run without it. A failure ends the process with a non-zero exit code and logs `Hassette terminated due to a fatal error: <reason>` at CRITICAL.
- **Optional:** Hassette keeps working without it. A failure leaves the service dead in place and logs an ERROR saying how to recover.

| Service | `required` | Why |
|---|---|---|
| `BusService` | `True` | Event dispatch |
| `SchedulerService` | `True` | Job execution |
| `SyncExecutorService` | `True` | Thread pool behind synchronous handlers |
| `WebsocketService` | `True` | Covers failures inside Hassette. A Home Assistant outage never reaches it, since `serve()` [reconnects in place](../operating/index.md#websocket-reconnection) |
| `DatabaseService` | `True` | Telemetry and session storage |
| `CommandExecutor` | `True` | Handler and job execution records |
| `WebApiService` | `True` | The HTTP API, the UI, the CLI, and `/api/health/live` |
| `AppHandler` | `True` | Runs app bootstrap |
| `FileWatcherService` | `False` | Config hot-reload |
| `WebUiWatcherService` | `False` | Web UI live-reload |

Every concrete `Service` subclass declares `required` in its own class body, or class definition fails with a `TypeError`. Only a direct child of `Hassette` can be required, so a service an app owns declares `required = False`. The app creates it with `self.add_child()`. Hassette initializes it after the app's initialization hooks and stops it with the app. `depends_on` applies only to direct children of `Hassette`, so an app-owned service starts with its app rather than in a wave:

```python
--8<-- "pages/internals/snippets/service_required.py"
```

A failed start at boot is fatal for any service, required or optional.

!!! warning
    A fatal exit leaves Hassette down unless something restarts it: the Home Assistant add-on Watchdog, a Docker `restart:` policy, or a systemd `Restart=on-failure` unit. [Fatal exit](../web-ui/health-endpoints.md#fatal-exit) has policy examples. The reason lands in that supervisor's log.

## Service States

Each Resource reports its status as a [`ResourceStatus`][hassette.ResourceStatus]. Status changes are published on the bus, which is what [`on_hassette_service_status`](../core-concepts/bus/methods.md#on_hassette_service_status-and-shorthands) subscribes to.

```mermaid
stateDiagram-v2
    [*] --> NOT_STARTED
    NOT_STARTED --> STARTING : initialize()
    STARTING --> RUNNING : handle_running()
    STARTING --> FAILED : initialization failure
    RUNNING --> STOPPING : shutdown()
    RUNNING --> FAILED : unhandled exception
    STOPPING --> STOPPED : clean exit
    RUNNING --> CRASHED : FatalError raised from serve()
    CRASHED --> STOPPING : shutdown()
    FAILED --> STOPPING : shutdown()
    STOPPED --> [*]

    classDef error fill:#ffe8e8,stroke:#cc6666
    class FAILED, CRASHED error
```

- `STARTING` covers the lifecycle hooks and the initialization of the resource's children.
- `RUNNING` begins just before `serve()` starts and lasts as long as it runs.
- `FAILED` means initialization, a shutdown hook, or `serve()` failed.
- `CRASHED` means a [`FatalError`][hassette.exceptions.FatalError] escaped `serve()`.

When a required service fails any other way, its own status stays `FAILED`. Hassette still publishes a `CRASHED` status event for it, marking that the failure ended the process. Neither state is ever left by a restart.

`STOPPED` means the lifecycle finished, not that every task stopped. A shutdown whose work may still be running leaves the resource unable to start again in the same process. For apps, that shows up as an [instance that needs a restart](../operating/index.md#instances-that-need-a-restart).

## How Apps Fit In

Services form a parent/child tree rooted at the `Hassette` instance. Apps are not children of that tree. `AppHandler` creates them, and `AppRegistry` tracks them.

```mermaid
graph TD
    accTitle: Component Ownership
    accDescr: Shared framework services under the Hassette root, and the per-app handles that delegate to them

    Hassette --> shared

    subgraph shared["Shared Services"]
        BusService
        SchedulerService
        StateProxy
        ApiResource
        IntegrationService
        AppHandler
    end

    subgraph perapp["Per App Instance"]
        App
        App --> Bus
        App --> Scheduler
        App --> StateManager
        App --> Api
        App --> Integration
    end

    AppHandler -. "creates and tracks" .-> App
    Bus -. delegates .-> BusService
    Scheduler -. delegates .-> SchedulerService
    StateManager -. delegates .-> StateProxy
    Api -. delegates .-> ApiResource
    Integration -. delegates .-> IntegrationService

    style shared fill:#fff0e8,stroke:#cc8844
    style perapp fill:#f8f0ff,stroke:#8866cc
```

Each handle is a thin wrapper that owns only its app's registrations. When an app stops, its `Bus` removes its listeners from `BusService` and its `Scheduler` removes its jobs from `SchedulerService`. The shared services keep running for every other app.

Apps start later than the services. `AppHandler` holds every app back until Home Assistant is connected. It also waits for `StateProxy` to load its first full snapshot of states. `on_initialize` therefore always sees a populated cache. A later disconnect doesn't stop running apps. The cache goes stale and refreshes on reconnect. [Apps — Lifecycle](../core-concepts/apps/lifecycle.md) covers the hooks an app implements.

## Next Steps

- [Apps — Lifecycle](../core-concepts/apps/lifecycle.md): the initialization and shutdown hooks an app implements
- [Operating Hassette](../operating/index.md): reconnection, timeouts, shutdown limits, and degraded modes
- [Contributing guide](https://github.com/NodeJSmith/hassette/blob/main/CONTRIBUTING.md): how to set up a development checkout
