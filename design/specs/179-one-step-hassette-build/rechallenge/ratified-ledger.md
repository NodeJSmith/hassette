# Design: Build `Hassette` in one step, and have the test harness build a real one

**Date:** 2026-12-19
**Status:** draft
**Mode:** sketch
**Issues:** #4881, #2715
**Parent:** design/specs/177-resource-construction-model/design.md
**Prior art:** design/research/2026-12-18-resource-construction-peers/research.md, design/research/2026-12-18-root-build-boundary/research.md

## Summary

This picks up item 3 of the parent ledger, which implements the parent's D1, D2 and D6. Items 1 (#4875, removal callbacks on each listener and job) and 2 (#4880, call-time service reads, spec 178) have landed, so building a `Bus` or `Scheduler` writes nothing to shared services, and building the tree allocates no event streams.

Today `Hassette.__init__` (`src/hassette/core/core.py`) sets up basic logging and declares about 25 service slots as `None`. `Hassette.wire_services()` logs the startup banner, sets the two context globals, runs `run_startup_tasks`, builds every service with `add_child`, and validates the child graph. `server.create_core()` (`src/hassette/server.py`) is the only production caller. `HassetteAccessorsMixin` (`src/hassette/core/hassette_accessors.py`) guards every service accessor with `service_not_wired_error`. `HassetteHarness` (`src/hassette/testing/_harness.py`) builds a bare `HarnessHassette` in its own `__init__`, sets the instance global there unless `skip_global_set`, and writes about 22 private slots from per-component starters ordered by its own graph (`src/hassette/testing/_harness_graph.py`). `_install_default_mocks` fills the HA transport, `Api` and `send_event` with bare mocks.

The change:
- `Hassette.__init__(config, *, clock=None, stream_handler=None)` builds the whole service tree and validates it: duplicate child types, the `depends_on` graph, init waves, and `validate_registries`. It writes no globals, sets up no logging, and runs no startup tasks. `wire_services()` and its "must be called first" guard in `run_forever()` are removed. Every service slot is non-optional. `service_not_wired_error` and every not-wired guard are deleted, and so is `should_skip_dependency_check` (production always returned `False`). The two private `_runtime_query_service` reads (`src/hassette/core/integration_service.py`, `src/hassette/core/app_lifecycle_instances.py`) become public `runtime_query_service` reads with no `None` check.
- `create_core` becomes a context manager in `src/hassette/server.py`. It runs the config checks, basic logging (its handler goes to the constructor), the startup banner, the second-instance guard, the inner globals layer, the startup tasks and construction. `run()` drives the core inside it. The inner globals layer lives in `src/hassette/context.py`: it sets the config global, builds the root, sets the instance global, and resets both on exit, with `context.use()` semantics (parent D2).
- `Hassette` gains protected factory methods, one per service the harness replaces (parent D6's list). `HarnessHassette` (`src/hassette/testing/_harness_resources.py`) overrides them and returns `Resource`-subclass doubles. The doubles live next to the existing harness resources.
- `HassetteHarness` builds the root when it starts (D1) and starts each requested service with its `depends_on` closure in production's dependency order. Its own graph module, its starters, `_install_default_mocks`, and the `should_skip_dependency_check` and `wait_for_ready` overrides are deleted. `report_service_failure` stays. Reading a service a builder starts without that builder raises a named error (D2). One command-executor double serves the bus and the scheduler (D3). Loop binding is shared with `run_forever()` (D4).
- Production `depends_on` gains the two dependencies that really exist but go undeclared today (D2): `CommandExecutor` on `BusService` and `SchedulerService`, and `WebsocketService` on `StateProxy`.
- Shared test fixtures (`tests/support/`, `tests/integration/state_proxy_helpers.py`) and test files stop writing private slots. The about 57 test references to `wire_services()` go.
- Migration notes and the core review-questions file (`src/hassette/core/REVIEW.md`, which describes the `wire_services()` build order) are updated. No docs-site page mentions `HassetteHarness`, `wire_services` or `create_core`, so docs-site work is the migration notes. Docstrings change with the code.

Out of scope: `App`'s substitute classes for its children (parent item 4, #4882), including `AppTestHarness`'s `api_factory=RecordingApi` and its direct `children.append(app)`.

Homes for new state and behavior:
- Building the tree and the factory methods: `Hassette` in `src/hassette/core/core.py`.
- The inner globals layer: `src/hassette/context.py`.
- The build context manager: `create_core` in `src/hassette/server.py`.
- The doubles and the unstarted-service error: `HarnessHassette` and its double classes in `src/hassette/testing/_harness_resources.py`.
- Selective start: `HassetteHarness` in `src/hassette/testing/_harness.py`.
- Loop binding: a method on `Hassette` (D4).

## Posture

- **Failure handling:** fail loudly. The unstarted-service read raises a named error, and nothing gets guarded around it.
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
- **A:** Build the root in `start()`. `HarnessHassette` takes the resolved component set (and the mock server's URL) as constructor arguments and stores them before calling the base constructor. `start()` enters the inner globals layer around construction, and `stop()` exits it. `harness.hassette` raises a named error before `start()`. `skip_global_set` is removed, and so is `AppTestHarness`'s own `context.use()`, since the globals layer already has `use()` semantics. A failure sink becomes a `HassetteHarness` constructor argument that is applied to the root when it's built, rather than a write to `harness.hassette.failure_sink` before start.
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
**Ratified:** Chose A (build the root in `start()`, with the component set and mock-server URL as `HarnessHassette` constructor arguments, globals entered at start and exited at stop, `skip_global_set` removed, and the failure sink as a harness constructor argument) over B and C. The factory overrides learn the requested components through their constructor arguments, and the globals and bucket share one lifetime from start to stop. The cost: `harness.hassette` is unusable before `start()`.

### D2: Which reads raise the "service not started" error? (supersedes part of parent D6)

**Situation:** Parent D6 says reading a service "outside every started closure" raises an error that names the service and the `with_*` builder that starts it. Several call-time reads have no `depends_on` edge, so their service isn't in any closure:
- `StateProxy` reads `websocket_service` (generation checks). Per `.claude/rules/core-startup.md`, `WebsocketService` is deliberately absent from its `depends_on`.
- `BusService` and `SchedulerService` read the command executor, which is a constructor argument, not a `depends_on` edge.
- `IntegrationService` and `AppLifecycleInstances` read `runtime_query_service` to publish to `/ws` clients. Under `AppTestHarness` it isn't wired today, which is why those reads use the private slot.
- `try_session_id` reads `session_manager`.

Under the rule as written, app tests would fail on their first status publish, and `StateProxy` would fail on its first generation check. Today the harness hides all of this by installing bare mocks for the websocket, `ApiResource`, `Api` and `send_event` whenever no real component was requested.

**Deciding factor:** a readable failure when a test forgot a builder, with production's `depends_on` declaring the dependencies that really exist and no more.

The three gaps differ. `BusService` and `SchedulerService` submit every command to the executor and register through it, so that is a real start-and-stop dependency. It's undeclared only because it arrives as a constructor argument, which puts the executor in the same startup wave as both services (all three depend only on `DatabaseService`), so all three also shut down concurrently. `StateProxy` registers observers on the websocket service in `on_initialize` and reads its generation. That is a real dependency on the object, and the edge orders startup slightly without guaranteeing connectivity (the race check in `StateProxy._bootstrap_initial_sync` stays). The `RuntimeQueryService` reads are an optional publish ("tell `/ws` clients if any are listening"), not a startup dependency. An edge there would make app bootstrap wait on the web-facing service.

**Options:**
- **A:** The error covers only services that a `with_*` builder starts, read while that builder wasn't requested (its message names the builder). The harness doubles that no builder selects start with every harness: the command executor (D3), the websocket service, the offline `ApiResource` and the database service. Every other service (`RuntimeQueryService`, `SessionManager`, `TelemetryQueryService`, `LoggingService`, `WebApiService`, the file and web-UI watchers when not requested) is built and readable but never started, the way a production root is between construction and `run_forever()`. `RuntimeQueryService.publish_*` on a never-started service with no clients puts to zero queues. `send_event` without the bus drops (spec 178 D2), so the `send_event` mock goes. Production `depends_on` is unchanged.
- **A+edges:** A, plus production declares the two real dependencies: `CommandExecutor` in `BusService.depends_on` and `SchedulerService.depends_on`, and `WebsocketService` in `StateProxy.depends_on`. The executor then starts before both services and stops after them, and the startup waves shift by one level. `RuntimeQueryService` stays an optional publish target with no edge.
- **B:** Every read outside a started closure raises. Add the edges from A+edges, plus a nullable `try_runtime_query_service` accessor for the two publish reads.
- **C:** No error. Every built service is readable, and a test that forgot a builder fails in whatever way the unstarted service fails.

| | A | A+edges | B | C |
|---|---|---|---|---|
| Forgotten builder fails with a named error | Yes | Yes | Yes | No |
| Production `depends_on` matches real dependencies | No (executor, websocket implicit) | Yes | Yes | No |
| Executor stops after the services that submit to it | No (same wave) | Yes | Yes | No |
| Production code shaped for the harness | None | None | A nullable accessor | None |
| Startup wave order changes | No | Yes, by one level | Yes | No |
| What peers do | HA: every core service real and started in its test root | NetDaemon: order from declared dependencies | none known | HA (no guard) |

**Recommendation:** A+edges. The builder-scoped error is needed in any case, because `RuntimeQueryService` and `SessionManager` stay built-but-unstarted under the harness however the edges go. The two edges are dependencies that really exist, they fix the concurrent executor and bus shutdown, and the closures the harness starts then match production. B adds a nullable accessor for a read that is optional by design. C loses the error.
**Pick A instead if** you want this PR's production diff limited to construction. **Pick B instead if** you want "outside a started closure" to mean exactly that. **Pick C instead if** the error isn't worth the harness code.
**Reversibility:** easy (each edge is one list entry, and the error lives in `hassette.testing`)
**Ratified:** Chose A+edges (builder-scoped error, always-on doubles, other services readable but unstarted, plus `CommandExecutor` declared in `BusService`'s and `SchedulerService`'s `depends_on` and `WebsocketService` in `StateProxy`'s) over A, B and C. Forgotten builders fail with a named error, and production's `depends_on` declares the dependencies that really exist, accepting startup waves shifted by one level and the executor now stopping after the bus and scheduler services.

### D3: One command-executor double for the bus and the scheduler, or one each? (refines parent D6's list)

**Situation:** Production builds one `CommandExecutor` and passes it to both `BusService` and `SchedulerService`. The harness builds two separate `AsyncMock(spec=CommandExecutor)` stubs. The bus stub dispatches `InvokeHandler` and the scheduler stub dispatches `ExecuteJob`, each through `harness_dispatch`. `harness.mock_executor` returns the scheduler's stub. 16 test sites use it to replace `execute.side_effect`, reset it, or assert `mark_job_removed` and `clear_stale_job_timing` calls (`tests/integration/test_scheduler.py`, `test_scheduler_mode_overlap.py`, `test_scheduler_stale_job_timing.py`, `test_scheduler_owner_teardown.py`). Parent D6 lists "the bus and scheduler executors, the command executor" among the replaced services. Each override must return a `Resource` subclass.

**Deciding factor:** the harness's tree matches production's.

**Options:**
- **A:** One double, built by the `CommandExecutor` factory method: a `CommandExecutor` subclass whose methods the services call are `AsyncMock` attributes. Its `execute` dispatches both command types by `isinstance`. Both services receive it exactly as production passes the real one. `mock_executor` returns it, so it also sees the bus's `InvokeHandler` commands.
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
**Ratified:** Chose A (one `CommandExecutor`-subclass double, built by the command-executor factory method, shared by both services, its `execute` dispatching both command types, and returned by `mock_executor`) over B, so the harness's tree matches production's one-executor wiring, accepting that `mock_executor` also sees the bus's commands and some scheduler tests filter by command type.

### D4: Does the harness keep writing the root's loop attributes?

**Situation:** Besides service slots, `HassetteHarness._setup_loop_emulation` writes `hassette._loop`, `hassette._loop_thread_id` and `hassette.task_bucket`, and installs the task factory and exception handler. `_restore_context_and_loop` undoes them. `run_forever()` does the same binding inline at its start, and `_shutdown_body` restores the previous hooks. The parent's Done-when says the harness "writes no private slots", in the context of service slots. Under D1's A, the harness gets a fresh root per start, so swapping the bucket is unnecessary.

**Deciding factor:** one loop-binding path shared by production and the harness, at a small cost.

**Options:**
- **A:** Extract the binding into a `Hassette` method (bind to the running loop: loop, thread id, task factory, exception handler) and a matching restore. `run_forever()` and the harness both call them. The harness writes no private attributes at all.
- **B:** Leave the loop emulation as it is. Read "no private slots" as service slots only.

| | A | B |
|---|---|---|
| Harness private writes left | None | Four (loop, thread id, bucket, and the restores) |
| Loop binding in one place | Yes | No (two copies) |
| Production change | One extracted method pair | None |
| What peers do | HA binds the loop in the root's constructor | none known |

**Recommendation:** A, because it removes the last copy of production behavior from the harness, and the churn preference favors that over keeping a duplicate. HA goes further and binds the loop in the constructor. That doesn't fit here, because tests and `create_core` build roots without a running loop.
**Pick B instead if** you want this PR's production diff limited to construction.
**Reversibility:** easy
**Ratified:** Chose A (a `Hassette` bind-to-running-loop and restore method pair that `run_forever()` and the harness both call) over B, so loop binding lives in one place and the harness writes no private attributes, accepting one extracted production method pair.

## Assumed

- Parent D1 holds: resources keep reading services off the root, the slots become non-optional, and the accessors stay properties without their guards. Evidence: parent D1 (carried).
- Parent D2 holds as ratified: pure constructor, `create_core` as the named build context manager, the inner globals layer with `context.use()` semantics in the context module, the second-instance guard only in the outer manager, and the `stream_handler` constructor argument. Evidence: parent D2 (carried).
- Parent D6 holds, except where D1 and D2 here supersede it: real root, protected factory methods for the replaced services plus the database service (whose double reports ready, opens no file and closes each write coroutine unrun), starting each requested service with its `depends_on` closure in production order, `report_service_failure` as the one remaining override, and #2715 closing as answered. Evidence: parent D6 (carried).
- Parent D7 holds: the TaskBucket factory is unchanged. Evidence: parent D7 (carried).
- Parent items 1 and 2 have landed: `Bus` and `Scheduler` register nothing at construction, no constructor reads a service, the streams open in `run_forever()` (and in the harness's bus start), and `send_event` drops when the channel isn't open. Evidence: commits `e19614e24` (#4889) and `ee07f7b1a` (#4893), and spec 178 D1 and D2.
- Building every service does no I/O. Each connects or opens files in its `on_initialize`. Evidence: parent Assumed (fourth bullet). The `ApiResource` session is created in `on_initialize` (`src/hassette/core/api_resource.py`).
- A never-started `RuntimeQueryService` publishes safely: `_ws_clients` is created empty in its constructor, and `put_to_clients` loops over it. Evidence: `src/hassette/core/runtime_query_service.py` (`__init__`, `put_to_clients`).
- `try_session_id` returns `None` on a never-started `SessionManager`, because `session_id` raises `RuntimeError` when no session exists. Evidence: `src/hassette/core/session_manager.py` (`session_id`), `hassette_accessors.py` (`try_session_id`).
- Private-slot reads in user tests (hautomate reads `_state_proxy` and `_scheduler_service`) keep resolving, since the attributes remain. Only writes break, and the migration notes point them at the public accessors. Evidence: parent Assumed (first bullet).
- No docs-site page mentions `HassetteHarness`, `wire_services` or `create_core`. Evidence: `grep -rln` over `docs/pages`.

## Build

- [ ] Implementation and tests committed
- [ ] Docs
- [ ] Ship-time challenge

**Calls made during the build:**
