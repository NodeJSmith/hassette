# Architecture & Data Flow

This section covers Hassette's internal architecture for contributors and advanced users. App authors do not need this section to build automations.

Three pages make up the internals section:

- **Architecture & Data Flow** (this page): event pipeline, service dependencies, component ownership
- [Lifecycle & Supervision](lifecycle.md): state machines, readiness signaling, required vs optional services, fatal exit
- [Per-Service Internals](service-details.md): bus routing, scheduler dispatch, database schema, state cache, web layer

## Event Pipeline

An event travels through four stages before reaching a handler.

[`WebsocketService`][hassette.core.websocket_service.WebsocketService] receives raw frames from Home Assistant over a persistent WebSocket connection. It forwards each event to [`EventStreamService`][hassette.core.event_stream_service.EventStreamService], which owns an anyio memory channel (an in-process bounded queue) that decouples reception from processing. [`BusService`][hassette.core.bus_service.BusService] reads from that channel and expands each event into a set of topic strings ordered by specificity — for example, a `state_changed` event for `light.office` produces `hass.event.state_changed.light.office`, `hass.event.state_changed.light.*`, and `hass.event.state_changed`. Handlers subscribed to any matching topic fire. [`CommandExecutor`][hassette.core.command_executor.CommandExecutor] invokes the matching handler and writes a telemetry record to SQLite.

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

`BusService` applies each `state_changed` event to the [`StateProxy`][hassette.core.state_proxy.StateProxy] cache before it spawns any listener for that event, so `self.states.*` holds at least that event's state when a handler runs. Events are dispatched one at a time, but handlers run as separate tasks, so a slow handler can see a later event's state. [Fan-out order](../bus/backpressure.md#fan-out-order-affects-which-listener-drops) covers the order listeners start in.

Outbound calls go through the per-app [Api][hassette.api.api.Api] handle, which delegates to shared framework services: single-entity reads use [`ApiResource`][hassette.core.api_resource.ApiResource] over REST, while service calls and bulk state reads use `WebsocketService` over WebSocket.

### Failure behavior

| Failure | Behavior |
|---|---|
| WS disconnect | `WebsocketService` reconnects in place with jittered backoff. An unreachable HA never fails the service. See [WebSocket Reconnection](../../operating/index.md#websocket-reconnection). |
| Auth failure | A rejected token gets 3 retries 60 s apart. The next rejection parks the connection in `ConnectionState.AUTH_FAILED`, and the process stays up. [`InvalidAuthError`][hassette.exceptions.InvalidAuthError] is a [`HassetteError`][hassette.exceptions.HassetteError], not a [`FatalError`][hassette.exceptions.FatalError]. See [Rejected access token](../../operating/index.md#rejected-access-token). |
| Handler timeout | Logged; invocation recorded as timed-out. |
| DB write failure | A retryable failure (`sqlite3.OperationalError` or `TimeoutError`) is retried up to 3 times, then the batch is dropped and counted. Non-retryable errors drop the batch immediately with an ERROR log. |

## Service Dependencies

### `depends_on` ClassVar

Services declare startup dependencies as a class-level `ClassVar`. The framework reads these declarations in `wire_services()` and computes a topological startup order.

```python
--8<-- "pages/core-concepts/snippets/index_depends_on.py"
```

`depends_on` scoping is intentional: only direct children of the [`Hassette`][hassette.core.core.Hassette] root participate. Per-app resources ([`Bus`][hassette.bus.bus.Bus], [`Scheduler`][hassette.scheduler.scheduler.Scheduler], `Api`, [`StateManager`][hassette.state_manager.state_manager.StateManager], `Integration`) are `Resource` instances managed by `AppHandler`, not `Service` subclasses. They initialize during app startup, after the service graph is fully ready, so they do not declare `depends_on`.

### Wave-Based Ordering

The dependency graph partitions into topological levels. `DatabaseService` starts first, as a wave of its own, so session tracking exists before any other service runs. All services in a wave start concurrently. The framework waits for every service in a wave to finish initializing and signal readiness before advancing. Shutdown runs in reverse wave order.

A `ValueError` with the full cycle path raises from `wire_services()` if the dependency graph contains a cycle.

### Framework Dependency Graph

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

    style dbwave fill:#f0f6ff,stroke:#6688cc
    style wave0 fill:#e8f0ff,stroke:#6688cc
    style wave1 fill:#dde8f8,stroke:#6688cc
    style wave2 fill:#d0e0f0,stroke:#6688cc
    style wave3 fill:#c4d8e8,stroke:#6688cc
    style wave4 fill:#b8d0e0,stroke:#6688cc
    style wave5 fill:#acc8d8,stroke:#6688cc
```

Shutdown proceeds in reverse wave order. [`WebApiService`][hassette.core.web_api_service.WebApiService] and `AppHandler` stop first. `WebsocketService` stops in the last wave of the stop stage. A separate foundation stage then stops `SessionManager`, [`DatabaseService`][hassette.core.database_service.DatabaseService], and finally `SyncExecutorService`. `StateProxy` and `RuntimeQueryService` deliberately leave `WebsocketService` and `AppHandler` out of `depends_on`; each handles that ordering itself.

## Component Ownership

Framework services are [Resource][hassette.resources.base.Resource] instances in a parent/child tree rooted at the `Hassette` instance. Two exceptions show as dashed edges below: `AppRegistry` is a plain in-memory registry, and app instances are tracked by `AppRegistry` rather than added as children. Apps receive five lightweight handles (`Bus`, `Scheduler`, `Api`, `StateManager`, `Integration`) that delegate to shared framework services.

```mermaid
graph TD
    accTitle: Component Ownership Tree
    accDescr: Parent-child resource hierarchy from Hassette root to per-app handles

    Hassette

    subgraph infra["Infrastructure Services"]
        EventStreamService
        DatabaseService
        CommandExecutor
        WebsocketService
    end

    subgraph core["Core Services"]
        BusService
        SchedulerService
        ApiResource
        StateProxy
        LoggingService
        IntegrationService
    end

    subgraph web["Web Layer"]
        WebApiService
        RuntimeQueryService
        TelemetryQueryService
    end

    subgraph apps["App Management"]
        AppHandler
        AppLifecycleService
        AppRegistry
    end

    Hassette --- infra
    Hassette --- core
    Hassette --- web
    Hassette --- apps

    AppHandler --> AppLifecycleService
    AppHandler -.-> AppRegistry

    subgraph perapp["Per-App Resources (0..N instances)"]
        App
        App --> Bus
        App --> Scheduler
        App --> Api
        App --> StateManager
        App --> Integration
    end

    AppLifecycleService -. manages .-> App

    style infra fill:#f0f8e8,stroke:#88aa66
    style core fill:#fff0e8,stroke:#cc8844
    style web fill:#f0f8e8,stroke:#88aa66
    style apps fill:#fff0e8,stroke:#cc8844
    style perapp fill:#f8f0ff,stroke:#8866cc
```

Per-app handles are thin wrappers around the shared services. When an app shuts down, its `Bus` removes listeners from `BusService` and its `Scheduler` removes jobs from [`SchedulerService`][hassette.core.scheduler_service.SchedulerService]. Each handle cleans up its own registrations. The shared services continue running for other apps.

## EventStreamService: Constructor-Time Dependency

`EventStreamService` has no `depends_on` because its streams are created synchronously in `__init__`, before the lifecycle begins. [Lifecycle & Supervision](lifecycle.md) defines the lifecycle and its startup order. The `Hassette` root registers `EventStreamService` before `BusService`, ensuring the receive stream exists when `BusService` is constructed. This ordering is structural, not declared through `depends_on`.
