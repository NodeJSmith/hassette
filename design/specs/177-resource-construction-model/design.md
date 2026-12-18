# Design: How Resources get their dependencies and children

**Date:** 2026-12-18
**Status:** ratified
**Mode:** sketch
**Issues:** #4877
**Prior art:** design/research/2026-12-18-resource-construction-peers/research.md, design/research/2026-12-18-root-build-boundary/research.md, design/research/2026-05-02-composition-root-patterns/research.md

## Summary

Every `Resource` gets the framework's services by reading them off the root `Hassette` it was given (a service locator). A parent builds its children by class through `Resource.add_child`. `Hassette` itself is built in two steps: its constructor declares about 27 service slots as `None`, and `Hassette.wire_services()` sets the process-wide context globals, runs the startup tasks, builds every service, and validates the `depends_on` graph. The half-built window between those two steps is why every slot is typed `X | None` and why the accessor mixin (`HassetteAccessorsMixin`) carries about 22 "not wired" guards. It is also why the test harness (`HassetteHarness`) assembles a partial `Hassette` by writing its private slots by hand, and why #2715, #2709 and #1331's `make_app` each ended up needing their own seams.

This ledger decides the construction model for production first: where dependencies come from (D1), who builds children (D4), what a constructor may do (D3 and D5), and how `Hassette` is built (D2). The test tooling (D6) follows from those answers. It ends in a set of implementation issues. It also decides how #4875 (Bus/Scheduler register removal callbacks in their constructors) and #4364 (Bus's frozen removal-callback key) fit, and whether #2715 closes as answered.

Out of scope: the lifecycle machinery. That covers `depends_on` start waves, `mark_ready`, the order inside `Resource._initialize_body` (owner hooks run before its children initialize), and shutdown waves. Both prior-art briefs judge it sound, and no peer reorders it.

Homes for the new pieces of state and behavior, as the recommendations stand:
- Building the whole service tree, and validating its `depends_on` graph, moves into `Hassette`'s constructor, which writes no globals and does no process-wide work (D2). The context globals, startup tasks and basic logging setup move into one named build context manager in the server module, which `hassette run` uses (D2). Its inner layer, a context manager in the context module that sets the config global, sets the instance global once the root is built, and resets both on exit, is what the test harness uses with its own root class and without the startup tasks (D6).
- The per-owner removal-callback registries on `BusService` and `SchedulerService` are replaced by a removal callback carried on each listener or job and set when it is registered (D5). This lives with the listener and job models those services already own.
- Substitutes for the services the test harness replaces come from protected factory methods on `Hassette`, overridden by the harness's root subclass, which also raises a named error when a test reads a service outside every started closure (D6).
- The event stream's memory streams are created when `EventStreamService` starts, not when it is built; `BusService` takes its clone of the receive end at start and gains a `depends_on` edge on `EventStreamService` (D3).
- Substitutes for an app's user-facing children are passed as classes when the app is built, generalizing `App`'s existing `api_factory` (D4).

## Posture

- **Failure handling:** fail loudly at construction. A missing dependency raises a `TypeError` when the object is built, and no "not wired" guards remain.
- **Compatibility:** clean break, since Hassette is pre-v1. Each user-facing break gets a changelog entry and migration notes, with no shims. Who uses what is in Assumed (first bullet). The breakable surface is `App`'s constructor (called by the framework and by `hassette.testing`), `add_child` (documented in the internals guide for user-added services), and `hassette.testing` (`HassetteHarness`, `AppTestHarness`).
- **Scope:** answer the issue's five questions (D1–D7), plus how #4875 and #4364 fit; nothing more. The lifecycle machinery is out of scope (see Summary).
- **Rollout:** a sequence of implementation issues, each one landable alone. No flags.
- **Hardening:** project defaults.
- **Altitude:** `milestone`. The output is a design plus implementation issues, and the code it names will move under related work (#2709, #4875) before the issues are picked up.

## Decisions

### D1: Do resources keep reading services from the root `Hassette`, or receive them some other way?

**Situation:** A resource's constructor takes `hassette`, and the resource reads what it uses from it: `config` (about 100 reads), process-wide facts such as `report_failure`, `send_event`, `clock`, `loop` and `shutdown_event` (about 75), and services such as `database_service`, `websocket_service` and `bus_service` (about 120), plus other root attributes (about 345 `self.hassette.` reads in all). Nothing in a constructor's signature says which services it needs. Production code almost never reads private slots: two reads of `_runtime_query_service` remain. The private reads are in `hassette.testing` and in 34 test files. The cost the issue names is that a test needs a whole `Hassette` to build even one resource. That cost depends on how expensive a whole `Hassette` is to build, and D2 and D6 make it cheap: no I/O, no globals, no half-built state.

**Deciding factor:** fix the testing cost at its cause (a root that's expensive and half-built) with the smallest change, rather than threading every dependency through every constructor.

**Options:**
- **A:** Keep the root as the one object every resource receives, like Home Assistant's `hass`. With D2, the service slots become non-optional and the accessors stay properties, minus the not-wired guards (D6's harness error is raised from overridden accessors). The two remaining private reads become public reads.
- **B:** Hybrid. The services a resource uses become constructor arguments on every resource that uses them. The root stays only for config and process-wide facts.
- **C:** Narrow protocol. Resources are typed against a protocol instead of the concrete `Hassette`, and tests supply their own implementation (#2715's option 2).
- **D:** Full injection with no root reference, like NetDaemon. Each resource gets a per-resource context, and `self.hassette` goes away, including on `App`.

| | A | B | C | D |
|---|---|---|---|---|
| Dependencies visible in the signature | No | Services yes | Partly | Yes |
| Build a resource with no root at all | No | No | With a stand-in | Yes |
| Blast radius | ~2 reads | ~120 reads, ~35 constructors | ~345 retypes | ~345 reads, every constructor |
| User-facing break | None | `App`'s constructor | `Resource.hassette`'s type | Every app reading `self.hassette` |
| Works with a real-root test harness (D6) | Yes | Yes | Not needed | Not needed |
| What peers do | HA `hass`; AppDaemon `self.AD` | HA's own core services (`StateMachine(bus, loop)`); mode | None of the four | NetDaemon (`IHaContext`) |

**Recommendation:** A, because once the root is cheap and fully built (D2), the locator's testing cost goes away, and HA, the closest peer, runs a real `hass` in its tests rather than injecting around it. B buys readable signatures across about 35 constructors, and nothing in this milestone needs that. C is #2715's option 2, which no peer does. D would break every user app for a benefit `make_app` gets from the real root anyway.
**Pick B instead if** you want each service's dependencies readable from its constructor and are willing to pay about 120 edits for it now. **Pick C instead if** tests must build resources against a root that isn't a real `Hassette`. **Pick D instead if** apps should be testable with no `Hassette` at all, the way NetDaemon tests apps against a mocked `IHaContext`.
**Reversibility:** easy (A leaves every later move open. B or D can be done incrementally later.)
**Ratified:** Chose A (keep the root, typed and fully built) over B, C and D, so the testing cost is fixed at its cause with about two reads changed, accepting that constructor signatures don't show which services a resource uses.

### D2: How is a runnable `Hassette` built, and where do the globals, startup tasks and logging setup go?

**Situation:** The `hassette run` server entry point (`create_core`) checks the config, calls `Hassette(config)` and then `wire_services()`. Nothing else in the repo or the docs calls `wire_services()`.

- The constructor sets up basic logging and hands the resulting stream handler to `LoggingService`.
- `wire_services()` sets the two context globals, runs the startup tasks (loads `.env` files, validates app manifests, runs the app precheck), and builds every service.
- `wire_services()` also validates the child graph (duplicate child types, the `depends_on` graph, topological init waves, registry checks) and logs the startup banner.
- Before `wire_services()` runs, every service slot is `None`, which is what the `| None` types and the not-wired guards describe.
- Setting a global raises when a different instance or any config is already set. The test harness keeps the token from setting the instance global so it can reset it at teardown.
- No resource constructor reads the globals. Every reader (date utilities, the entity model, app config, config helpers) runs at call time, so the instance global can be set after the tree is built.

**Deciding factor:** decide the boundary between the constructor and its caller once, in the shape every peer with a bootstrap uses: a constructor with no process-wide side effects, behind one named build path.

**Options:**
- **A:** Pure constructor behind a named build context manager.
  - `Hassette(config, *, clock=..., stream_handler=...)` builds the whole service tree. It writes no globals and does no process-wide work. Validation and init-order computation happen in the constructor after the tree is built; the startup banner log moves with the build manager.
  - One named context manager (today's `create_core`, converted from a plain function into a context manager) runs the config checks, basic logging, the config global, the startup tasks, construction and then the instance global. It resets both globals on exit, including when construction fails; that set-and-reset is a separate inner layer the test harness reuses (D6). The inner layer has `context.use()` semantics: it always sets and always resets, never raises on an existing value (so nested and overlapping harnesses keep working), and tolerates its reset running in a different Context, as the harness does today. The raise-on-second-instance guard lives only in the outer build manager that `hassette run` uses. `hassette run` runs the core inside it.
  - A bare `Hassette(config)` is documented as a building block that doesn't run startup work, with no guard.
  - `wire_services()` goes away.
- **B:** The same split with plain functions instead of a context manager. The build function sets the globals, callers that need a reset (the harness) keep the token, and a failed build needs its own cleanup.
- **C:** A one-step constructor that also sets the context globals. The startup tasks and logging move to an unnamed entry point.
- **D:** A `bootstrap(config) -> Hassette` function builds the services and passes them to a `Hassette` constructor that only stores them.
- **E:** Keep two steps and the guards (#2715's option 3).

| | A | B | C | D | E |
|---|---|---|---|---|---|
| `\| None` slots and guards removed | Yes | Yes | Yes | Yes | No |
| Globals reset after a failed build | Yes, on exit | Needs its own cleanup | Needs a rollback guard | Needs its own cleanup | As today |
| Bare `Hassette(config)` in tests | Free, no globals | Free | Collides on a second build | Free | As today |
| One named, documented build path | Yes | Yes | No | Yes | No |
| New constructor parameters | `stream_handler` | `stream_handler` | None | Every service | None |
| Services still built as children by their owner | Yes | Yes | Yes | Needs an adopt step (D4 rejects it) | Yes |
| What peers do | Flask (`app_context()` owns the set and the reset); HA (`bootstrap` owns process work, the root's constructor does none); AppDaemon (`Logging` passed into the root) | HA bootstrap | HA's `__new__` global, which overwrites instead of raising | HA bootstrap around a holder | None |

**Recommendation:** A, because it deletes the side effects instead of guarding them. The constructor writes nothing process-wide, a failed build can't leave globals behind, and tests can build roots freely. Every peer with a bootstrap (HA, AppDaemon, faust/mode, Flask) splits it this way, and none guards the bare constructor. The raise-on-second-instance guard stays in the outer manager. That is stricter than every peer, and CLAUDE.md's one-live-`Hassette` rule justifies it.
**Pick B instead if** you'd rather keep `hassette run` as two plain calls and write the failure cleanup by hand. **Pick C instead if** a bare `Hassette(config)` must be fully runnable on its own. **Pick D instead if** you want `Hassette` to be a plain holder of services built elsewhere.
**Reversibility:** easy (the build path is internal; only the bare constructor's documented contract is public)
**Ratified:** Chose A (a pure constructor behind a named build context manager that owns the globals, startup tasks and logging, with an inner globals layer the test harness reuses, which has `context.use()` semantics and leaves the second-instance guard to the outer manager) over B, C, D and E. The sketch challenge showed that globals set by the constructor break the harness's reset token and repeated builds. This keeps process-wide side effects out of the constructor, accepting a new `stream_handler` constructor parameter and a bare constructor that doesn't run startup work.

### D3: Do the constructors that read a service while being built keep doing so?

**Situation:** Five constructors read a service through the root while they're being built:

- `Api` reads `api_service`.
- `Bus` reads `bus_service`.
- `Scheduler` reads `scheduler_service`.
- `CommandExecutor` and `ApiWriteRecorder` read `database_service`.

Every other service read happens at call time. These hidden reads are why the build order inside `wire_services()` is partly held together by comments ("must come after `_bus_service`"). Five framework services also build a `Bus` or `Scheduler` child in their own constructors, so their build position depends on those reads too: `SchedulerService`, `AppHandler`, `RuntimeQueryService`, `StateProxy` and `WebApiService`.

The rest of the order is already explicit. `BusService` is handed the event stream and the command executor as constructor arguments, `SchedulerService` the command executor, and `SessionManager` the database service. An argument has to exist before it can be passed, so the call site shows that order. This decision leaves those arguments alone, except the event stream (see option C). `WebsocketService` derives its URL from config while being built, which doesn't depend on the order.

None of the five needs its service during construction once D5 lands. `Bus` and `Scheduler` read theirs mainly to register the removal callback, which D5 deletes. After that, they use it only when a listener or job is registered, and that happens in the owner's hooks, after the whole tree exists. `Api`, `CommandExecutor` and `ApiWriteRecorder` store the service at construction but use it at call time. Under D2, a misordered build raises `AttributeError` on every startup and in every test that builds the root, so a misorder can't ship silently.

**Deciding factor:** remove the hidden build-order dependency entirely rather than partly, at the lowest cost.

**Options:**
- **A:** Keep the reads. The order is the statement order inside `Hassette`'s constructor, and a mistake fails loudly at every startup.
- **B:** Those five constructors take the service as an argument (`Bus(..., bus_service=...)`), so the build order follows from the arguments.
- **C:** Those five read their service off the root at call time, like every other resource, instead of at construction (D1 keeps the root; this decision sets the call-time rule for construction). No service is read through the root while the tree is being built. The same goes for resources with a finalizer: `EventStreamService` creates its memory streams when it starts, not when it's built, and `BusService` takes its clone of the receive end when it starts rather than as a constructor argument, and declares `EventStreamService` in its `depends_on` so the stream exists before it starts (the harness's closure rule then starts it too). A bare or failed build then leaves nothing to close, and `send_event` on a root that never started raises.

| | A | B | C |
|---|---|---|---|
| Services whose position depends on a hidden read | 10 | 5 (the owners of a `Bus` or `Scheduler`) | 0 (only explicit arguments order the build) |
| Constructor signatures changed | 0 | 5, plus their call sites | 1 (`BusService` loses its stream argument) |
| A user resource's `add_child(Bus)` keeps working | Yes | No (one keyword argument) | Yes |
| Fits D1's keep-the-root rule (reads at call time) | Exception (construction-time reads) | Exception (injected) | Yes |
| Dependency visible in the signature | No | Yes, for 5 | No |
| What peers do | faust (start order as a commented list); AppDaemon (`# needs to go last`) | NetDaemon (order from constructor types); HA's core services (`StateMachine(bus, loop)`) | HA entities (read `self.hass.bus` at call time) |

**Recommendation:** C, because it removes the hidden order dependence completely rather than partly, with fewer signature changes, and it follows D1's rule instead of carving an exception out of it. What still orders the build is the remaining explicit constructor arguments, which the call site shows; the stream's ordering moves to a start dependency. It needs D5 first, so `Bus` and `Scheduler` no longer register during construction.
**Pick A instead if** you'd rather change nothing here. **Pick B instead if** you want these five dependencies visible in their signatures as a start toward more injection later.
**Reversibility:** easy
**Ratified:** Chose C (the five read their service at call time) over A and B. The sketch challenge showed that B left the five services that own a `Bus` or `Scheduler` still depending on statement order. This removes every hidden build-order dependence without injecting the five services, accepting that these five dependencies don't show in their signatures (as D1 accepts for every resource) and that it lands after D5. The re-challenge extended C to the event streams (created at start, `BusService` cloning at start), so building a root allocates nothing that must be closed, accepting that `BusService` loses its explicit stream argument and gains a start dependency on `EventStreamService`.

### D4: Who builds a child, and where can a test substitute one?

**Situation:** `Resource.add_child(child_class, **kwargs)` builds the child itself, passing `hassette` and `parent=self`. The child's identity comes from that parent at construction: its logger name, its `owner_id`, and its telemetry tier. `Bus` and `Scheduler` refuse to be built without a parent. `App`'s constructor builds its user-facing children (`Api`, `Scheduler`, `Bus`, `StateManager`, `Integration`) this way. It already accepts one class seam, `api_factory`, which `AppTestHarness` uses to substitute `RecordingApi`. #1331's `AppComponents` (on an unpushed branch) generalized that seam. The internals guide documents users calling `self.add_child(MyService)` in `on_initialize`. Inside `Hassette`, about 23 services are built this way, with no seam.

**Deciding factor:** substitute only at the edge a user or test sees, without moving identity out of construction.

**Options:**
- **A:** `add_child(cls, **kw)` stays the only way to create a child. `App`'s constructor accepts substitute classes for each of its user-facing children, generalizing `api_factory`, which is #1331's `AppComponents` idea. Framework-internal services stay built by class. The only seam for them is D6's protected factory methods on `Hassette`, which the test harness overrides.
- **B:** Split construction from adoption. A new adopt step takes an instance that was already built and does the identity work at that point: parent link, children list, logger name and owner id. `App` and tests can then hand in pre-built children. Identity moves out of every resource's constructor.
- **C:** Pure composition root. Whoever builds a parent builds all of its children and passes them in, and parents only adopt.

| | A | B | C |
|---|---|---|---|
| Child identity derived from its parent | At construction (today) | At adoption | At adoption |
| Change to `Resource` | None | Logger and owner id set up after construction | Same as B, plus every parent's constructor |
| Test substitutes a user-facing child | By class | By instance | By instance |
| User-facing break | `App`'s constructor parameters | `App`'s constructor, a new public method | `App`, `add_child`, every user resource |
| What peers do | faust (overridable factory methods); NetDaemon (container picks the class); HA, AppDaemon and faust internals (built by class, no seam) | HA entities (`add_to_platform_start`); mode (`add_dependency`) | NetDaemon (for apps only) |

**Recommendation:** A, because every peer builds framework internals by class with no seam, and the substitution tests actually need is at the app edge. A gives that without touching how `Resource` derives identity. B's main payoff, building a child before its parent exists, has no caller once #4875 is solved by D5: `Bus` and `Scheduler` no longer write to shared services at construction, so building one with its real parent is free.
**Pick B instead if** tests or users need to hand in a child that was built and configured before its parent existed, such as a `RecordingApi` seeded before the app is constructed. **Pick C instead if** you want D1's option D (full injection), which needs it.
**Reversibility:** easy (B can be added later as an extra primitive without breaking A)
**Ratified:** Chose A (add_child stays; App accepts substitute classes for its user-facing children) over B and C, to substitute at the app edge without moving identity out of construction, accepting that framework-internal services can be substituted only through `Hassette`'s protected factory methods (D6), not by any parent.

### D5: Where do `Bus` and `Scheduler` register for removal notices (#4875)?

**Situation:** `Bus` and `Scheduler` register a per-owner removal callback with `BusService` and `SchedulerService` in their constructors, and deregister it in `on_shutdown()`. The service calls it when a one-shot listener fires or a one-shot job is exhausted, so the owner can release the natural key, write `removed_at`, cancel `wait_for` futures and drop the job from its groups. A `Bus` or `Scheduler` that is built but never shut down leaks its callback. `AppLifecycleInstances`' walk-away cleanup works around that by deregistering the scheduler's callback by hand. Bus freezes the callback key at construction (#4364) because some test fixtures swap its parent afterward. The constraint: an app registers listeners and jobs in its own `on_initialize()`, which runs **before** its `Bus` and `Scheduler` initialize. So moving registration into their `on_initialize()` would be too late.

**Deciding factor:** building a resource writes nothing to shared services, and the per-owner registry with its frozen key goes away instead of moving somewhere else.

**Options:**
- **A:** Register lazily, on the first listener or job the owner adds, and deregister at shutdown if registered (#4875's shape 1).
- **B:** A synchronous attach step that runs when a child is added to its parent, after construction and before any hook (HA's `add_to_platform_start`).
- **C:** Each listener or job carries its own removal callback, set by the `Bus` or `Scheduler` when it registers that listener or job. The service calls it when it removes the item, and the per-owner registries are deleted (#4875's shape 3). The callback fires on every removal path, including during the owner's own shutdown and after the owner has shut down, the same for `Bus` and `Scheduler`. Both owners' handlers are safe under that, with no shutdown flag: `Bus`'s handler writes `removed_at` only while the listener's natural key still maps to it, and `remove_all_listeners` clears the keys first, so shutdown and walk-away removals write nothing and shutdown still becomes `retired_at` through reconciliation. `Scheduler`'s handler writes nothing; `SchedulerService` keeps writing a job's `removed_at` on every removal, shutdown included. Each keeps today's telemetry outcome. The callback is not part of a job's ordering or equality.
- **D:** Initialize framework children before the owner's hooks (#4875's shape 2).

| | A | B | C | D |
|---|---|---|---|---|
| Construction writes nothing to services | Yes | Construction yes, but `add_child` writes | Yes | Yes |
| Built but never started leaves nothing behind | Yes | No | Yes | No |
| One-shot item added in the owner's `on_initialize` still cleaned up | Yes | Yes | Yes | Yes |
| Walk-away manual deregister removed | No | No | Yes | No |
| Frozen key (#4364) removed | Yes | Yes | Yes, no key at all | Yes |
| New machinery | A registered flag | A new hook on `Resource` | Reshapes two service registries | Reorders `_initialize_body` (out of scope) |
| What peers do | Lazy properties in faust and mode | HA entities | HA (`async_listen` returns its own remover; a once-listener removes itself) | None reorder |

**Recommendation:** C, because it deletes the registry, the frozen key and the walk-away workaround together, and it matches how HA ties removal to the listener rather than to its owner. A is smaller, but it keeps the registry and the manual walk-away deregister. B still writes at `add_child`, so it doesn't fix the built-but-never-started leak. D is out of scope, and no peer does it.
**Pick A instead if** reshaping the two services' registries is more than you want in one issue, and the walk-away workaround can stay.
**Reversibility:** easy (internal to the bus and scheduler services)
**Ratified:** Chose C (each listener and job carries its own removal callback) over A, B and D, to delete the per-owner registries, the frozen key and the walk-away workaround together, accepting a reshape of the bus and scheduler services' registries and handlers that must tolerate a call after their owner shut down (the lifetime contract added after the sketch challenge), and a race D5 leaves unchanged: a once-listener that fires within moments of its app's reload can leave a wrong `removed_at` on the re-registered listener until it registers again.

### D6: How does the test harness build `Hassette` and supply doubles?

**Situation:** `HassetteHarness` never calls `wire_services()`. It builds a bare `Hassette` subclass and writes the slots a test asks for by hand (about two dozen private slot writes in the harness, plus the test files D1 counts that touch `hassette._<slot>`). Its `with_*` builders are component-selective: a bus-only test gets no scheduler or database. Once #4875 is fixed (D5), building the whole service tree does no I/O, since every service connects in its own `on_initialize` and D3 creates the event streams at start. `Hassette` already takes one substitute as a constructor argument: `clock=`, a `ManualClock` in tests. #2715 lists four ways to keep its slots non-optional in tests.

**Deciding factor:** no partial root and no new test-only production surface beyond what a real I/O boundary needs.

**Options:**
- **A:** Real root, started selectively. The harness builds a real one-step `Hassette` from test config and starts only the services a test asks for, so the `with_*` builders mean "start" rather than "build". The harness sets the context globals through D2's inner globals layer (set the config global, build its own root class, set the instance global, reset both on exit), without holding a token, and skips the config checks, `.env` loading and the precheck, the way HA's test helper skips bootstrap. Starting a requested service starts its whole `depends_on` closure, the way production's start waves do, so the harness's hand-kept dependency graph and both its readiness overrides go. Reading a service outside every started closure raises an error that names the service and the `with_*` builder that starts it; `HarnessHassette` raises it from the accessors, so no production code changes. `Hassette` builds each service the harness replaces (event stream, integration, state proxy, the bus and scheduler executors, the command executor, the HA transport (`ApiResource` for REST and `WebsocketService` for the websocket connection), and the database service, whose double reports ready, opens no file, runs no SQL, and accepts each write by closing the coroutine unrun, so bus and scheduler closures do no file I/O; tests that assert on database rows keep using a real database service on a temporary directory, as the integration fixtures do today) through a protected factory method, and the harness's root subclass (`HarnessHassette`) overrides those. No override mapping and no per-double constructor argument. The HA-transport double, when a test didn't ask for `with_api_mock`, answers the way today's default mocks do: the REST side (`ApiResource`) returns an empty state list for reads and accepts writes, and the websocket side reports ready; `with_api_mock` swaps in the local HTTP server. App-edge doubles such as `RecordingApi` use D4's class seam.
- **B:** Real root, with I/O pieces replaced on the instance after it's built: faust's `app.producer = Mock(...)` and HA's patched storage class. No new constructor arguments.
- **C:** Keep the partial root and confine the slot writes to one typed install helper (#2715's option 4).
- **D:** A protocol stand-in root (#2715's option 2, which goes with D1's option C).

| | A | B | C | D |
|---|---|---|---|---|
| Partial root gone | Yes | Yes | No | Yes |
| New production surface for tests | Protected factory methods for the services the harness replaces today, plus the database service | None | None | A protocol |
| Replaced pieces stay consistent with the children list and owner identity | Yes | No: the old child stays registered | n/a | n/a |
| Tests exercise real wiring | Yes | Yes | No | No |
| Harness private writes removed | All | All | Hidden in one helper | All |
| What peers do | HA (real `hass`, storage classes patched); faust (overridable `_new_consumer()` factory methods) | faust (settable lazy properties) | AppDaemon's third-party helper (the cautionary tale) | None |

**Recommendation:** A, because it is the HA/faust model ("real root, fake edges") without B's flaw. Replacing a child after it's built leaves the original in the children list with its identity, which `Resource` doesn't support. The one production cost is a protected factory method per service the harness already replaces, which is faust's seam and extends the `HarnessHassette` overrides the harness already has. No peer has a general seam for replacing any internal service, so the methods stay limited to today's list plus the database service. A factory method receives the same constructor arguments the production build passes (for example the command executor for `SchedulerService`). This answers #2715: its four options reduce to option A here, so #2715 closes as answered.
**Pick B instead if** the harness turns out to need no replacements once services start selectively, so A's factory methods would have no overrides. **Pick C instead if** building the full tree in every test turns out to be measurably slow.
**Reversibility:** hard (the harness is public `hassette.testing` surface, and users write tests against it)
**Ratified:** Chose A (real root, services started selectively, replacements through protected factory methods that `HarnessHassette` overrides) over B, C and D, to remove the partial root while keeping replaced pieces consistent with ownership, accepting a factory method on `Hassette` per service the harness replaces today, plus the database service. Starting a service starts its `depends_on` closure, with one readiness path shared with production. (The factory-method mechanism and the closure rule came out of the sketch challenge.)

### D7: What happens to the class-level TaskBucket factory?

**Situation:** `Resource.__init__` builds each resource's `TaskBucket` from `Resource._default_task_bucket_factory`. The task-bucket module registers that factory at import time, which breaks the import cycle between `Resource` and `TaskBucket` (a `TaskBucket` is itself a `Resource`). The issue lists it next to the constructor side effects, but it writes nothing to shared runtime state, and no test works around it. No peer has an equivalent; HA entities and mode services build their own helpers in `__init__`.

**Deciding factor:** change it only if it causes a construction or testing problem. It causes neither.

**Recommendation:** keep it as is. It is an import-cycle workaround, not a construction side effect.
**Pick "pass the factory from the parent" instead if** a test ever needs a resource built with a different task-bucket class.
**Reversibility:** easy
**Ratified:** Chose keeping the class-level factory over passing it from the parent, to leave an import-cycle workaround that causes no construction or testing problem, accepting a class global with no peer equivalent.

## Assumed

- Real user apps read only `self.hassette.config` off the root, and none override `App.__init__` or call `add_child`. User tests are the larger consumer: they use `AppTestHarness` (56 hautomate test files) and `HassetteHarness` with its `with_*` builders, and read private slots (`_state_proxy`, `_scheduler_service`) for which public accessors already exist. Evidence: the hautomate corpus and its tests.
- The internals guide documents user code calling `self.add_child(...)` in `on_initialize` for app-owned services, so `add_child` is public. Evidence: the "Required and optional services" section of the internals docs.
- `Hassette` is built only by the `hassette run` server entry point and by `hassette.testing`, and `wire_services()` has no documented caller. Evidence: the server module and the docs site.
- Apart from `Bus`/`Scheduler` registering removal callbacks and `Hassette`'s logging and global setup, no `Resource` constructor does I/O or writes to shared runtime state. The one constructor that allocates something with a finalizer is `EventStreamService` (its memory streams), which D3 moves to start. Evidence: a scan of every framework constructor. Every service connects or opens resources in `on_initialize`.
- An owner's lifecycle hooks run before its children initialize, and that order stays. Evidence: `Resource._initialize_body`, and the out-of-scope posture.
- Only one live `Hassette` exists per process. Evidence: CLAUDE.md ("Rules that bite everywhere").

## Breakdown

**Done when:** `Hassette` is built in one step with non-optional service attributes and no not-wired guards; building a `Bus` or `Scheduler` writes nothing to shared services; no service is read through the root while the tree is being built; `HassetteHarness` builds a real `Hassette` and writes no private slots; `App` accepts substitute classes for its user-facing children; and #2715, #4875 and #4364 are closed.

1. **Removal callbacks live on each listener and job, not in a per-owner registry**: `Bus` and `Scheduler` attach a removal callback to each listener or job they register. `BusService` and `SchedulerService` call it when they remove the item, on every removal path including shutdown, and their per-owner registries are deleted. Both handlers are made safe for calls after their owner shut down, and tests pin that, including the walk-away path, plus the scheduler's changed shutdown behavior (callbacks now fire while it removes its jobs). That removes Bus's frozen key and the walk-away deregister in `AppLifecycleInstances`. Test fixtures that reassign a resource's parent after construction no longer put removal out of step once the frozen key is gone, so they need changing only where they also bypass the constructor. Delivered by updating #4875's body to this shape. #4364 closes with it. Implements: D5. After: none. Issue: #4875
2. **No service is read through the root while the tree is being built**: `Api`, `Bus`, `Scheduler`, `CommandExecutor` and `ApiWriteRecorder` read their service off the root at call time instead of storing it at construction, and the build-order comments that exist because of those hidden reads go. `EventStreamService` creates its streams at start and `BusService` clones the receive end at start, with `EventStreamService` added to `BusService`'s `depends_on`, so construction allocates nothing a test must close. `send_event` on a root that never started now raises, which the migration notes say. The order set by the remaining explicit constructor arguments stays. The stored service attributes go; the tests that assign or read them to swap in doubles (about eight assign them) patch the root's slot instead. Implements: D3. After: 1. Issue: #4880
3. **`Hassette` is built in one step, and the test harness builds a real one**: the service tree is built and its `depends_on` graph validated in the constructor, which writes no globals, and `wire_services()` is removed. The production private-slot reads D1 names become public reads. `create_core` is converted from a plain function into the named build context manager that owns the config checks, basic logging, the context globals and the startup tasks, and resets the globals on exit; its inner globals layer lives in the context module. The constructor takes the logging stream handler as an argument, and the docs say a bare `Hassette(config)` doesn't run startup work. Service slots become non-optional, and the accessor mixin's not-wired guards and `service_not_wired_error` are deleted. `Hassette` gains protected factory methods for the services the harness replaces, including the database service, and `HarnessHassette` overrides them. The constructor calls these methods while it builds the tree, so an override uses only the arguments its base method receives and state `HarnessHassette` sets before calling the base constructor; each override returns a `Resource` subclass, so today's bare-mock slots (the ones D6 lists as replaced) become double classes. `HassetteHarness` builds the full service tree through the constructor and starts each requested service with its `depends_on` closure; the harness's own dependency graph and both readiness overrides on `HarnessHassette` (`should_skip_dependency_check` and `wait_for_ready`) are deleted, so each closure starts in production's dependency order; `report_service_failure` stays as the one remaining override. The harness sets the globals through that inner globals layer and no longer holds a token. It stops writing private slots, and so do the shared test fixtures. Breaking for anyone who builds `Hassette` directly and for `hassette.testing` (the `with_*` builders now mean start, and the harness no longer writes private slots), so it needs a `!` title, a `BREAKING CHANGE:` footer, a changelog entry and migration notes; the notes also say that private `_<slot>` reads move to the public accessors (`hassette.state_proxy`, `hassette.scheduler_service`, ...). The core package's review-questions file, which describes the `wire_services()` build order, is updated too. One issue rather than two, because a harness that writes slots can't coexist with a constructor that builds the tree. Closes #2715 as answered. Implements: D1, D2, D6. After: 1, 2. Issue: #4881
4. **`App` accepts substitute classes for its user-facing children**: `api_factory` is generalized to `Api`, `Scheduler`, `Bus`, `StateManager` and `Integration`, and `AppTestHarness` uses it. This unblocks #1331 (`make_app`), which re-sketches its construction seam against this model. Breaking for `App`'s constructor parameters, so it needs a changelog entry and migration notes. `api_factory` is removed rather than aliased (posture: no shims), and since no docs page mentions it, the changelog names its replacement. Implements: D4. After: 1, 3 (item 3 rewrites the harness `AppTestHarness` builds on). Issue: #4882

Applies to all: D1, D7 (TaskBucket factory unchanged). Each issue that changes user-facing surface (3 for building `Hassette` directly and for `hassette.testing`, 4 for `App`'s constructor) updates the matching docs-site pages and docstrings in the same PR (the repo's design-completeness rule). None of the issues touches the frontend.

#2709 (`__new__`-bypass guards) is independent of this plan and can land at any point.
