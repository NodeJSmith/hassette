---
proposal: "Settle how AppTestHarness lets a test arrange state and API doubles before the app starts (#1330), how it enforces a single-use lifecycle (#1338), and how app authors unit-test an App without the runtime (#1331), using peer test harnesses as evidence. Decide whether #1861's HTTP-level mocking is still needed."
date: 2026-12-04
status: Draft
flexibility: Exploring
motivation: "App startup code (on_initialize) reads entity state, helpers, the store, history and restored entity values, but the harness starts the app before the test can arrange any of it except the store. After exit, the harness keeps working and leaks a process-global lock. hautomate works around both by hand-rolling bare_app (26 call sites in 27 files) and by using the internal HassetteHarness."
constraints: "Pre-v1: clean breaks, no compat shims. Framework whose callers live in other repos."
non-goals: "Full Home Assistant emulation. Making HassetteHarness or StateProxy public. A pytest plugin."
depth: normal
---

# Research Brief: Harness Lifecycle and Pre-Start Arrangement

**Initiated by**: prior-art research for #1330, #1338, #1331 and #1861. Builds on `design/research/2026-05-30-test-tooling-prior-art/research.md` and doesn't repeat it. Its Pattern 9 covers seeding without firing callbacks once the app is running. This brief covers what happens before the app starts.

## Bottom line

- **#1330: use a staged start with auto-start as the default.** Usage would be `async with AppTestHarness(App, config, autostart=False) as h:`, then arrange, then `await h.start()`. The plain `async with` path stays unchanged. Peers split by what is being arranged:
  - **World state goes into a running fake runtime before the unit under test starts.** Home Assistant's `hass` fixture is already running when a test calls `hass.states.async_set` / `mock_restore_cache` and only then `async_setup_component`. appdaemon-testing offers `automation_fixture(..., initialize=False)` and the test calls `app.initialize()` itself.
  - **Doubles are injected before start.** NetDaemon sets up its fakes before `new App(ctx, scheduler)`. FastAPI's `dependency_overrides` is filled before `with TestClient(app)`.
  - **Why staged rather than the alternatives.** Hassette's seeding methods (`set_state`, `seed_helper`, `freeze_time`) need live objects: the StateProxy lock, the app's `RecordingApi`, the exit stack. Constructor arguments would mean copying each method as buffered data and replaying it. No peer passes a setup callback to a context manager. Appdaemon-Test-Framework's "callback" is just the pytest fixture body, which runs before `initialize()`.
- **API arrangement: add per-method stubs to `RecordingApi`. Don't make the double replaceable.** Something like `h.api_recorder.stub("get_history", return_value=...)` that still records the call. appdaemon-testing works this way: every API method is a configurable `Mock`, and `get_state` reads the driver's state dict. NetDaemon's example fake raises `NotImplementedException` for unsupported calls, as `RecordingApi` does. No peer swaps the whole API object while keeping write recording. #1330's "configure *or replace* the API double" asks for more than peers need.
- **#1861 is subsumed. Close it once #1330 lands.** None of AppDaemon, NetDaemon or Appdaemon-Test-Framework mocks HTTP under the API object. HA's contributor guide says to mock the library your code calls, not Home Assistant. The three garage_proximity tests that assert `GET /api/history/period/...` are testing hassette's URL building, not the app. A recorded `get_history(entity_id, ...)` stub covers what the app actually does.
- **#1338: make the harness single-use with four states: CREATED → ARRANGING → RUNNING → CLOSED.** The stdlib docs say most context managers are single use. httpx (`"Cannot reopen a client instance, once it has been closed."`), `asyncio.TaskGroup` and `asyncio.Timeout` all enforce this with a small state enum. The issue's six named states are heavier than needed:
  - A failed entry collapses into CLOSED.
  - "Closing" is just CLOSED set at the top of `__aexit__`.
  - Once re-entry is impossible, the stale-`_time_patcher_registered` fix from the issue comment isn't needed.
- **#1330 is wrong on one point: time control must work during ARRANGING.** It says time-control methods called before startup should fail. Appdaemon-Test-Framework documents `given_that.time_is(...)` before `initialize()` for exactly this case, and NetDaemon calls `testScheduler.AdvanceTo(...)` before constructing the app. `freeze_time` needs only the exit stack, so it already works in ARRANGING. Only `simulate_*`, task draining and job triggering should be refused before start.
- **The new gap (restored entity values) fits the same window.** HA's `mock_restore_cache(hass, [State(...)])` has to run before setup. Hassette's `HarnessIntegrationService` keeps entities in memory, and they are read when the app's declarations commit, which happens after `on_initialize`. So `h.seed_restored(key, value, attributes=...)` during ARRANGING looks feasible (inferred, see Open Questions).
- **#1331: ship a small sync `make_app(App, config, **overrides)`, as a separate tool from the staged harness.** Peers do keep two tiers:
  - Django ships `RequestFactory` ("does not support middleware") next to its test `Client`.
  - HA allows direct unit tests of pure logic.
  - appdaemon-testing builds a real app with mocked framework methods and no `initialize()`.

  The doubles peers ship are minimal: one driver of mocks (appdaemon-testing), or nothing at all (NetDaemon, HA). #1331's "one bounded state shape" therefore goes past peers and can be dropped or deferred. An unstarted `AppTestHarness` isn't a substitute: hautomate's light tests are sync and assert on mocks (`bus.wait_for`, `scheduler.run_in`, `api.call_service`), which a real bus and scheduler don't record.

## Findings

### 1. Which arrangement shape peers converge on, and why

| Peer | Shape | How state gets in before start |
|---|---|---|
| Home Assistant / `pytest-homeassistant` | Staged: the running `hass` fixture, then arrange, then `async_setup_component` / `hass.config_entries.async_setup` | `hass.states.async_set`, `MockConfigEntry.add_to_hass`, `mock_restore_cache` (writes `hass.data[DATA_RESTORE_STATE]` before entities restore) |
| appdaemon-testing | Auto-initialize by default; `initialize=False` hands the test an uninitialized app | `with hass_driver.setup(): hass_driver.set_state(...)` (no callbacks fire), then `app.initialize()` |
| Appdaemon-Test-Framework | Fixture body runs before `initialize()` ("Pre-initialization setup") | `given_that.state_of(...)`, `given_that.time_is(...)`, `given_that.passed_arg(...)` inside the `@automation_fixture` function |
| NetDaemon | Construction is start; arrange the fakes first | `testScheduler.AdvanceTo(...)`, then `new CronSchedulingApp(haContextMock.Object, testScheduler)`; user-written `HaContextMockImpl.EntityStates` |
| FastAPI / Starlette | Configure the app object, then `with TestClient(app)` runs lifespan; without `with`, lifespan doesn't run | `app.dependency_overrides[dep] = override` |

**The convergence:** the arrange/start boundary is always explicit, and the default path hides it. HA and appdaemon-testing are the closest fit. Both keep a running fake runtime, let the test write into it, then start the unit under test. Constructor or pre-entry config (NetDaemon, FastAPI) works where the arrangement is itself a dependency object. Hassette's equivalent is a `RecordingApi` stub, which belongs to the app that exists in ARRANGING.

**Implications for hassette (verified in `src/hassette/testing/app_harness.py`):**
- `_setup` already has the window: it constructs the app with `api_factory=RecordingApi`, seeds the store, then calls `start(app)`. A staged start ends `__aenter__` before `start(app)` and moves the rest into `start()`. `h.app` and `h.api_recorder` exist during ARRANGING.
- `store=` already seeds before start, so #1330's "arrange cache values" criterion is met today. Should the store also get an ARRANGING-phase method? That is a "one way to do it" call (Open Questions).
- Exiting from ARRANGING without starting should tear down cleanly. It is the "constructed, never started" case, and HA tests that never set up an integration are routine. Calling `start()` twice should raise, as `TaskGroup` does with "has already been entered".

### 2. Reuse and re-entry

- **Python's own convention:** the `contextlib` docs say most context managers "can only be used effectively in a with statement once... attempting to use them a second time will trigger an exception or otherwise not work correctly", and advise creating them in the `with` header.
- **Libraries that enforce single use:** httpx's `ClientState` has UNOPENED / OPENED / CLOSED, plus "Cannot open a client instance more than once." and "Cannot reopen a client instance, once it has been closed." `asyncio.TaskGroup` raises "has already been entered" / "has not been entered". `asyncio.Timeout` has a `_State` enum and raises "Timeout has already been entered". `asyncio.Runner` raises "Runner is closed".
- **The reusable counter-example:** Starlette's `TestClient.__enter__` rebuilds every per-run object (portal, streams, lifespan task) on each entry, so it can be reused. Hassette's harness carries a process-global `FREEZE_TIME_LOCK`, an app instance and patchers. No peer gets anything from reusing a harness, because HA and pytest fixtures are function-scoped and built fresh for each test.
- **What this means for #1338:** one `_phase` enum checked in one place, in `app`/`require_harness` and in the mixins' entry points. Set CLOSED at the top of `__aexit__` and in the failed-entry path. Errors follow httpx's style: "AppTestHarness can only be used once; create a new one". This is lighter than the issue's state list. Neither the `_release_freeze_time` field reset nor "clear references in finally" is needed for correctness once re-entry raises, though dropping references is cheap.

### 3. Constructing an app in isolation, and the doubles peers ship

| Peer | Isolation mechanism | Doubles shipped |
|---|---|---|
| NetDaemon | Constructor DI (`IHaContext`, `IScheduler`), so plain `new` works | None from the framework. Users write `Mock<IHaContext>` or a hand-rolled `HaContextMockImpl` (dict of states and a list of service calls). Rx `TestScheduler` comes from Microsoft. |
| appdaemon-testing | `automation_fixture(App, initialize=False)` builds `App(mock_ad, ...)` with `hassapi.Hass` methods monkey-patched class-wide | One `HassDriver`: about 20 `Mock`s and a state dict |
| Home Assistant core | Bare objects plus attribute assignment in core's own tests (`entity = RestoreEntity(); entity.hass = hass`), always with a real `hass` | None for isolation; the real runtime is the double |
| Django | `RequestFactory` builds the input and the test calls the view directly, without middleware | The factory only |

**What peers agree on:** a light tier exists and is officially supported, and its doubles are generic mocks rather than a set of hand-built fakes. hautomate's `bare_app` (`tests/helpers.py`) is appdaemon-testing's `initialize=False` written against hassette's private internals: `cls.__new__`, `task_bucket`, and a `FakeStore` that imports `hassette.store._helpers`.

**A hassette-owned `make_app` should:**
- validate a dict or an `AppConfig` through the existing hermetic config path,
- return the concrete type,
- default `api`/`bus`/`scheduler`/`integration` to `create_autospec` mocks,
- accept `**overrides`. hautomate sets app-own attributes that `on_initialize` would set (`announced={}`, `monarch=AsyncMock()`, `accounts=[]`).
- **Store:** use an in-memory double that reuses the real store's codec. Hassette owns it and guards it with a contract test against `AsyncStore`, so users stop importing private helpers. A real `AsyncStore` would need async `initialize()`/`close()`, which a sync factory can't own.
- Add a hassette-side test that compares the attributes `App.__init__` sets with the ones `make_app` sets. This keeps `__new__`-style construction from drifting.

**Usage counts in hautomate's `bare_app` tests:**
- `api.call_service`: 86 call sites
- `store.get/set`: 80
- `bus.emit/wait_for`: 47
- `scheduler.run_in/run_once`: 26
- `states.<domain>`: about 40

### Where the issue bodies are heavier or lighter than peers

| Issue | Heavier than peers | Lighter than peers / missing |
|---|---|---|
| #1330 | "Replace the API double": per-method stubs are enough. "Time control before startup fails": peers allow it. | Leaves out restored-entity seeding (HA's `mock_restore_cache`). |
| #1338 | Six named states; four are enough. | — |
| #1331 | "One bounded state shape": no peer ships one. Every dependency "useful specced": autospec is enough. | — |
| #1861 | The whole issue: no peer mocks HTTP under the app's API object. | — |

## Open Questions

- [ ] Does `StateManager`'s domain access (`states.light`, `states.person`) survive `create_autospec`, or does `make_app` need a `MagicMock(spec=...)` variant? Not checked.
- [ ] How should `seed_restored` find a seed's `Declaration`? `HarnessIntegrationService._entities` holds `CommittedEntity(declaration, state)`, but the app hasn't declared anything during ARRANGING. Matching by key at commit time is the likely route. Unverified.
- [ ] Does `_safe_app_shutdown` tolerate an app that was constructed but never started (exit from ARRANGING)? Not checked.
- [ ] Store seeding: keep the `store=` constructor argument as the one way, or move it to an ARRANGING method so that all arrangement is methods? This is a taste call.
- [ ] Is `autostart=False` the right spelling, or a separate classmethod or constructor? No peer evidence either way. appdaemon-testing uses a boolean (`initialize=False`).
- [ ] #1346's triage comment says #1330, #1338, #1342 (per-harness time control) and #1346 (drain semantics) should be sketched together. This brief covers only the lifecycle and arrangement half.

## Recommendation

Sketch #1338 and #1330 as one ledger:
1. The phase enum and single-use checks.
2. ARRANGING with `autostart=False` and `start()`.
3. `RecordingApi.stub()`.
4. `seed_restored`.

Order 1, then 2, then 3 and 4 in parallel. Close #1861 as subsumed once the garage_proximity history tests pass on `stub("get_history", ...)`. Treat #1331 as an independent, smaller issue: `make_app` plus a store double, with no state builder. Confidence is high on the shape (several peers, primary sources) and medium on the restore-seeding mechanics (inferred from code, not prototyped).

### Suggested next steps
1. `/mine-sketch` a ledger covering #1338 + #1330 (+ #1342/#1346 if you want the redesign as one piece).
2. Before ratifying, prototype `seed_restored` against `HarnessIntegrationService` to settle how the declaration is matched.
3. Rescope #1331's acceptance criteria (drop the state builder; name the store double), and close #1861 with a pointer to #1330.

## Sources

- HA contributor testing guide ("Test through Home Assistant", "Mock the library your integration uses, not Home Assistant"): https://contributors.home-assistant.io/core/development/tests/
- HA `pytest-homeassistant` package (supersedes pytest-homeassistant-custom-component): https://github.com/home-assistant/core/tree/2026.12.0b3/packages/pytest-homeassistant
- HA `mock_restore_cache`: https://github.com/home-assistant/core/blob/50e9398a95746f3b4bc96380a4201dec4fc6da20/packages/pytest-home-assistant/pytest_homeassistant/common.py
- HA restore-state tests (bare `RestoreEntity()` + `entity.hass = hass`): https://github.com/home-assistant/core/blob/c4d3ca92/tests/helpers/test_restore_state.py
- HA config entry double-setup guard (`OperationNotAllowed ... already loaded`): https://github.com/home-assistant/core/blob/dev/homeassistant/config_entries.py
- pytest-homeassistant-custom-component deprecation notice: https://github.com/MatthewFlamm/pytest-homeassistant-custom-component/
- appdaemon-testing docs (`hass_driver.setup()`): https://nickwhyte.com/appdaemon-testing/
- appdaemon-testing `automation_fixture(..., initialize=True)` source: https://github.com/nickw444/appdaemon-testing/blob/master/appdaemon_testing/pytest/__init__.py
- Appdaemon-Test-Framework README ("Pre-initialization setup", `given_that.time_is`): https://github.com/HelloThisIsFlo/Appdaemon-Test-Framework
- NetDaemon scheduler unit testing (`AdvanceTo` before `new App(...)`): https://netdaemon.xyz/docs/user/extensions/extensions_scheduling/
- NetDaemon example fake context: https://github.com/net-daemon/awesome_netdaemon/blob/main/NetDaemonApps.Test/TestUtils/HaContextMockImpl.cs
- FastAPI testing lifespan: https://fastapi.tiangolo.com/advanced/testing-events/
- FastAPI dependency overrides: https://fastapi.tiangolo.com/advanced/testing-dependencies/
- Starlette `TestClient.__enter__`: https://github.com/encode/starlette/blob/master/starlette/testclient.py
- httpx `ClientState` and reopen errors: https://github.com/encode/httpx/blob/master/httpx/_client.py
- CPython `asyncio.TaskGroup` / `Timeout` / `Runner` guards: https://github.com/python/cpython/blob/main/Lib/asyncio/taskgroups.py, https://github.com/python/cpython/blob/main/Lib/asyncio/timeouts.py, https://github.com/python/cpython/blob/main/Lib/asyncio/runners.py
- `contextlib` "Single use, reusable and reentrant context managers": https://docs.python.org/3/library/contextlib.html#single-use-reusable-and-reentrant-context-managers
- Django `RequestFactory`: https://docs.djangoproject.com/en/5.2/topics/testing/advanced/
