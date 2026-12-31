---
paths:
  - "src/hassette/core/**"
  - "src/hassette/app/**"
  - "tests/unit/core/**"
  - "tests/integration/test_dashboard_without_ha.py"
  - "tests/integration/test_state_proxy.py"
  - "tests/system/test_startup*.py"
  - "tests/system/test_state_proxy.py"
---

# Core — Startup, Readiness, and Services

Resource lifecycle mechanics (shutdown outcomes, `_init_task`/`_shutdown_task`, module-level lifecycle functions) live in `.claude/rules/resource-lifecycle.md`.

## Service dependencies

`BusService` declares `depends_on: [DatabaseService, SyncExecutorService]`, and `SchedulerService` adds `BusService` to that list for its own `APP_LOAD_COMPLETED` listener — the database is guaranteed ready before any listener or job registration can occur. `AppBootstrapCoordinator` also declares `SyncExecutorService` in its `depends_on`, which transitively keeps it available to app instances by the time `AppHandler` bootstraps them. The dedicated sync-handler executor outlives every component that submits sync work (Bus, Scheduler, and the App lifecycle hooks), so it is torn down only after them at shutdown.

`SyncExecutorService` (`sync_executor_service.py`) is a thin lifecycle wrapper around `SyncExecutor` (`sync_executor.py`), a plain capability class — no `Resource`/`Service` base — that owns the thread pool and is constructed in `Hassette.__init__()` before the Resource lifecycle starts, so every `TaskBucket` holds a `SyncExecutor` reference from birth. The reference is not a working pool: the pool exists only after `SyncExecutorService.on_initialize()` (see `SyncExecutor.submit()`), so don't assume sync execution works before that service has initialized.

**LoggingService** (`logging_service.py`) — a Resource with `depends_on=[DatabaseService]` that upgrades logging from synchronous (console-only) to asynchronous (console + capture + persistence) during `on_initialize()`. Owns the QueueListener, LogCaptureHandler, and LogPersistenceHandler. The async pipeline starts unconditionally; persistence degrades gracefully on failure.

## WebSocket readiness vs. lifecycle readiness

`WebsocketService` marks itself lifecycle-ready unconditionally in `on_initialize()`, before `serve()` ever attempts a connection, and stays ready until shutdown — lifecycle readiness ("the service is running") is intentionally decoupled from HA connection status. The connection's status reaches the Diagnostics view only as the ready reason (`ready_phase`), replaced on each status change by `report_connection_status()`.

`ConnectionState.CONNECTED` (exposed via `is_connected`) has exactly one meaning — "external readiness": authentication succeeded, the receive loop is running, Home Assistant confirmed the HA event subscription, and HA's core state is `RUNNING` (`wait_for_core_running()`; events received before that are dropped, not dispatched). While the gate waits on a core state short of `RUNNING`, the connection is in `ConnectionState.WAITING_FOR_CORE`; a core already `RUNNING` on the first read goes straight from `CONNECTING` to `CONNECTED`. `set_connection_state()` is the only writer of the connection state under `src/` after `__init__` (the test harness's `mark_websocket_service_connected()` goes through it too), and `WS_VALID_TRANSITIONS` is the edge table. `serve()` is the connection's only retry loop and never lets an HA-side failure escape (an escape would be a required-service failure report that ends the process); classification and pacing live in `websocket/reconnect.py`, and a rejected token parks the service in `ConnectionState.AUTH_FAILED` (after the retries `AUTH_RETRIES`/`AUTH_RETRY_SECONDS` in `websocket/reconnect.py` allow) until a process restart. A `homeassistant_started` event the RUNNING gate catches is held and dispatched to the bus once the connection is CONNECTED. `WebsocketService`'s own send gate (`_send_ready_event`, behind `send_json()`/`send_and_wait()`) is auth-level: it opens after auth with the receive loop running, before the subscription confirms, so setup traffic like `subscribe_events` can flow. That gate does not imply external readiness, and the service does not enforce it on sends — callers that must not send before CONNECTED check `is_connected` themselves, as `Api.ws_send_json()`/`Api.ws_send_and_wait()` do.

Each transition into external readiness gets a monotonically increasing connection generation (`get_connected_generation()` / `wait_connected_generation()`); a disconnect invalidates that generation without decrementing or reusing it, so `StateProxy` can reject synchronization work that belongs to a superseded connection.

Because `WebsocketService`'s lifecycle readiness never implies HA connectivity, `ApiResource.depends_on` is empty and `StateProxy.depends_on` is `[ApiResource, SchedulerService]` — neither lists `WebsocketService`.

`RuntimeQueryService.get_system_status()` reads `ws.is_connected` (current), `has_ever_connected` (latch, never reverts), and `AppBootstrapCoordinator.is_released()` (`bootstrap_released`) to report "starting" (never connected), "ok" (currently connected AND bootstrap released), or "degraded" for every other case that has connected at least once — including a live connection where bootstrap hasn't released yet.

## App bootstrap gate

`AppBootstrapCoordinator` (`app_lifecycle/bootstrap_coordinator.py`) is the single authoritative decision point for "may apps start?" It is a `Resource`, not a `Service` — no serve loop, no failure routing, no continuous enforcement. Its `depends_on` is the complete app-facing prerequisite set: `[ApiResource, BusService, SchedulerService, StateProxy, SyncExecutorService, IntegrationService]`. `IntegrationService` is there so every stored entity declaration is loaded from `hassette-state.db` before any instance can commit its own.

Once that dependency wait completes it marks its own Resource readiness — so the finite startup wave finishes even without Home Assistant — then waits in background work for `StateProxy.wait_initial_state_capability()`. Only when that capability resolves does it open a separate, process-latched release (`wait_released()` / `is_released()`). That latch, not Resource readiness, means "apps may initialize code": it opens once, never re-closes on a later disconnect, and framework shutdown cancels any outstanding wait so teardown is never delayed by a Home Assistant that never connects.

`AppHandler.depends_on` is `[AppBootstrapCoordinator]` only. `AppHandler` is a required `Service` that marks ready in `after_initialize()`, so no startup wave waits on Home Assistant. Its `serve()` runs app passes (below) from the start. The first pass after the latch opens is the bootstrap pass, and if it raises, the serve task fails and ends the process.

## App passes

A **pass** (`app_lifecycle/change_reconciler.py`) is the only thing that starts, stops or reloads an app outside process exit. It works out which instances should run and on what inputs, compares that with what the registry tracks, then stops, swaps changed code and starts whatever differs. Design: `design/specs/190-app-desired-state-reconcile/design.md`.

- **One pass at a time, run only by `AppHandler`'s serve task.** A pass ends when every app it started has finished starting or failed, so nothing acts on a half-started app and no per-app lock exists. Public `start_app`/`stop_app`/`reload_app` and the per-instance forms queue a request and wait; nothing is refused for being busy.
- **Order inside a pass:** every stop finishes, then the code swap, then the first start. An old instance must not import new code while it shuts down.
- **A pass is repeatable.** Each tracked instance keeps the inputs it was built from (`InstanceInputs`), so a missed or refused change is found by the next pass. Don't add a queue of changes or a config diff. Environment and `.env` values are kept apart from those inputs, in `InstanceEntry.env_values`, and only a pass that refreshes compares them.
- **The hand reloads are passes too.** Reload changed (`reload_changed()`) is the refresh a file change causes, with the results returned. Reload all (`reload_all()`) also swaps every app file, changed or not, which puts every tracked instance out of date. When both wait, one pass serves them. An invalid config fails the request and leaves the apps alone.
- **Hand starts and stops are stored** in `AppRegistry.intents` (`desired_state.py`), and `should_run()` is the one place that weighs the `--app` filter, those records and config.
- **A refresh replaces the changed files and everything that imports them** (`CodeGeneration` in `src/hassette/app/loader.py`, import graph in `src/hassette/app/import_graph.py`). The affected set is worked out once, before the stops, and both the plan and `swap()` use it. It is always closed over importers, so each file has its own version number and an app's own file answers for all of its code. Only `swap()` evicts app modules, and every app file is read before anything imports it. An app root that is no longer current (the config dropped it, or a link moved) reads as deleted, and the next `swap()` takes it off the import paths, so nothing finds its files ahead of the new root's.
- **Two records of the disk.** `files` is what each file was loaded from; `applied` is what the last refresh acted on. A refresh compares with both, because any start or reload moves `files` on for files that aren't loaded and would otherwise hide a fix. Only a refresh whose swap succeeded moves `applied`, and to what it read before the stops.
- **Before release** passes run but start nothing: a refresh installs the config, a stop is recorded, and start and reload raise `AppBootstrapNotReleasedError` (HTTP 409).
- **A lifecycle hook can't request an action** (`core/hook_runs.py`): the pass that would serve it is waiting for the hook, so the request raises `AppActionFromHookError`. The marker is inherited by tasks, and `CommandExecutor.execute` clears it so a handler or job that a hook set off may ask. A new path that runs, outside the executor, callbacks a hook set off and no pass waits for must clear it too. Any new path that awaits a pass needs the same check.

## StateProxy initial-state capability

`StateProxy`'s Resource readiness means only "the synchronization coordinator is wired," not that Home Assistant data is usable. A separate `has_initial_state_capability()` / `wait_initial_state_capability()` pair resolves only after the current externally-ready generation's initial snapshot has loaded, its Resource-lifetime state-change listener has journaled any events observed concurrently, and one generation-fenced commit has applied both.

A failed or never-attempted initial snapshot never opens this capability, so app bootstrap stays blocked indefinitely while `StateProxy` keeps retrying (through the next scheduled poll, or one coalesced generation-scoped retry timer when no poll job is installed, as under the test harness's `HarnessStateProxy`). This is deliberate: the framework does not permit degraded app bootstrap against an unavailable state cache.

Once initial capability has been reached, a later disconnect marks the cache `STALE` rather than `UNAVAILABLE` (see `StateCacheFreshness`), preserving stale reads for running apps without re-blocking the coordinator — a lost connection after bootstrap never stops or suspends running apps.

## Dashboard without Home Assistant

The dashboard and app bootstrap do not share one readiness signal. When Home Assistant is unreachable at startup, `WebApiService` still reaches ready and serves — `RuntimeQueryService.depends_on` excludes `AppHandler`, so registry metadata (manifests, the `--app` filter) stays queryable and `get_system_status()` reports `app_count=0` — while `AppHandler.serve()` keeps every app instance unbootstrapped until HA reaches external readiness and an initial snapshot commits. Health stays `starting` the whole time HA has never connected; there is no dedicated "apps pending" status.

## Process model

Exactly one live `Hassette()` instance per process at a time. Constructing a new instance after an earlier one finished is routine (the test suite does it constantly via `HassetteHarness`); two instances initializing or running concurrently is unsupported. Process-global state relies on this — `enable_basic_logging()`'s extra-logger snapshot/restore (`src/hassette/logging_setup.py`) and `block_io_guard.py`'s patch-tracking globals both assume single-writer access. Don't add concurrency guards (locks, owner-id checks) to such state without a specific driving need; the assumption is a deliberate non-goal.
