# Design: `make_app`, a lifecycle-free app builder for unit tests

**Date:** 2026-12-20
**Status:** built
**Mode:** sketch
**Issues:** #1331
**Prior art:** design/research/2026-12-04-harness-lifecycle-arrangement/research.md, design/research/2026-12-19-per-app-collaborator-test-seams/prior-art.md

## Summary

App authors who want to unit-test one app method have two choices today: pure functions, or `AppTestHarness`, which starts the whole app lifecycle. The real consumer corpus (hautomate, `tests/helpers.py::bare_app`, called from 27 test files; counts in Assumed) fills the gap by building apps with `cls.__new__`, assigning `AsyncMock`/`MagicMock` doubles to `api`, `bus`, `scheduler`, `states`, `integration`, `hassette`, `logger` and `task_bucket`, and using a hand-written `FakeStore` built on the private `hassette.store._helpers`.

This change adds one public helper, `make_app`, to `hassette.testing`. It returns a real instance of the user's `App` subclass, typed as that subclass, with its config validated against the app's `AppConfig` class, doubles in place of its framework collaborators, and no lifecycle run (`on_initialize` never runs and no child starts).

Since the earlier, abandoned design for this issue (tag `archive/1331-make-app-v1`, history only), construction got cheap and side-effect free: building a `Bus` or `Scheduler` writes nothing to shared services (#4875), no service is read through the root during construction (#4880), and `Hassette` is built in one step with no I/O and no global writes (#4881). Probed on main: building a `HarnessHassette` root and an app on it writes no files and builds every child through `add_child` (costs in Assumed). That is what makes D1's option A possible. The sketch challenge (Finding 1) then put the app on a *started* `HassetteHarness` root instead of a merely constructed one, so the root's lifecycle has one owner (D2).

Homes:
- `make_app` lives in a new module `src/hassette/testing/make_app.py`, exported from `hassette.testing.__all__` next to `AppTestHarness`.
- The `states` and `.sync` adjustments to the default autospecs (D3) live in the same module, private.
- Config validation reuses `make_hermetic_config`, `get_app_config_class` and `synthesize_manifest` from `src/hassette/testing/app_harness.py`, and store seeding reuses `seed_store` the way `AppTestHarness` does.
- The app-failure collection and exit sequence `AppTestHarness` keeps as instance methods (`_collect_failure`, `app_failures`, `_unwind`) move to module-level functions in `src/hassette/testing/app_harness.py` that both `AppTestHarness` and `make_app` call, joining the ones already there (`has_app_ancestor`, `attach_failure_notes`), so the failure contract has one owner (D2). The shared state (the collected failures, and the exit stack the steps unwind) moves into a small collector object both callers own one of, its note text names the caller rather than `AppTestHarness`, and `make_app` hands that collector's sink to `HassetteHarness` as its `failure_sink`.
- Every public plain-`def` method on `Bus`, `Scheduler`, `Integration` and `Api` that returns a `RegistrationHandle` or coroutine is marked with `inspect.markcoroutinefunction` where it's defined, so plain `create_autospec` knows it returns an awaitable (D3). That covers both the methods that call `guard_await` (`src/hassette/utils/await_guard.py`) and the delegates that return another method's handle (the "Shape B delegates" in `src/hassette/bus/bus.py`, such as `on_state_change`, and their `Scheduler` equivalents such as `run_in`). `Api`'s guarded methods live in its mixins (`ApiEntityDataMixin` in `src/hassette/api/entity_data.py`, `src/hassette/api/service_calls.py`), so the check walks each class's full MRO.
- The docs section goes on `docs/pages/testing/` (which tool to use: pure test, `make_app`, or `AppTestHarness`).
- The dogfooding tests for `examples/` apps go under `tests/` next to `tests/integration/test_examples_initialize.py` (D7).

Out of scope (issue non-goals and Posture): replacing `AppTestHarness`, event simulation, task draining, time control, state seeding (stays with `AppTestHarness`), a standalone fake-store package, a pytest plugin.

## Posture

- **Failure handling:** loud. A bad config, an unknown keyword, or a double used in a way the real object forbids raises at the call. No fallbacks.
- **Compatibility:** additive public API, pre-v1. Internal test helpers (`tests/support/factories.make_app`) can be renamed or reshaped freely.
- **Scope:** minimal. #1331's acceptance criteria, with the state-seeding criterion dropped as the issue already records. No pytest plugin, no event simulation, no time control. One ratified exception: D8's removal of `App.__init__`'s unused `parent` parameter.
- **Rollout:** ship outright.
- **Hardening:** project defaults.
- **Altitude:** `build`. One session builds it.

## Decisions

### D1: How does `make_app` construct the app?

**Situation:** `App.__init__` (`src/hassette/app/app.py`) takes a `hassette` root, validates the instance name, builds `Api` (or the private `_api_cls` substitute, which only `AppTestHarness` passes), `Scheduler`, `Bus`, `StateManager` and `Integration` through `add_child`, and builds an `AsyncStore` under `hassette.config.data_dir`. `Resource.__init__` gives the app its logger and a real `TaskBucket`. hautomate skips all of this with `cls.__new__` and assigns attributes, so nothing checks that its fake app matches a real one, and every new attribute `App.__init__` grows is missing from it. Building on a real root is now cheap and side-effect free (Summary). The 12-19 brief found no peer with a per-instance double seam on the app constructor. NetDaemon gets there with constructor DI, and appdaemon-testing and hautomate patch after construction or skip it.

**Deciding factor:** the app under test is a real, fully constructed app, with no test-only seam added to `App`.

**Options:**
- **A:** Build the app on the started `HassetteHarness` root (D2; its `HarnessHassette` has offline doubles, so nothing can reach the outside), construct the app through the real `App.__init__`, then replace the collaborator attributes with doubles. The real children stay in `app.children`, built but never started.
- **B:** Widen `App.__init__`'s private seam from `_api_cls` to a private mapping of child instances. `App.__init__` adopts the given instances instead of building those children, and `make_app` passes doubles at construction.
- **C:** Construct with `cls.__new__` inside hassette and assign every attribute, as `bare_app` does, plus a hassette-side test comparing the attributes `App.__init__` sets with the ones `make_app` sets.

| | A | B | C |
|---|---|---|---|
| Runs the real `App.__init__` (name check, identity, logger, store path) | Yes | Yes | No |
| Test-only code added to `App` | None | A second private seam | None |
| `app.children` matches the attributes | No (real unstarted children, doubles on the attributes) | Yes | n/a (no children) |
| Drift when `App.__init__` grows an attribute | Can't drift | Can't drift | Caught by the comparison test |
| Cost per test | A harness start and stop (Assumed) | Same as A | About 0 ms (no root) |
| What peers do | appdaemon-testing builds the real app object, then patches (`initialize=False`) | NetDaemon: constructor injection, backed by DI | hautomate's `bare_app`; no framework ships it |

**Recommendation:** A, because it gives a real app through the real constructor with nothing added to `App`. The only cost is that `app.children` holds real children the attributes no longer point to. Nothing reads `children` without the lifecycle running, and the lifecycle never runs here.
**Pick B instead if** `app.children` and the attributes must agree, for example if a test should be able to walk `children` and find its doubles. **Pick C instead if** a harness start and stop per test is too slow for suites that build hundreds of apps.
**Reversibility:** easy (private to `make_app`)
**Pinned behavior:** the returned object is an instance of the class passed in, built by its own `__init__`, with no parent and not among the root's children (as under `AppFactory` and `AppTestHarness`), so starting the root never starts the app. `on_initialize` never runs, and the app and every child are still in their initial, not-started status. Lifecycle methods (`start`, `shutdown`, `cleanup`) aren't supported on a `make_app` app, because they act on the real children rather than the doubles. The docs say so and point to calling `on_shutdown` directly or to `AppTestHarness`.
**Ratified:** Chose A (the started `HassetteHarness` root (D2), the real `App.__init__`, then doubles swapped onto the attributes) over B (an instance seam on `App`) and C (`__new__`), to test a real, fully constructed app with no test-only code added to `App`, accepting that `app.children` holds real unstarted children the attributes no longer point to. The sketch challenge (Finding 9) added that lifecycle methods are documented as unsupported on a `make_app` app, rather than adding an instance seam to `App` or a raising guard.

### D2: Is `make_app` a sync function or an async context manager, and are the store and task bucket real?

**Situation:** Two of the app's collaborators only work inside a running loop, on a root that is bound to it. The real `AsyncStore` needs `await initialize()` before use and `await close()` after (probed: it works on an unstarted app and writes `<data_dir>/<app_key>/<instance>/store/store.db`). The real `TaskBucket.spawn` works once the root is bound to the running loop (`Hassette.bind_loop()`), and `run_in_thread` also needs the root's sync executor pool built. A sync function can do neither, so it needs doubles for both. A real root also needs a `data_dir`. A sync function either takes `tmp_path` from the caller or leaves a temp dir behind, while an async context manager can create the dir and remove it on exit, as `AppTestHarness` does. hautomate calls `bare_app` almost entirely from sync fixtures and helpers (Assumed), and runs pytest with `asyncio_mode = "auto"`, so turning those fixtures into `async def ... yield` is a mechanical change. The 12-04 brief recommended an in-memory store double that reuses the real codec, but only because it assumed a sync factory that can't own `initialize()`/`close()`.

**Deciding factor:** the store and task bucket behave as they do in production, with no second store implementation for hassette to keep in step with the real one.

**Options:**
- **A:** `async with make_app(MyApp, config) as app:`. It runs on a started `HassetteHarness`, the same root setup `AppTestHarness` uses, minus starting the app. The harness owns the root's lifecycle: the root is current (`use_hassette`), hassette logger propagation is on for `caplog`, the loop is bound, the sync executor service runs the pool, a failed start unwinds itself, and stop collects unretrieved task failures. `make_app` owns only what the harness doesn't: it builds the app without starting it, opens the real store under a temp `data_dir` (or the caller's `tmp_path`), seeds it from `store=` and closes it, cancels the tasks in the bucket it built (its own reference, not whatever `app.task_bucket` holds by then), and raises the app's own failures at exit the way `AppTestHarness` does (first raised, the rest as notes; attached as notes when the block itself raised). Teardown steps run even when one fails, as in `AppTestHarness`'s exit stack.
- **B:** `app = make_app(MyApp, config)`, sync. The store is an in-memory double that reuses `hassette.store`'s codec and TTL rules, with a contract test against `AsyncStore`. The task bucket is a double that spawns real tasks on the current loop and runs `run_in_thread` calls inline. `data_dir` comes from `tmp_path` or a temp dir nobody removes.

| | A | B |
|---|---|---|
| Store behaves as in production (SQLite, TTL, `type=` reads, `.sync` off the loop) | Yes, it's the real one | Close, via a second implementation and a contract test |
| `store.sync` called on the loop (e.g. an `AppSync` method called directly from an async test) | Raises, as in production (`guard_not_in_event_loop`) | Works |
| Task bucket | Real; a failure in a spawned task fails the test, as under `AppTestHarness` | Double that runs threaded calls inline |
| Deterministic cleanup | Yes, on exit, through the harness's exit stack | Nothing to close, but a temp `data_dir` leaks unless `tmp_path` is passed |
| Migrating `bare_app` call sites (sync fixtures) | Fixtures become `async def` with `yield` | Drop-in |
| Matches `AppTestHarness`'s shape | Yes (`async with`) | No |
| New public classes | None | Store double, if users override with it |
| What peers do | HA core: async fixtures around a real `hass` | appdaemon-testing: sync fixture with mocks; 12-04 brief: in-memory store reusing the codec |

**Recommendation:** A, because the store and task bucket stay the real ones, cleanup has one place to happen, and hassette doesn't carry a second store implementation. The migration cost is mechanical under pytest-asyncio's auto mode.
**Pick B instead if** a sync call is worth a second store implementation, for example if users' unit tests are mostly sync and shouldn't need an event loop.
**Reversibility:** hard once released (the call shape is public)
**Pinned behavior:** the signature is `make_app(app_cls, config, *, tmp_path=None, store=None, start=None, timezone=None)`, mirroring `AppTestHarness`; with `tmp_path`, the store lives there and the caller owns the directory. Inside the block, `await app.store.set(...)`/`get(...)` round-trip as production does, a `store=` seed is readable, and `app.task_bucket.spawn` and `run_in_thread` run their work. After the block, every task the app spawned has been cancelled before the store closed (a task that ignores cancellation outlives the block, and `cancel_all` logs a WARNING naming it), and a temp `data_dir` that `make_app` created is gone. Inside the block the root is current, so app code calling `hassette.utils.date_utils.now()` reads the frozen clock (D5); with overlapping blocks only the newest block's root is current, a documented one-block-at-a-time limit. A task the app spawned that raises, and that nothing still references, fails the test at exit; a failed task the app or test still holds isn't reported, as under `AppTestHarness`. A teardown error never replaces the block's own exception. An `AppSync` method that uses `store.sync` raises the production loop-guard error when called on the loop, and works when run off it (`asyncio.to_thread` or `app.task_bucket.run_in_thread`).
**Ratified:** Chose A (`async with`, real `AsyncStore` and real `TaskBucket`, cleanup on exit) over B (a sync call with in-memory store and inline task-bucket doubles), so the store and task bucket behave as in production and hassette carries no second store implementation, accepting that `bare_app` fixtures become async and `AppSync` methods are tested off the loop, as production runs them. The sketch challenge (Finding 1) then had `make_app` run on a started `HassetteHarness` rather than list its own root setup and teardown steps, so the root lifecycle has one owner shared with `AppTestHarness`, accepting a harness start and stop per test (Assumed) instead of building a root alone. Finding 13 kept `tmp_path=` (as on `AppTestHarness`, and so two blocks can share one store in a restart test) over always owning an internal temp dir, accepting two cleanup rules. Finding 14 accepted as a known limitation that two blocks for the same app on one caller `tmp_path` share one store file, as under `AppTestHarness`, rather than giving each block its own subdirectory.

### D3: What are the default doubles for `api`, `bus`, `scheduler`, `states` and `integration`?

**Situation:** Consumers assert on these heavily. In hautomate: `api.call_service` about 75 assertions (`assert_awaited_once_with`, `side_effect`, `await_args_list`), stubbed `api.get_camera_image`/`get_state_value`/`get_entity` returns, `bus.emit`/`wait_for`/`on_state_change` assertions, `scheduler.run_in`/`run_once` assertions, and about 50 stubbed `states.<domain>.get(...)` reads. `bare_app` uses unspecced `AsyncMock`/`MagicMock`, so a typo or a wrong signature passes silently. Probes on main showed that `unittest.mock.create_autospec(Cls, instance=True)` has three gaps:
- `Bus.on_*` and `Scheduler.run_*` are plain `def`s that return a coroutine, so their autospec results can't be awaited and `await self.bus.on_state_change(...)` raises `TypeError`.
- `StateManager`'s domain access (`states.light`, `states.person`) comes from `__getattr__`, so the autospec raises `AttributeError` on it.
- Every child that sets `.sync` in `__init__` (`Api`, `Bus`, `Scheduler` and `Integration`) has a sync facade the class doesn't show, so the autospec has no `.sync` and an `AppSync` method calling `self.api.sync.call_service(...)` raises `AttributeError`.

What autospec does catch: `scheduler.run_in(fn, 5)` without the required `name=` raises.

**Deciding factor:** a double that rejects a call the real object would reject, so tests fail where production would.

**Options:**
- **A:** Autospec of each real class. The framework marks every method that returns an awaitable from a plain `def` with `inspect.markcoroutinefunction` at its definition, so plain autospec makes those `AsyncMock`s. The adjustments left in `make_app` are: `states.<domain>` and `states[Model]` return autospecs of the domain accessor (`DomainStates`), and each child's `.sync` is an autospec of its sync facade class.
- **B:** Unspecced `AsyncMock`/`MagicMock`, as `bare_app` does.
- **C:** `RecordingApi` for `api` (the `AppTestHarness` double, which records `ApiCall`s), and A for the other four.

| | A | B | C |
|---|---|---|---|
| Wrong method name or signature fails | Yes | No | Yes |
| `await` works on every async-looking call | Yes (the marks) | Yes | Yes (the marks) |
| `states.<domain>` works | Yes (adjusted) | Yes | Yes |
| `.sync` facades work (`AppSync` apps) | Yes (adjusted) | Yes | Yes |
| Stub a read's return (`api.get_entity.return_value = ...`) | Yes | Yes | No (`RecordingApi` reads harness seed state, and there is none) |
| Assertion vocabulary | `unittest.mock` | `unittest.mock` | `ApiCall` records for `api`, mock for the rest |
| Hassette-owned adjustment code | `states` domain access and `.sync` facades; awaitability comes from marks on the real methods | None | Same as A, minus `Api` |
| Helps users' own `create_autospec`/`patch(autospec=True)` on hassette classes | Yes (the marks) | No | Partly |
| What peers do | 12-04 brief: autospec mocks for the light tier | appdaemon-testing's `HassDriver`, hautomate | No peer |

**Recommendation:** A, because it gives specced doubles (the issue's own criterion) in the `unittest.mock` vocabulary consumers already write; the marks and the two remaining adjustments are what make autospec usable on these classes.
**Pick B instead if** the adjustment code isn't worth the signature checks. **Pick C instead if** `api` assertions should read the same in `make_app` and `AppTestHarness` tests.
**Reversibility:** easy for a test that overrides a double; hard for a default once users rely on it
**Pinned behavior:** calling a method the real class doesn't have, or with arguments its signature rejects, raises. `await app.bus.on_state_change(...)`, `await app.scheduler.run_in(..., name=...)` and every other awaited call on these doubles succeed. Outside `make_app`, `create_autospec(Bus, instance=True).on_state_change` (and every other marked method) is an `AsyncMock`, and the real methods still return their `RegistrationHandle`. No public method of `Bus`, `Scheduler`, `Integration` or `Api` that returns a `RegistrationHandle` or coroutine from a plain `def` can be left unmarked: either the mechanism those methods share applies the mark, or a hassette test walks every such method and fails on an unmarked one; that rule, not a count, defines the marked set. The same check covers each child's `.sync` facade appearing in `make_app`'s doubles. `app.states.light.get("light.kitchen")` returns a stubbable value. `app.api.sync.call_service(...)` (and every other child's facade, per D3's Situation) records the call against the facade's real signature.
**Ratified:** Chose A (autospec of each real class, adjusted for awaitable results, `states` domain access and `.sync` facades) over B (unspecced mocks) and C (`RecordingApi` for `api`), so a wrong method name or signature fails as it would in production while keeping the `unittest.mock` assertions consumers already write, accepting a small amount of hassette-owned adjustment code. The sketch challenge (Finding 4) moved the awaitability knowledge out of `make_app` and onto the real methods: each plain-`def` method returning a `RegistrationHandle` or coroutine (the `guard_await` methods and their delegates) is marked with `inspect.markcoroutinefunction` (the stdlib mechanism Django and asgiref use for a `def` that returns an awaitable), instead of `make_app` detecting awaitable-returning methods itself, so the fact lives next to the code it describes and users' own autospecs benefit, accepting a marker attribute on those framework methods. Finding 7 added that an unmarked awaitable-returning method can't ship silently (the mark is applied by the shared mechanism, or a test walks every method), rather than leaving drift to review.

### D4: Is `app.logger` the real logger or a mock?

**Situation:** `Resource.__init__` gives the app a real logger named `hassette.apps.<instance_name>` (`App._get_logger_name`). hautomate replaces it with `Mock()` and asserts on it about 35 times (`logger.warning.assert_called`, `logger.exception.assert_called_once`). pytest's `caplog` is the standard way to assert on real log output, and HA core's tests use it.

**Deciding factor:** fewest doubles. A test of logging uses the logging tool pytest already provides.

**Recommendation:** keep the real logger. A test that wants a mock assigns one (D6).
**Pick "default to a `Mock`" instead if** most app tests assert on log calls and `caplog` is too clumsy for them.
**Reversibility:** easy
**Pinned behavior:** by default, `app.logger` is the logger `App` itself builds, and records reach pytest's log capture.
**Ratified:** Chose keeping the real logger over a `Mock` default, so log assertions use pytest's `caplog` and `make_app` adds no double it doesn't need, accepting that `bare_app` tests asserting on `logger` mock calls assign `app.logger` or move to `caplog`.

### D5: What clock does the app's root run on?

**Situation:** `app.now()` reads the root's clock. `AppTestHarness` uses `ManualClock(start)`, frozen at a start instant (default: now) until the test advances it. hautomate sets `hassette.clock = Clock()`, the wall clock. Time control is a non-goal here, so `make_app` won't offer `advance_time`.

**Deciding factor:** deterministic tests.

**Recommendation:** a `ManualClock` frozen at `start=` (default: now, in the config's timezone), with the same `start`/`timezone` parameters as `AppTestHarness` and no advance API.
**Pick "the wall clock" instead if** app methods under test measure elapsed time between two `now()` calls and a frozen clock would make that read zero.
**Reversibility:** easy
**Pinned behavior:** `app.now()` returns `start` (or the time `make_app` was entered), unchanged across calls.
**Ratified:** Chose a `ManualClock` frozen at `start=` (default now, `timezone=` as on `AppTestHarness`) over the wall clock, for deterministic `now()` readings, accepting that elapsed-time logic between two `now()` calls reads zero and needs `AppTestHarness` time control.

### D6: How does a test override a default dependency?

**Situation:** The issue requires that every default dependency can be overridden explicitly. `bare_app` takes `**overrides` and `setattr`s any name, including app-specific attributes `on_initialize` would set (`announced={}`, `monarch=AsyncMock()`, `accounts=[]`). The `store=` parameter already means a seed mapping on `AppTestHarness`. Assigning a replacement after the call (`app.api = ...`) is an explicit override in the issue's sense; the question is whether the signature also offers one.

**Deciding factor:** the smallest public signature that covers how users actually override, matching `AppTestHarness`'s.

**Options:**
- **A:** Typed keyword-only parameters for each framework dependency: `api`, `bus`, `scheduler`, `states`, `integration`, `task_bucket`, `logger`. `store=` stays a seed mapping, as on `AppTestHarness`, and a test that wants a store mock assigns `app.store` itself. App-specific attributes are set by the test after `make_app` returns.
- **B:** `**overrides`, `setattr` for any name, as `bare_app` does.
- **C:** A, plus `**attrs` for app-specific attributes, each rejected unless the app class already has that attribute.
- **D:** No override parameters. The signature is `config`, `store=` (seed mapping), `start=`, `timezone=` and `tmp_path=`, mirroring `AppTestHarness`. A test configures the default doubles (`app.api.get_entity.return_value = ...`) or assigns a replacement after the call (`app.bus = my_bus`, or `monkeypatch.setattr` for typo safety).

| | A | B | C | D |
|---|---|---|---|---|
| Misspelled framework override fails | Yes (`TypeError`) | No (sets a new attribute) | Yes | Only through `monkeypatch.setattr` |
| Overrides typed in the signature | Yes | No | Yes | n/a |
| Public override parameters to keep | 7 | Open-ended | 7 + `**attrs` | 0 (adding some later is non-breaking) |
| App-specific attributes in one call | No (assign after) | Yes | Only ones the class declares, since instance attributes set in `on_initialize` aren't on the class | No (assign after) |
| `store=` means the same as on `AppTestHarness` | Yes | No | Yes | Yes |
| What peers do | NetDaemon: typed constructor parameters | appdaemon-testing: patch after building | No peer | appdaemon-testing, hautomate: configure or assign after building |

**Recommendation:** D (originally A; the challenge's evidence changed it). hautomate overrides a framework double in a `bare_app` call only about twice and otherwise configures the defaults, so seven public parameters would carry little use, and adding some later is non-breaking.
**Pick A instead if** typo safety on overrides matters more than a small signature. **Pick B instead if** matching `bare_app` exactly matters more than typo safety. **Pick C instead if** app attributes declared on the class are common enough to deserve the one-call form.
**Reversibility:** hard once released (public signature)
**Pinned behavior:** `make_app` takes no per-dependency override parameters; an unknown keyword raises `TypeError`. A double assigned to the app after the call is the one the app's methods use.
**Ratified:** First chose typed keyword-only parameters per framework dependency (A). The sketch challenge (Finding 11) showed that hautomate overrides a framework double in a `bare_app` call only about twice, configuring the defaults instead, so the user chose D (no override parameters; configure the defaults or assign after the call) over A, B and C, to keep the public signature to what `AppTestHarness` already takes, accepting that a misspelled assignment isn't caught without `monkeypatch.setattr`, and that adding override parameters later stays a non-breaking change.

### D7: What happens to the internal `tests/support/factories.make_app`, and where does hassette dogfood the public one?

**Situation:** `tests/support/factories.py` has its own `make_app`, a bare `App`/`AppSync` on an unsealed `make_mock_hassette()`. `tools/check_test_factories.py` lists the name in `SHARED_FACTORIES`. A public `hassette.testing.make_app` with the same name and different behavior makes both ambiguous to read. Its 36 call sites test `App` itself: construction semantics (store path and TTL, `app_dir`, `app_key` and manifest handling, the `_api_cls` seam) with explicit `app_key=`, `app_manifest=` or a configured mock root, and the real children (write recording on the real `Api`, debug-capture levels on `bus.logger`, shutdown reaching `app.children`, the store refusal path). The public helper derives the key and manifest, owns its root, and swaps the children for doubles (D3), so those tests would weaken if moved to it. About 5 sites (three web-route tests, two registry-delegation tests) only need some app instance, and they are sync tests. The realistic place to exercise the public helper is user-shaped app code: `examples/` holds five example apps (`climate_controller`, `motion_lights`, `presence_tracker`, `security_monitor`, `cover_scheduler`) whose only test, `tests/integration/test_examples_initialize.py`, checks that each one starts under `AppTestHarness`.

**Deciding factor:** one meaning per name, and dogfooding that exercises what `make_app` is for.

**Options:**
- **A:** Rename the internal factory to `make_bare_app` (call sites, its `SHARED_FACTORIES` entry, `.claude/rules/test-conventions.md`). No other dogfooding.
- **B:** A, plus method-level unit tests written with the public `make_app` for one or two `examples/` apps, which the docs section points to.
- **C:** A, plus moving the ~5 "any app instance" internal sites to the public `make_app`.

| | A | B | C |
|---|---|---|---|
| Public helper exercised on realistic app code | Only its own tests | Yes | Barely (empty apps) |
| Weakens existing framework tests | No | No | No, but 5 sync tests become async for nothing |
| Docs get a worked example backed by a test | No | Yes | No |
| Extra work | None | A test file or two | Small |

**Recommendation:** B, because it tests the helper on the kind of code users point it at, and the docs example can't silently rot.
**Pick C instead if** hassette's internal tests should share one app builder. **Pick A instead if** the PR should stay to the helper and its docs.
**Reversibility:** easy
**Pinned behavior:** no `make_app` name remains in `tests/support`. At least one `examples/` app has method-level tests that use `hassette.testing.make_app` only through its public signature.
**Ratified:** Chose B (rename the internal factory to `make_bare_app`, and add `make_app` unit tests for one or two `examples/` apps that the docs point to) over renaming alone and over moving the ~5 "any app" internal sites, so hassette dogfoods the helper on user-shaped code and the docs example is test-backed, accepting a test file or two of extra scope.

### D8: Does this change remove `App.__init__`'s unused `parent` parameter (spec 180's KI-001)?

**Situation:** `App.__init__` still takes `parent: Resource | None = None`, but nothing passes it: `AppFactory` never did, and since #4882 `AppTestHarness` doesn't either. `make_app` won't pass it. Removing it is a one-line signature change plus any tests that pass it. It doesn't change `make_app`'s design.

**Deciding factor:** close KI-001 while this PR already reshapes how tests construct apps.

**Recommendation:** remove it here, in its own commit (the original recommendation was to leave it out; the user chose otherwise at ratification).
**Pick "leave it out" instead if** the PR should stay strictly about `make_app` (Posture: minimal scope), with KI-001 left tracked in spec 180.
**Reversibility:** easy
**Pinned behavior:** `App.__init__` has no `parent` parameter. Every app is built with no parent, as `AppFactory` and `AppTestHarness` already do. KI-001 in `design/specs/180-app-child-test-seam/known-issues.md` is set to resolved.
**Ratified:** Chose removing `App.__init__`'s unused `parent` parameter in this PR over leaving it tracked, closing spec 180's KI-001 alongside the change to how tests construct apps, accepting a small change outside #1331's strict scope.

## Assumed

- Building a `HarnessHassette` and an `App` on it does no I/O, writes no files and sets no globals; it takes about 11 ms. Starting a `HassetteHarness` takes about 15–40 ms and stopping it about 20 ms, so about 45–70 ms per `make_app` including the app build (probe on main, 2026-12-20, four runs via `build_harness`). Evidence: `Hassette.__init__` docstring ("Construction does no I/O and writes no global", `src/hassette/core/core.py`), and a probe on main (2026-12-20) that built both and listed an empty `data_dir`.
- `make_app`'s `config` argument works like `AppTestHarness`'s: a mapping validated against the app's config class through `make_hermetic_config`, required to set `instance_name`, and raising `AppConfigurationError` on validation failure. The app key and manifest come from `synthesize_manifest`. Evidence: `AppTestHarness.__init__` and `_setup` in `src/hassette/testing/app_harness.py`.
- The real `AsyncStore` initializes, round-trips and closes on an app that was never started. Evidence: probe on main (2026-12-20).
- `TaskBucket.spawn` runs on the loop once `Hassette.bind_loop()` has run, and `run_in_thread` needs the root's `SyncExecutor` pool built; a started `HassetteHarness` does both (`HassetteHarness.start` in `src/hassette/testing/_harness.py`). Evidence: probe on main (2026-12-20), whose `run_in_thread` on an unstarted root raised "SyncExecutor.submit() called before rebuild_pool()"; `TaskBucket.spawn` in `src/hassette/task_bucket/task_bucket.py`.
- `AppTestHarness` collects app-owned failures through the root's `failure_sink` and raises them at exit; `make_app` reuses that pattern rather than restating it. Evidence: `src/hassette/testing/app_harness.py` (`_collect_failure`, `has_app_ancestor`, exit handling).
- `inspect.markcoroutinefunction` on a `def` that returns an awaitable makes `create_autospec` produce an `AsyncMock` for it, keeps the signature check, and leaves the real method's own behavior unchanged. It does change how callers that check `inspect.iscoroutinefunction` treat it: `TaskBucket.make_async_adapter` (through `is_async_callable` in `src/hassette/utils/func_utils.py`) now awaits a framework method passed as a job or handler (`run_in(self.api.turn_on, ...)`) instead of running it in the thread pool and dropping the coroutine it returned, and users' own `create_autospec` of these classes now gives `AsyncMock`s. Both are fixes, announced in the PR body (Build). Evidence: probe on main with Python 3.12 and 3.14 (2026-12-20); CPython #94912 (the mark's origin, for Django/asgiref).
- Unmarked, `create_autospec` can't await `Bus.on_*` or `Scheduler.run_*` results (they are `def`s returning `Coroutine`), has no `StateManager` domain attributes (`__getattr__`), and has no `.sync` facade (set in `__init__`; the set is in D3's Situation). Evidence: probe on main (2026-12-20); `Bus.on_state_change` in `src/hassette/bus/bus.py`, `StateManager.__getattr__` in `src/hassette/state_manager/state_manager.py`.
- The consumer pattern this replaces is hautomate's `bare_app` and `FakeStore` (`~/source/hautomate/tests/helpers.py`), called once in each of 27 test files, almost all from sync fixtures and helper functions (21 of the 22 call sites whose enclosing function the grep resolved), under `asyncio_mode = "auto"`. Overrides passed to it: `scheduler=` and `bus=` once each, `store=` (a seeded `FakeStore`) five times, app-specific attributes about nine. Evidence: grep of `~/source/hautomate/tests` (2026-12-20).
- The new docs section belongs under `docs/pages/testing/` (`index.md`, `harness.md`, `factories.md`, `time-control.md`, `concurrency.md` exist). User-facing docs changes go through `doc-persona-review` and `doc-accuracy-review` (CLAUDE.md, Before Shipping).

## Build

- [x] Implementation and tests committed
- [x] Docs (`docs/pages/testing/make-app.md`, persona and accuracy reviewed)
- [x] Ship-time challenge
- [x] PR opened as a draft (#4911; it waits on #4909's async/sync rework), its body ending in one `BREAKING CHANGE:` footer: `App.__init__` no longer accepts `parent`; apps are always top-level resources, so drop the argument. The body also says the marked methods now report as coroutine functions, so a framework method passed as a callback is awaited and `create_autospec` of these classes returns `AsyncMock`s.

D8 (removing `App.__init__`'s `parent`) lands as its own commit in this PR, separate from the `make_app` commits.

**Calls made during the build:**
- Child sub-resources get autospecs by walking the real child's public attributes that are its own `children` (`autospec_child` in `make_app.py`), which covers `api.helpers` and `api.sync.helpers` as well as every `.sync`: `create_autospec` misses every resource built in `__init__`, and deriving the set from the real object means a new sub-client can't drift out of the doubles.
- `states` is a small `StatesDouble` wrapper around the `StateManager` autospec that builds `DomainStates` autospecs lazily and caches them per domain and per model, asking the app's real, unstarted `StateManager` which names are domains (so its reserved names and errors aren't copied): building all 63 domain autospecs up front cost about 220 ms per test, and patching the mock's class to intercept `__getattr__` relies on mock internals.
- The entity wrappers' 154 generated service methods are marked too (codegen template, own commit), with the completeness test walking every entity class: they are Shape B delegates of `call_service` with the same autospec gap, and `api.get_entity` returns them. The user chose this at build time over filing an issue.
- `AppTestScope` carries the unwind/finish steps as methods rather than module-level functions taking the collector: the steps share the collector's state (exit stack, reported failures, once-only unwind), and `AppTestHarness.app_failures()` stays public (documented in `harness.md`) by delegating to it.
- Plain-def tests that asserted `not inspect.iscoroutinefunction(...)` on converted methods now check the code object's `CO_COROUTINE` flag, which is what "plain def" means once the method is marked.
- App construction for tests (manifest, hermetic config, the constructor call, the store seed) is one function, `construct_app` in `app_harness.py`, called by `AppTestHarness` and `make_app` (ship-time challenge Finding 6).
- `StatesDouble` falls back to the autospec for any name the real `StateManager` rejects but the autospec has (the mock API), and its own `reset_mock` also resets the domain doubles it handed out; underscore names raise straight away so `copy` can't recurse (ship-time challenge Findings 7 and 8).
- The await-mark check lives in `tests/support/await_marks.py`: it counts `Coroutine`, `Awaitable` and `RegistrationHandle` annotations, and unannotated defs, and `test_make_app.py` runs it over every class `make_app` doubles, so a new sub-client needs no list entry (ship-time challenge Finding 5).
- The docs snippets for `make_app` sit in `docs/pages/testing/snippets/make-app/` with `reportAttributeAccessIssue` off in `docs/pyrightconfig.json`, and the page tells users how to handle the same type-checker report in their own tests: the doubles are mocks typed as the real classes.

## Addendum

**2026-12-20: #4914 (sync registration, spec 182) supersedes D3's marks.** Bus, Scheduler and Integration registration became plain synchronous calls, and the `Api` writes became `async def`, so no public method of those classes returns an awaitable from a plain `def` any more, and `create_autospec` gives each the right mock with no marks. The `inspect.markcoroutinefunction` marks, `tests/support/await_marks.py` and the mark-completeness tests were dropped when this branch merged main. The entity wrappers' generated service methods, which #4914 left as plain `def`s returning `call_service`'s coroutine, are now generated as `async def` instead of marked, following spec 182's D5 treatment of the `Api` writes. `test_make_app.py` checks the remaining invariant: no class `make_app` doubles, and no entity class, has a public plain `def` annotated to return an awaitable. D3's other adjustments (`states` domain doubles, `.sync` facade doubles) still stand, since autospec still can't see them. The PR no longer announces the callback-awaiting change for the framework classes: #4914 shipped it for `Api`, and the entity methods get it here through `async def`.

**2026-12-20: `states` is a `NonCallableMagicMock` subclass, not a wrapper.** The hand-written `StatesDouble` wrapper had to re-provide every mock behavior, and review kept finding gaps (mock API names, copy recursion, `isinstance`, then `in` and iteration, which raised `TypeError` through the `__getitem__` fallback). `StatesDouble` is now a `NonCallableMagicMock` specced on `StateManager`, so the mock API, `copy`, `isinstance` and the container protocols come from mock (`in` is False and iteration empty until `__contains__`/`__iter__` are configured). Its `__getattr__` creates and attaches a `DomainStates` autospec on first access to a name the app's real, unstarted `StateManager` treats as a domain, so domains stay lazy (D3's 220 ms cost) and the real manager still decides which names raise. `states[Model]` is `__getitem__`'s `side_effect`, cached per model. `spec=` drops signature checking, so `StateManager`'s methods are attached from a `create_autospec` of the class with `attach_mock`, which keeps their signature checks and their `mock_calls` recording. This supersedes the wrapper described under "Calls made during the build" and the `__getattr__` fallback bullet there. Prior art: `design/research/2026-12-20-app-states-test-double/prior-art.md`.

**2026-12-21: #4919 builds the collaborator doubles lazily.** Eager `create_autospec` of `Api`, `Bus`, `Scheduler`, `Integration`, their `.sync`/`helpers` children and `StateManager` was most of a `make_app` block's cost, and a test touches two or three methods. `ResourceDouble` (`make_app.py`) is a `NonCallableMagicMock` specced on the real class that builds each attribute on first access: a child resource from `real.children` gets its own `ResourceDouble` (replacing `autospec_child`'s walk, same rule), and a class attribute gets `create_autospec` of a one-member stand-in class, which yields the same double the full autospec would. `StatesDouble` now subclasses it, so `StateManager`'s methods are built on access too instead of grafted from a full autospec. `nox -s benchmarks` times one block (`tests/benchmarks/test_bench_make_app.py`).
