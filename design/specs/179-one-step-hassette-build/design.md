# Design: Build `Hassette` in one step, and have the test harness build a real one

**Date:** 2026-12-19
**Status:** ratified
**Mode:** sketch
**Issues:** #4881, #2715
**Parent:** design/specs/177-resource-construction-model/design.md
**Prior art:** design/research/2026-12-18-resource-construction-peers/research.md, design/research/2026-12-18-root-build-boundary/research.md

## Summary

This picks up item 3 of the parent ledger, which implements the parent's D1, D2 and D6. Items 1 (#4875, removal callbacks on each listener and job) and 2 (#4880, call-time service reads, spec 178) have landed, so building a `Bus` or `Scheduler` writes nothing to shared services, and building the tree allocates no event streams.

Today `Hassette.__init__` (`src/hassette/core/core.py`) sets up basic logging and declares about 25 service slots as `None`. `Hassette.wire_services()` logs the startup banner, sets the two context globals, runs `run_startup_tasks`, builds every service with `add_child`, and validates the child graph. `server.create_core()` (`src/hassette/server.py`) is the only production caller. `HassetteAccessorsMixin` (`src/hassette/core/hassette_accessors.py`) guards every service accessor with `service_not_wired_error`. `HassetteHarness` (`src/hassette/testing/_harness.py`) builds a bare `HarnessHassette` in its own `__init__`, sets the instance global there unless `skip_global_set`, and writes about 22 private slots from per-component starters ordered by its own graph (`src/hassette/testing/_harness_graph.py`). `_install_default_mocks` fills the HA transport, `Api` and `send_event` with bare mocks.

The change:
- `Hassette.__init__(config, *, clock=None, stream_handler=None)` builds the whole service tree and validates it: duplicate child types, the `depends_on` graph, init waves, and `validate_registries`. It writes no context globals, installs no logging handlers, and runs no startup tasks. Each resource still sets its own logger's level and identity, which is process-global by logger name. Nested roots (a harness inside a harness) share those loggers, so the inner root's levels persist after it stops; that is accepted (re-challenge Finding 11), since restoring them would mean per-logger save and restore in every resource, for log noise only. `wire_services()` and its "must be called first" guard in `run_forever()` are removed; `run_forever()` instead checks that the instance slot names this root (D5). Every service slot is non-optional. `service_not_wired_error` and every not-wired guard are deleted, and so is `should_skip_dependency_check` (production always returned `False`). The two private `_runtime_query_service` reads (`src/hassette/core/integration_service.py`, `src/hassette/core/app_lifecycle_instances.py`) become public `runtime_query_service` reads with no `None` check.
- `create_core` becomes a context manager in `src/hassette/server.py`. On enter, in this order:
  1. the config checks (`require_token`, `ensure_directories`);
  2. basic logging, whose handler goes to the constructor;
  3. the startup banner;
  4. the second-instance guard;
  5. the startup tasks run, with no root current (nothing they run reads a global: manifest validation parses no `AppConfig`, and the precheck only imports app modules);
  6. the root is constructed;
  7. the instance slot is set.

  On exit, the instance slot is restored to its previous value, including when a step above raised. `run()` runs `serve()` and `exit_after_run` inside the `with`, so the exit check still sees the globals, as it does today. The inner globals layer lives in `src/hassette/context.py`. It takes the build step as a callable, so it runs what the caller passes (startup tasks, then construction, for `create_core`; construction alone for the harness), sets the instance slot to the result, and restores the previous value on exit. The slot is a plain module-level value, not a ContextVar, and there is no config slot: config is read off the instance (D5).
- `Hassette` gains protected factory methods, one per service the harness replaces (parent D6's list). `HarnessHassette` (`src/hassette/testing/_harness_resources.py`) overrides them and returns `Resource`-subclass doubles. The doubles live next to the existing harness resources.
- `HassetteHarness` builds the root when it starts (D1) and starts the whole tree in production's own startup waves, and stops it through production's shutdown (D2). Doubles replace only the services that touch the outside world: the websocket (reporting a connection, so the bootstrap gate and `StateProxy`'s initial sync proceed), `ApiResource` (offline unless `with_api_mock()` asks for the real one against the local test server), the database, the web API service (no port bound), and the file and web-UI watchers (unless `with_file_watcher()` asks for the real one). `LoggingService` gets `stream_handler=None`. The remaining `with_*` builders only swap a double for the real service; the per-service start builders go. Its own graph module, its starters, `_install_default_mocks`, and the `should_skip_dependency_check` and `wait_for_ready` overrides are deleted. `report_service_failure` stays. One command-executor double serves the bus and the scheduler (D3). Loop binding is shared with `run_forever()`, and the loop hooks know no root: they admit only tasks whose context names a bucket, and are installed once per loop and never restored (D4).
- Production `depends_on` gains the one start dependency that goes undeclared today (D2): `CommandExecutor` on `BusService` and `SchedulerService`. D2 states the rule for when a read earns an edge. `CommandExecutor` also moves into the foundation shutdown stage (D2), ahead of the session finalize, which is what makes it stop after its submitters. The flush cap added to `FOUNDATION_SHUTDOWN_BUDGET_SECONDS` is a Build call, recorded with its value under the calls below.
- Shared test fixtures (`tests/support/`, `tests/integration/state_proxy_helpers.py`) and test files stop writing private slots. The about 57 test references to `wire_services()` go.
- Migration notes and the core review-questions file (`src/hassette/core/REVIEW.md`, which describes the `wire_services()` build order) are updated. Every other `wire_services` reference under `src/` goes too: the two user-facing messages in `src/hassette/conversion/validation.py` (which should name `Hassette(...)`/`create_core`) and the docstrings in `src/hassette/config/config.py`, `src/hassette/core/runtime_query_service.py`, `src/hassette/core/hassette_accessors.py`, `src/hassette/exceptions/registration.py` and `src/hassette/core/startup_tasks.py`. The done check is that `rg wire_services src/ .claude/` returns nothing. The migration notes include a `mock_executor` entry: its new type, that the bus and the scheduler share it (so `execute` counts include `InvokeHandler` commands), and that it has no object-level `reset_mock` (D3). No docs-site page mentions `HassetteHarness`, `wire_services` or `create_core`, so docs-site work is the migration notes. Docstrings change with the code.

Out of scope: `App`'s substitute classes for its children (parent item 4, #4882), including `AppTestHarness`'s `api_factory=RecordingApi` and its direct `children.append(app)`.

Homes for new state and behavior:
- Building the tree and the factory methods: `Hassette` in `src/hassette/core/core.py`.
- The inner globals layer, and the slot check `run_forever()` calls: `src/hassette/context.py`.
- The executor's foundation-stage placement and flush cap: `_foundation_services()`/`_run_foundation_stage()` in `src/hassette/core/core.py` and `FOUNDATION_SHUTDOWN_BUDGET_SECONDS` in `src/hassette/config/models.py`.
- The build context manager: `create_core` in `src/hassette/server.py`.
- The doubles and the offline-write error: `HarnessHassette` and its double classes in `src/hassette/testing/_harness_resources.py`.
- Full start through production's waves, and the double swaps: `HassetteHarness` in `src/hassette/testing/_harness.py`.
- Loop binding: a method on `Hassette`. The root-agnostic hooks: `make_task_factory` and `make_exception_handler` in `src/hassette/task_bucket/task_bucket.py` (D4).

## Posture

- **Failure handling:** fail loudly. A write on the offline `ApiResource` double raises a named error, a service doing real outside I/O under the harness fails the test, and nothing gets guarded around either.
- **Compatibility:** clean break (pre-v1). The PR has a `!` title, a `BREAKING CHANGE:` footer and migration notes, with no shims. It breaks direct `Hassette` construction, `wire_services()` and `hassette.testing`. The user explicitly prefers churn and a rewrite over keeping today's shapes and fighting to make them work. Where an option preserves a harness or test shape at the cost of fit, it loses on that preference.
- **Scope:** parent item 3 only (parent D1, D2, D6). Parent item 4 stays in #4882.
- **Rollout:** ship outright.
- **Hardening:** project defaults.
- **Altitude:** `build`. One session builds it, and the code it cites is current.

## Decisions

### D1: When does `HassetteHarness` build its root? (supersedes part of parent D6)

**Situation:** `HassetteHarness.__init__` builds `HarnessHassette` immediately. Callers then chain `with_*` builders and start the harness (`tests/support/fixtures.py`, `AppTestHarness._setup` in `src/hassette/testing/app_harness.py`). Parent D6 has the constructor call factory methods that `HarnessHassette` overrides, and those overrides may use only "state `HarnessHassette` sets before calling the base constructor". But the builders haven't run yet when the root is built. So the `ApiResource` override can't know whether `with_api_mock()` will ask for a real `ApiResource` against the local test server or for the offline double that returns empty state lists. The root also sets the instance global in `__init__` (unless `skip_global_set`), which leaks when a harness is built but never started. `AppTestHarness` passes `skip_global_set=True` and sets the global itself with `context.use()`. It also sets `harness.hassette.failure_sink` before `start()`. `_setup_loop_emulation` swaps in a fresh `TaskBucket` on every start, so a module-scoped harness that's restarted gets a new bucket.

**Deciding factor:** the overrides know the requested components when the tree is built, with the fewest harness-only modes.

**Options:**
- **A:** Build the root in `start()`. `HarnessHassette` takes the requested double swaps (and the mock server's URL) as constructor arguments and stores them before calling the base constructor. `start()` enters the inner globals layer around construction, and `stop()` exits it. `harness.hassette` raises a named error before `start()`. `skip_global_set` is removed, and so is `AppTestHarness`'s own `context.use()`, since the globals layer restores the previous values on exit (D5). A failure sink becomes a `HassetteHarness` constructor argument that is applied to the root when it's built, rather than a write to `harness.hassette.failure_sink` before start.
- **B:** Keep building the root in `__init__`. The `ApiResource` double always exists and reads a mode flag in its `on_initialize`, which `with_api_mock()`'s start path sets: real HTTP against the test server, or offline answers.
- **C:** The builders become constructor arguments (`HassetteHarness(config, components={...})`), and the fluent `with_*` chain goes.

| | A | B | C |
|---|---|---|---|
| Overrides see the requested components | Yes | No; one double carries two modes | Yes |
| Globals set only between start and stop | Yes | No (set at `__init__`) | No (set at `__init__`) |
| `harness.hassette` usable before start | No (named error) | Yes | Yes |
| `with_*` chain kept | Yes | Yes | No |
| `skip_global_set` and `AppTestHarness`'s own `use()` removed | Yes | No | Partly |
| Fresh root (and bucket) per start | Yes | No | No |
| What peers do | HA's `hass` fixture builds the root inside the async fixture, at start (`async_test_home_assistant`) | faust: settable test-mode properties | pytest-HA: fixture parameters choose components |

**Recommendation:** A, because the factory overrides then get the information they need through their constructor arguments. That is the mechanism parent D6 named, and the globals and the bucket's lifetime then line up with start and stop. It matches HA, whose test root is built inside the async fixture. B keeps one double that pretends to be two things. C breaks every harness call site for no gain over A.
**Pick B instead if** tests or users need to configure `harness.hassette` (beyond the failure sink) before starting it. **Pick C instead if** you'd rather replace the fluent builders with one declarative constructor.
**Reversibility:** easy (inside `hassette.testing`, which this change already breaks)
**Ratified:** Chose A (build the root in `start()`, with the component set and mock-server URL as `HarnessHassette` constructor arguments, globals entered at start and exited at stop, `skip_global_set` removed, and the failure sink as a harness constructor argument) over B and C. The factory overrides learn the requested components through their constructor arguments (since re-challenge Finding 4 and D2's S, the requested swaps of a double for a real service), and the globals and bucket share one lifetime from start to stop. The cost: `harness.hassette` is unusable before `start()`, and, accepted as a known limitation at the sketch challenge (Finding 8), a reference to `harness.hassette` captured before a stop and restart (a saved root, `EventCapture.install`, a monkeypatch) still points at the old root afterward.

### D2: How does the harness treat services a test didn't ask for? (supersedes part of parent D6)

**Situation:** Parent D6 says reading a service "outside every started closure" raises an error that names the service and the `with_*` builder that starts it. Several call-time reads have no `depends_on` edge, so their service isn't in any closure:
- `StateProxy` reads `websocket_service` (generation checks). Per `.claude/rules/core-startup.md`, `WebsocketService` is deliberately absent from its `depends_on`.
- `BusService` and `SchedulerService` read the command executor, which is a constructor argument, not a `depends_on` edge.
- `IntegrationService` and `AppLifecycleInstances` read `runtime_query_service` to publish to `/ws` clients. Under `AppTestHarness` it isn't wired today, which is why those reads use the private slot.
- `try_session_id` reads `session_manager`.

Under parent D6's selective start and that rule, app tests would fail on their first status publish, and `StateProxy` would fail on its first generation check. Today the harness hides all of this by installing bare mocks for the websocket, `ApiResource`, `Api` and `send_event` whenever no real component was requested.

**Deciding factor:** no service a test can forget and no harness bookkeeping of which services run, with production's `depends_on` declaring the real start needs and no more.

The three gaps differ. `BusService` and `SchedulerService` submit every command to the executor and register through it, so that is a real start-and-stop dependency. It's undeclared only because it arrives as a constructor argument, which puts the executor in the same startup wave as both services (all three depend only on `DatabaseService`), so today all three also shut down concurrently. `StateProxy` registers observers on the websocket service in `on_initialize` and reads its generation. That needs only the object: the observer lists are created in `WebsocketService.__init__`, and the service's `on_initialize` only marks it ready, which guarantees nothing about a connection. One-step construction already guarantees the object, and the race check in `StateProxy._bootstrap_initial_sync` covers a websocket that connects first. The `RuntimeQueryService` reads are an optional publish ("tell `/ws` clients if any are listening"), not a startup dependency. An edge there would make app bootstrap wait on the web-facing service.

**Options:**
- **A:** The error covers only services that a `with_*` builder starts, read while that builder wasn't requested (its message names the builder). The harness doubles that no builder selects start with every harness: the command executor (D3), the websocket service, the offline `ApiResource` and the database service. Every other service (`RuntimeQueryService`, `SessionManager`, `TelemetryQueryService`, `LoggingService`, `WebApiService`, the file and web-UI watchers when not requested) is built and readable but never started, the way a production root is between construction and `run_forever()`. `RuntimeQueryService.publish_*` on a never-started service with no clients puts to zero queues. `send_event` without the bus drops (spec 178 D2), so the `send_event` mock goes. Production `depends_on` is unchanged.
- **A+edges:** A, plus a stated rule: a service declares an edge only when it needs the other service started before its own start, or running until its own stop (for a foundation-stage service such as the executor, the foundation stage already provides the second). Needing the object is never a reason, because one-step construction guarantees every object exists. Under that rule, production declares `CommandExecutor` in `BusService.depends_on` and `SchedulerService.depends_on`, because they submit commands only the executor's running write loop persists, and it must keep running until they stop. The executor then starts before both and stops after them, and their startup wave shifts by one level. `StateProxy` gets no `WebsocketService` edge, and neither do `ApiResource` (`ws_conn`) or `RuntimeQueryService` (status reads and the optional publish). `try_state_proxy` and `try_database_service` are deleted, along with the `None` branches that read them (`bus_service.py` dispatch and fan-out, `entity_data.py`, `bus/bus.py`, `listener_miss_recorder.py`). Production reads the plain accessors, so under the harness an unrequested `StateProxy` read raises this error into the failure sink, and tests that send state events request `with_state_proxy()`. The "Never raises" comment in `BusService` and the scheduler's "absorbs every state-read failure" comment are corrected. `try_session_id` stays, because "no session yet" also happens in production. The offline `ApiResource` double answers reads with empty results, and any write on it (`call_service`, `set_state`, `fire_event` and the rest) raises a named error that names `with_api_mock()`. Under `AppTestHarness` that makes it a tripwire: a framework service that writes to HA through the root `Api` fails the test instead of being swallowed.
- **B:** Every read outside a started closure raises. Add the edges from A+edges, plus a nullable `try_runtime_query_service` accessor for the two publish reads.
- **C:** No error. Every built service is readable, and a test that forgot a builder fails in whatever way the unstarted service fails.
- **S:** Remove the reason for the error: the harness starts the whole tree in production's waves, and doubles replace only the services that do outside I/O (the Summary's harness bullet lists them). No service is ever unstarted, so there is no "not started" error, no builder-to-service map, and no unstarted tier. These production changes from A+edges carry over, and nothing else of it: the edge rule and the `CommandExecutor` edges on `BusService` and `SchedulerService`; `StateProxy`, `ApiResource` and `RuntimeQueryService` getting no websocket or runtime-query edges; `try_state_proxy` and `try_database_service` deleted with their `None` branches (`bus_service.py` dispatch and fan-out, `entity_data.py`, `bus/bus.py`, `listener_miss_recorder.py`), with the "Never raises" and "absorbs every state-read failure" comments corrected; `try_session_id` kept; and the offline `ApiResource` double answering reads with empty results while any write raises an error naming `with_api_mock()`. A+edges' "not started" error and its `with_state_proxy()` requirement do not carry over: `StateProxy` always starts. The surviving `with_*` builders are exactly the double swaps: `with_api_mock()` and `with_file_watcher()` (plus `with_state_registry()`, which seeds data rather than starting a service); `with_bus`, `with_scheduler`, `with_state_proxy`, `with_sync_executor`, `with_integration` and `with_app_handler` are deleted. A new production service just starts with the rest; if it does outside I/O, tests fail on it, which is the signal to give it a double.

| | A | A+edges | B | C | S |
|---|---|---|---|---|---|
| Forgotten builder fails with a named error | Yes | Yes | Yes | No | Nothing to forget: every service starts |
| Harness tier bookkeeping (builder map, unstarted list, completeness test) | Needed | Needed | Needed | Builder map only | None |
| Production `depends_on` declares every start/stop need | No (executor implicit) | Yes | Yes | No | Yes |
| Executor stops after the services that submit to it | No (same wave) | Yes | Yes | No | Yes, through the foundation stage (re-challenge Finding 10), and the harness exercises it |
| Production code shaped for the harness | None | None | A nullable accessor | None | None |
| Startup wave order changes | No | Yes, by one level | Yes | No | Yes, by one level |
| Narrow tests (bus only) see other services react | No | No | No | No | Yes |
| Suite time | About today's | About today's | About today's | About today's | Higher: every harness start runs the whole tree (measured in Build) |
| What peers do | HA: every core service real and started in its test root | NetDaemon: order from declared dependencies | none known | HA (no guard) | HA's test `hass` and pytest-homeassistant-custom-component start every core service |

**Recommendation:** S. Every other option keeps selective start, and selective start is what needs the error, the builder map, the unstarted tier and a drift test to keep them true. Starting the whole tree removes all four and runs production's start and stop order, as HA's test root does. A+edges' production changes (the executor edges and the deleted `try_*` accessors) hold under S unchanged. A+edges was the recommendation before the re-challenge: of the selective-start options, it is the one whose production `depends_on` matches the real dependencies.
**Pick A instead if** you want this PR's production diff limited to construction. **Pick B instead if** you want "outside a started closure" to mean exactly that. **Pick C instead if** the error isn't worth the harness code. **Pick S instead if** you'd rather remove selective start, and with it the error and every harness tier, at the cost of suite time.
**Reversibility:** easy (each edge is one list entry, and the error lives in `hassette.testing`)
**Ratified:** Chose S (the harness starts the whole tree in production's waves with only outside-I/O services doubled, so there is no "not started" error, plus A+edges' production changes: `CommandExecutor` declared in `BusService`'s and `SchedulerService`'s `depends_on` under the rule that an edge is declared only for a start or stop need, never for needing the object; `try_state_proxy` and `try_database_service` and their `None` branches deleted; and writes on the offline `ApiResource` double raising an error naming `with_api_mock()`) over A, A+edges, B and C. A+edges was ratified first; the sketch challenge (Findings 2, 6 and 7) added the deletions, the write error and the edge rule, and the re-challenge (Finding 4) showed that selective start is what makes the harness carry a builder map, an unstarted tier and a drift test, so S removes selective start instead of mapping it. The cost: every harness start runs the whole tree (suite time measured in Build), narrow tests see the other services react, the harness needs doubles for the web API service and the two watchers, the websocket double must report a connection, the bus and scheduler services' startup wave shifts by one level, and the executor stops after them. The re-challenge (Finding 10) also moved `CommandExecutor` into the foundation shutdown stage (`_foundation_services()` and `_run_foundation_stage()` in `src/hassette/core/core.py`), first in its order: executor flush, then session finalize (so the drop counters it records are read after the last flush), then the database drain, then the sync-executor join. It sets `shutdown_hook_timeout_applies = False`, and `FOUNDATION_SHUTDOWN_BUDGET_SECONDS` (`src/hassette/config/models.py`) gains a flush cap. This was chosen over accepting that a stop stage which walks away force-terminates the executor before its flush, so the records explaining a hung bus or scheduler are written, accepting that the stop stage's share of the total shutdown timeout shrinks by the flush cap. The executor now stops after its submitters because they are all in the stop stage; its `depends_on` edges stay for the start need, since the bus and scheduler register through a running executor.

### D3: One command-executor double for the bus and the scheduler, or one each? (refines parent D6's list)

**Situation:** Production builds one `CommandExecutor` and passes it to both `BusService` and `SchedulerService`. The harness builds two separate `AsyncMock(spec=CommandExecutor)` stubs. The bus stub dispatches `InvokeHandler` and the scheduler stub dispatches `ExecuteJob`, each through `harness_dispatch`. `harness.mock_executor` returns the scheduler's stub. 16 test sites use it to replace `execute.side_effect`, reset it, or assert `mark_job_removed` and `clear_stale_job_timing` calls (`tests/integration/test_scheduler.py`, `test_scheduler_mode_overlap.py`, `test_scheduler_stale_job_timing.py`, `test_scheduler_owner_teardown.py`). Parent D6 lists "the bus and scheduler executors, the command executor" among the replaced services. Each override must return a `Resource` subclass.

**Deciding factor:** the harness's tree matches production's.

**Options:**
- **A:** One double, built by the `CommandExecutor` factory method: a `CommandExecutor` subclass whose async methods the services call are `AsyncMock` attributes built from the `CommandExecutor` spec, so sync members (`get_drop_counters`, `record_blocking_event`, `bind_execution_context`) stay sync, as `make_stub_executor`'s `AsyncMock(spec=...)` keeps them today. Its `execute` dispatches both command types by `isinstance`. Both services receive it exactly as production passes the real one. `mock_executor` returns it, so it also sees the bus's `InvokeHandler` commands.
- **B:** Two doubles. The `BusService` and `SchedulerService` factory methods each construct their service with their own executor double, ignoring the executor argument. A third double fills the `command_executor` slot for everything else.

| | A | B |
|---|---|---|
| Tree matches production | Yes | No (three executors) |
| Factory methods | One (command executor) | Three (bus service, scheduler service, command executor) |
| `mock_executor` assertions see only scheduler commands | No; tests filter by command type | Yes |
| Overrides ignore an argument the base receives | No | Yes |
| Fits D2's executor edge | Yes (one node) | Awkward (the edge points at a node the services don't use) |
| What peers do | faust: one `_new_consumer()` override per role | none known |

**Recommendation:** A, because the harness then runs production's wiring, which is parent D6's "tests exercise real wiring". The cost is a few `mock_executor` tests that may need to filter by command type, and the churn preference accepts that. B keeps today's separation by building a tree production never has.
**Pick B instead if** scheduler tests asserting on exact `execute` call counts must stay unchanged.
**Reversibility:** easy
**Ratified:** Chose A (one `CommandExecutor`-subclass double, built by the command-executor factory method, shared by both services, its `execute` dispatching both command types, and returned by `mock_executor`) over B, so the harness's tree matches production's one-executor wiring, accepting that `mock_executor` also sees the bus's commands and some scheduler tests filter by command type. Re-confirmed after the sketch challenge (Finding 13) specified that the double's async methods are mocked from the `CommandExecutor` spec, so its sync members stay sync.

### D4: Does the harness keep writing the root's loop attributes?

**Situation:** Besides service slots, `HassetteHarness._setup_loop_emulation` writes `hassette._loop`, `hassette._loop_thread_id` and `hassette.task_bucket`, and installs the task factory and exception handler. `_restore_context_and_loop` undoes them. `run_forever()` does the same binding inline at its start, and `_shutdown_body` restores the previous hooks. The parent's Done-when says the harness "writes no private slots", in the context of service slots. Under D1's A, the harness gets a fresh root per start, so swapping the bucket is unnecessary.

**Deciding factor:** one loop-binding path shared by production and the harness, at a small cost.

**Options:**
- **A:** Extract the binding into a `Hassette` method (bind to the running loop: loop, thread id, task factory, exception handler) and a matching restore. `run_forever()` and the harness both call them. The harness writes no private attributes at all.
- **B:** Leave the loop emulation as it is. Read "no private slots" as service slots only.
- **C:** Remove the reason for restoring. The task factory and exception handler resolve their bucket and owner at call time (`CURRENT_BUCKET`, falling back to the bucket of the root in D5's instance slot, or a plain untracked task when no root is current). They are installed once per loop, chained to the handler that was there before, and never removed. `_shutdown_body`'s restore, the harness's restore and the module fixture's read of the previous task factory are deleted. The shared binding left on `Hassette` records the loop and thread id and installs the hooks if they aren't there yet. With no current root, the factory makes a plain task and the handler defers to the previous handler, or to asyncio's default.
- **D:** Remove the hooks' need for a root. The root-fallback admission (`global_bucket.add(task, fallback=True)`) is the only reason the hooks name a root; every other path finds its owner from the task (lifecycle hooks run inside `use_task_bucket`, `spawn()` sets the bucket in context, `owning_bucket` reads the admitting bucket). So the factory admits a task only when its context names a bucket (`CURRENT_BUCKET`), and builds every other task through the factory installed before it, or as a plain `asyncio.Task`. The handler reports a failure only for a task with an owning bucket (the admitting one, or the one in its context), to that bucket's root, and hands everything else to the previous handler or asyncio's default. Both hooks take no root argument, carry a marker so a loop that already has them isn't wrapped twice, and are never removed, since they reference no root. Deleted: `TaskBucket.add`'s `fallback` parameter, `stopped_fallback_task_factory` (`tests/support/task_buckets.py`) and the tests that use it as a stray-task detector, the module fixture's factory workaround (`_start_module_harness` in `tests/support/fixtures.py`), `_previous_task_factory`/`_previous_exception_handler` and `_shutdown_body`'s restore. The shared `Hassette` binding method records the loop and thread id and installs the hooks if the marker is absent.

| | A | B | C | D |
|---|---|---|---|---|
| Harness private writes left | None | Four (loop, thread id, bucket, and the restores) | None | None |
| Loop binding in one place | Yes | No (two copies) | Yes | Yes |
| Restore code left | Shared, needs compare-and-restore for interleaved roots | Two copies | None | None |
| Interleaved or nested roots on one loop | Safe only with compare-and-restore | Harness copy safe | Unsafe: the slot's lifetime differs from the root's (re-challenge Findings 3, 7, 8) | Safe: the hooks name no root |
| Tasks created after a root's shutdown | Plain (restored) | Plain (restored) | Routed into the stopped root's bucket with a late-arrival WARNING until the globals layer exits | Plain unless their context names a bucket |
| An embedder's loop after the root stops | Restored | Restored | Its task factory is lost | Its task factory is chained and still called |
| A no-context task's unretrieved failure | Root's failure channel | Root's failure channel | Root's failure channel | asyncio's log (or the previous handler); not in telemetry |
| Production change | One extracted method pair | None | Hooks read at call time; no restore | Fallback admission deleted; hooks take no root; no restore |
| What peers do | HA binds the loop in the root's constructor | none known | HA's runner sets its exception handler once and never restores it | HA installs no task factory and sets its handler once; its tasks are tracked by creation through `hass`, as hassette's are through `spawn()` and bucket context |

**Recommendation:** D, because it deletes the reason the hooks need a target instead of managing that target's lifetime. Hassette's own work always runs in a bucket context, so the fallback only ever caught tasks that aren't hassette's, and HA tracks nothing beyond what it creates.
**Pick A instead if** you want the loop left exactly as found when the root stops, at the cost of compare-and-restore in the shared path. **Pick B instead if** you want this PR's production diff limited to construction. **Pick C instead if** a per-loop registry of running roots, keeping the fallback, is worth its state.
**Reversibility:** easy
**Ratified:** Chose D (root-agnostic hooks: the factory admits only tasks whose context names a bucket and chains the factory installed before it, the handler reports only tasks with an owning bucket, both installed once per loop behind a marker and never removed, the root-fallback admission deleted, plus a shared `Hassette` method that records the loop and thread id) over A, B and C. A was ratified first, then C after the sketch challenge (Finding 5) showed a shared restore needs compare-and-restore for interleaved roots. The re-challenge (Finding 1, converging Findings 3, 7, 8 and 9) showed that C's call-time lookup through D5's slot follows the globals' lifetime, not the running root's, so D removes the lookup instead of guarding it, over a per-loop registry of running roots. The cost: an unretrieved failure in a task with no bucket context (pytest's, an embedder's, or one created from `run_forever`'s top-level body) goes to asyncio's log or the previous handler rather than hassette's failure channel and telemetry, and such tasks aren't cancelled at root shutdown.

### D5: Do the root globals stay ContextVars? (supersedes part of parent D2)

**Situation:** `HASSETTE_INSTANCE` and `HASSETTE_CONFIG` (`src/hassette/context.py`) are ContextVars. Parent D2 gives the inner globals layer `context.use()` semantics: set with a token, then `var.reset(token)` on exit. `ContextVar.reset` raises `ValueError` when it runs in a different Context from the one that created the token. The repo's module-scoped harness fixtures do exactly that: `_start_module_harness` (`tests/support/fixtures.py`) stops the harness from a synchronous `request.addfinalizer()` in a new Task. Today's harness suppresses the error (`_restore_context_and_loop`). D1 moves the exit into `stop()`, so the problem comes back unless something replaces the suppression (sketch challenge, Finding 3). ContextVars already cost three workarounds:
- an outermost ASGI middleware (`src/hassette/web/request_context.py`) that re-sets both vars on every request, because uvicorn starts each request in an empty Context;
- the harness's suppression;
- `skip_global_set` and `AppTestHarness`'s own `context.use()`.

The readers are few: `date_utils.active_tz()` (the instance's clock), `Hassette.get_instance()`, `models/entities/base.py`, `get_dev_mode()`, `AppConfig`'s env files, and `HassetteConfig.get_config()`. CLAUDE.md already makes one live `Hassette` per process a rule. `CURRENT_BUCKET` and `CURRENT_EXECUTION_ID` are per-task values and are not part of this decision.

**Deciding factor:** remove the cross-Context failure by design, not by suppression, while keeping parent D2's pure constructor.

**Options:**
- **A:** One plain module-level instance slot in `context.py` replaces the two ContextVars. Config has no slot of its own: `HassetteConfig.get_config()`, `get_dev_mode()` and `hassette_env_files()` read `get_hassette().config`, keeping their existing fallbacks for when no root is current. `context.py` keeps the slot with `get_hassette()`, the save/restore layer, and the generic `use()` (for `CURRENT_BUCKET`); `HASSETTE_CONFIG`, `set_global_hassette_config`, `use_hassette_config`, `set_global_hassette`, `HASSETTE_SET_LOCATION` and the `Token` API are deleted, and the 17 `use_hassette_config` test sites drop the `with`. A test shows a set slot is visible from `Context().run` and from a worker thread, replacing the deleted middleware tests. `create_core` and the harness's start set the slot, and their exits restore the previous value. That is save and restore, with no token, so it works from any Task, finalizer or thread. The ASGI request-context middleware, the harness's `ValueError` suppression, `skip_global_set` and `AppTestHarness`'s `context.use()` are deleted. The constructor stays pure. `run_forever()` raises a named error when the instance slot isn't this root, so a root run outside `create_core` (or the harness) fails instead of parsing timestamps in the system timezone and quietly using default config. The message names the cause: no root is current (run it through `create_core`), or another root is (one live root per process). The migration notes name `create_core` as the supported way to run a root and the `context.py` layer as the route for tests that need a real root with globals set.
- **B:** HA exactly: the root's constructor sets one plain slot, the last root built wins, and nothing is restored. This reverses parent D2's pure constructor, and an `AppTestHarness` inside a module-scoped harness leaves the outer harness reading the inner, stopped root.
- **C:** Keep the ContextVars. The shared layer suppresses the cross-Context `ValueError` on exit, and the request middleware stays.

| | A | B | C |
|---|---|---|---|
| Cross-Context exit can raise | No | No | Suppressed |
| ASGI request middleware | Deleted | Deleted | Stays |
| Nested harness (`AppTestHarness` inside a module harness) | Restores the outer root | Outer sees the stale inner root | Works |
| Constructor pure (parent D2) | Yes | No | Yes |
| Two unrelated live roots in one process | Unsupported (already the rule) | Unsupported | Partly isolated per Task |
| What peers do | HA's plain slot (`_Hass` thread-local), with Flask-style enter and exit | HA (`HomeAssistant.__new__`; a test fixture wipes the slot) | Flask (`AppContext` push and pop) |

**Recommendation:** A, because it removes the token failure by design, deletes three workarounds, keeps the pure constructor, and still restores the outer root for nested harnesses. It uses a plain slot rather than HA's `threading.local`, so sync-executor threads see the root just as they see the ContextVar today through context copying.
**Pick B instead if** you'd rather match HA exactly and accept that the harness has to restore the slot anyway. **Pick C instead if** some code needs two roots isolated per Task at once.
**Reversibility:** easy (internal to `context.py` and its few readers)
**Ratified:** Chose A (a plain module-level slot, set on enter and restored to its previous value on exit by `create_core` and the harness, with the request middleware, the harness's suppression, `skip_global_set` and `AppTestHarness`'s `context.use()` deleted) over B and C, raised by the sketch challenge (Finding 3), so a cross-Context exit can't fail and the constructor stays pure, accepting that two unrelated live roots in one process are unsupported, as CLAUDE.md already says. The sketch challenge (Finding 4) added the `run_forever()` check over migration notes alone, so an embedder who skips `create_core` fails loudly, accepting one check at the entry point; the re-challenge (Finding 12) had its message name which of the two causes it hit, over one message for both. The re-challenge (Finding 2) reduced A to the one instance slot, with config read off the instance, over two slots with a precedence rule between them, after a probe showed nothing in the startup window reads a config global (271 tests pass with `use_hassette_config` setting nothing), accepting that app code calling `HassetteConfig.get_config()` at import time fails the precheck. The re-challenge (Finding 1, which decoupled D4's hooks from the slot) left two accepted limitations on the slot alone: roots that overlap and stop out of reverse order restore the wrong previous value, and after a nested root stops, its late `active_tz()` or `get_instance()` reads see the outer root.

## Assumed

- Parent D1 holds: resources keep reading services off the root, the slots become non-optional, and the accessors stay properties without their guards. Evidence: parent D1 (carried).
- Parent D2 holds as ratified, except the inner globals layer's `context.use()` semantics, which D5 supersedes: pure constructor, `create_core` as the named build context manager, the inner globals layer in the context module, the second-instance guard only in the outer manager, and the `stream_handler` constructor argument. Evidence: parent D2 (carried).
- Parent D6 holds, except where D1 and D2 here supersede it (D2's S replaces its selective start with starting the whole tree): real root, protected factory methods for the replaced services plus the database service (whose double reports ready, opens no file and closes each write coroutine unrun), `report_service_failure` as the one remaining override, and #2715 closing as answered. Evidence: parent D6 (carried).
- Parent D7 holds: the TaskBucket factory is unchanged. Evidence: parent D7 (carried).
- Parent items 1 and 2 have landed: `Bus` and `Scheduler` register nothing at construction, no constructor reads a service, the streams open in `run_forever()` (and in the harness's bus start), and `send_event` drops when the channel isn't open. Evidence: commits `e19614e24` (#4889) and `ee07f7b1a` (#4893), and spec 178 D1 and D2.
- Building every service does no I/O. Each connects or opens files in its `on_initialize`. Evidence: parent Assumed (fourth bullet). The `ApiResource` session is created in `on_initialize` (`src/hassette/core/api_resource.py`).
- `try_session_id` returns `None` under the harness: its database double closes each write coroutine unrun, so `SessionManager` never creates a session, and `session_id` raises `RuntimeError` when no session exists. Evidence: `src/hassette/core/session_manager.py` (`session_id`), `hassette_accessors.py` (`try_session_id`).
- Private-slot reads in user tests (hautomate reads `_state_proxy` and `_scheduler_service`) keep resolving, since the attributes remain. Only writes break, and the migration notes point them at the public accessors. Evidence: parent Assumed (first bullet).
- No docs-site page mentions `HassetteHarness`, `wire_services` or `create_core`. Evidence: `grep -rln` over `docs/pages`.

## Build

- [ ] Suite timing measured before and after (`uv run nox -s dev`), with the delta recorded under the calls below. Lazy building is considered only if the measurement warrants it.
- [ ] Boot time measured before and after (root construction through every startup wave ready, HA unreachable so no connection time is included), with the delta recorded under the calls below, so the extra startup wave from D2's executor edge has a number.
- [ ] Raw task creation in `src/` (`asyncio.create_task`, `ensure_future`, `loop.create_task`; 24 sites today) audited for D4: each runs inside a bucket context, or is awaited by its creator. Any that is neither moves to `spawn()`, and the audit result is recorded under the calls below.
- [ ] Implementation and tests committed
- [ ] Docs
- [ ] Ship-time challenge

**Calls made during the build:**
