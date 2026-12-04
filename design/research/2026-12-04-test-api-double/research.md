---
proposal: "Settle the design of hassette's shipped test double for `Api` (today `RecordingApi`): its name, call records, reset semantics, configurable outcomes, parity with the real `Api`, and how its async and sync surfaces share behavior. Covers #1347–#1353 and #1861, and where #2731 sits in the order."
date: 2026-12-04
status: Draft
flexibility: Exploring
motivation: "The Testing API Redesign milestone (tracker #1336) is the Now initiative. Eight open issues each patch one side of `RecordingApi`, a 1104-line class plus about 970 lines of body-copy codegen that grew without a deliberate design. Their plans overlap, and some depend on each other's answers."
constraints: "Pre-v1: clean breaks, no compat shims. Framework whose callers live in other repos."
non-goals: "Broad Home Assistant emulation. A general-purpose mocking framework. Users' own outbound HTTP (to cloud APIs)."
depth: normal
---

# Research Brief: Designing hassette's Test Double for `Api`

**Initiated by**: prior-art research on a framework-shipped fake for its own API client, answered issue by issue for #1347–#1353 and #1861, plus where #2731 belongs in the order.

## Bottom line

- **Most of these issues collapse into one design decision: make the double a subclass of `Api`.** Call it `FakeApi(Api)` and override every public method. Static typing (#1347) then comes for free. The production `ApiSyncFacade` becomes the sync adapter, so the body-copy generator goes away (#1348). Parity (#1352) shrinks to three small checks. HA core makes its doubles this way too (`MockConfigEntry(ConfigEntry)`, `MockEntityPlatform(EntityPlatform)`). The only reason spec 029 gave for rejecting inheritance was "`ApiSyncFacade` needs a real `Api`", and that stops holding once the fake *is* an `Api`.
- **Name it `FakeApi`, keep it one object, and expose it as `harness.api`.** In Meszaros's vocabulary it is a fake with spy capability: it holds working in-memory state and also records calls. No peer splits the call log, configured responses and fake state into separate public objects. respx's router, pytest-httpx's `httpx_mock`, botocore's `Stubber`, Moq's `Mock<T>` and HA's `AiohttpClientMocker` each keep all three on one object. #1347's "wait for the shape" decision resolves to "one object", so the rename can be settled now.
- **#1349: make records frozen, keyword-only snapshots.** Use a frozen, slotted `ApiCall(method, kwargs)`, where `kwargs` is a read-only mapping of deep copies taken at record time, and drop the `args` field. Method-level peers (`unittest.mock`, HA's `ServiceCall`) store references and document the hazard. HTTP-level peers get snapshots for free because the request is already serialized. Hassette's own production `ApiWriteRow` is already `frozen=True, slots=True`.
- **#1353: add `clear_calls()`, and keep `reset()` as the full reset.** Every peer separates "forget calls" from "forget everything": Moq has `Invocations.Clear()` and `Reset()`, `unittest.mock`'s `reset_mock()` keeps `return_value`/`side_effect` by default, and respx's `reset()` clears call stats but keeps routes. No peer offers `since=` checkpoint queries; respx's `snapshot()`/`rollback()` restores state rather than filtering by phase. Drop the checkpoint option and the "keep earlier causal history in failure output" criterion.
- **#1351: one configuration call per method.** It takes a value, an exception instance, a sequence, or a callable, and the call is recorded first, then the outcome applied. This is the same shape as respx `side_effect`, HA `async_mock_service(response=, raise_exception=)` and pytest-httpx `add_response`/`add_exception`/`add_callback`. The three delivery-state exceptions need no new enum: tests pass `CommandNotSentError(...)` etc., as hautomate already does in 63 `AsyncMock` replacements of `Api` methods. Unsupported reads (`get_history`, `get_camera_image`, ...) become usable by configuring an outcome. That also covers **#1861**.
- **#1861: don't add HTTP-level mocking to `AppTestHarness`.** Peers use HTTP-level fakes to test the client itself: stripe-mock's README says it exists so Stripe's SDKs "hit the right URL and send the right parameters". Consumers get method-level doubles (HA's `async_mock_service`). Hassette already tests `Api`'s URL building. Rescope #1861 to "configurable outcomes for reads" (#1351).
- **#1352 is lighter than planned.** It needs (a) a test that every public `Api` member is overridden on `FakeApi` (so none falls through to real transport), (b) pyright's `reportIncompatibleMethodOverride` turned on for the fake's module (it is `"none"` in `basic`), and (c) a ~20-line `inspect.signature` comparison. (c) is needed because pyright accepts `*args, **kwargs` catch-alls: a probe confirmed it passes all four drifts on main today. The planned "canonical supported-method classification" isn't needed.
- **#2731 should follow the redesign, not come first.** Seven of its steps teach the body-copy generator about a third file, and #1348 as recommended deletes that generator. The roadmap already puts Module Boundaries after the testing redesign. Remove #1348's `blocked_by #2731` link and let the redesign produce the module split.

## Current state (verified on main, 9a57d4b0)

- `RecordingApi(Resource)` doesn't subclass `Api`. `App.__init__` hides that with `cast("Api", self.add_child(api_factory or Api))` (`src/hassette/app/app.py:177`). `harness.api_recorder` needs a runtime `isinstance` check (`app_harness.py:408-414`).
- **Signature drift exists today.** Comparing `inspect.signature` on every public `Api` coroutine against `RecordingApi` finds four mismatches: `get_history` (`*args, **kwargs -> list` vs six named params `-> list[HistoryEntry]`), `rest_request` (drops `params`, `data`, `suppress_error_message`), `ws_send_and_wait` and `ws_send_json` (both drop `record`). Another 11 public methods (`get_config`, `get_camera_image`, `get_calendars`, ...) aren't defined at all and fall through `__getattr__` to `NotImplementedError`. The existing parity tests check method names only.
- **Records alias caller data.** `call_service` deep-copies `target` but not `**data`. `turn_on`/`turn_off`/`toggle` copy nothing. `get_calls()` copies the list but not the records (`recording_api.py:903-914`). `ApiCall` is a mutable `@dataclass` with both `args` and `kwargs` (`api_call.py`).
- **Copy policy is an allowlist.** `DEEP_COPY_RECORD_TYPES = frozenset({InputSelectRecord})` decides which helper records get deep copies. `AppTestHarness.seed_helper()` writes into `api_recorder.helpers.helper_definitions[domain]` directly (`app_harness.py:479-486`).
- **`reset()` clears calls, notifier seeds and all helper storage** (`recording_api.py:1090`). hautomate calls `api_recorder.reset()` 29 times for phase isolation.
- **Outcome configuration is monkeypatching.** The docs snippet `docs/pages/testing/snippets/testing_outcome_unknown.py` uses `patch.object(harness.api_recorder, "call_service", AsyncMock(side_effect=...))`, which bypasses recording. hautomate replaces `Api` methods with `AsyncMock` at 63 sites (`call_service` 18, `get_camera_image` 17, `get_state_value` 13, `get_entity` 12). It uses sequences (`side_effect=[CommandNotSentError("ws closed"), None]`, `test_bedtime.py:1164`) and once hand-wraps the recorder to observe state at call time (`test_thermoscura.py:670-677`), which is exactly #1351's hook case.
- **Sync facade.** The production `ApiSyncFacade` is a thin generated wrapper: `task_bucket.run_sync(self._api.turn_on(...))` (`api/sync.py:282`). `RecordingSyncFacade` instead body-copies `RecordingApi` through an AST rewriter (`codegen/.../recording.py`, `recording_transform.py`, `recording_imports.py`: 967 lines). That rewriter imposes authoring rules on `RecordingApi` (no awaiting `self` methods; stub detection). Spec 029 rejected inheritance only because `ApiSyncFacade.__init__` needs a real `Api` (`design/specs/029-recording-facade-codegen/design.md`, "Multiple inheritance for the recording side").

## Peer survey

| Peer | What it is / its name | Call record | Reset vs clear | Outcome config | Parity mechanism |
|---|---|---|---|---|---|
| HA core `async_mock_service` | Registers a fake handler on the real service registry; returns a list | `ServiceCall` with `__slots__`, `data = ReadOnlyDict(...)` (shallow) | None; new list per test | `response=`, `raise_exception=`; appends the call first, then raises or returns | Real `hass.services.async_call` path and schema run; sync variant via `threadsafe_callback_factory(async_mock_service)` |
| HA core `AiohttpClientMocker` | HTTP-level, for integrations' third-party clients | `mock_calls` tuples `(method, url, data, headers)`, by reference | `clear_requests()` clears both responses and calls | `exc=`, `side_effect=` per route | None (HTTP) |
| HA core `MockConfigEntry`, `MockEntityPlatform` | **Subclasses of the real class**, named "Mock" | n/a | n/a | constructor args | Inheritance |
| AppDaemon-Test-Framework | `given_that` / `assert_that` over patched `Hass` methods | `mock` call lists | `given_that.mock_functions_are_cleared()` between phases | `given_that.state_of(...).is_set_to(...)` | Patches the real `Hass` class's methods |
| NetDaemon | Moq on `IHaContext`. V2 shipped `NetDaemon.Fakes` (`RxAppMock : Mock<INetDaemonRxApp>`) | Moq invocations | Moq: `Invocations.Clear()` (calls only, setups kept) vs `Reset()` (everything) | `Setup(...).Returns/Throws` | Interface typing (C#) |
| respx | `Router` / `Route` | `Call(NamedTuple)`: request (serialized), response | `reset()` = "Resets call stats" (routes kept); `snapshot()`/`rollback()` restores routes and calls | `return_value`, `side_effect` (callable, exception, or iterable consumed in order) | `assert_all_called` (on by default for configured routers) |
| pytest-httpx | `httpx_mock` | `httpx.Request` objects via `get_requests()` | per test | `add_response`, `add_exception`, `add_callback`; each response used once unless `is_reusable` | Strict by default: unused responses and unexpected requests fail at teardown |
| botocore `Stubber` | Attaches to a **real client**; queue of expected calls | none stored: `expected_params` checked at call time | `deactivate()` | `add_response`, `add_client_error` | Real client validates request params; responses validated against the service model; `assert_no_pending_responses()` |
| `unittest.mock` | Mock / `create_autospec` | `call_args_list` stores **references**; docs: copying "could cause problems if you do assertions that rely on object identity" | `reset_mock()` keeps `return_value`/`side_effect` unless asked | `return_value`, `side_effect` | `create_autospec`/`spec_set` check call signatures |
| James Shore, Nullables | Production code with `createNull()`; "Configurable Responses" plus "Output Tracking" | `OutputTracker.data` | `tracker.clear()` (returns and empties the data) | Per response type; a list runs out and throws, a single value repeats | "Write a stub of the third-party code, not your code"; Nulled instances get their own tests |
| stripe-mock | HTTP server generated from the OpenAPI spec | n/a | n/a | hardcoded | Generated from spec; README: used to check Stripe's SDKs "hit the right URL", not for app behavior |

Vocabulary (Fowler/Meszaros): a **fake** has a working implementation with a shortcut, a **stub** returns canned answers, a **spy** is a stub that records, and a **mock** carries expectations. `RecordingApi` holds stateful helper CRUD and state-backed reads (fake), returns canned write responses (stub) and records calls (spy). Google's Testing on the Toilet says the fake "should be created and maintained by the person or team that owns the real implementation" and "needs its own tests to ensure that it conforms to the behavior of the real implementation". Hassette owns `Api`, so shipping `FakeApi` fits that guidance exactly.

## Findings and recommendation per issue

### #1347: name and shape

**Peers.** Naming across peers is loose: HA calls fakes "Mock*", NetDaemon shipped "Fakes" made of Moq mocks, botocore says "Stubber". The shape is consistent, though: one object holds the call log, the configured responses and any fake state.

**Recommend.** Use `FakeApi`, as one public object, exposed as `harness.api: FakeApi`, and delete `api_recorder`. `TestApi` is out (pytest collection, per the issue). Subclassing `Api` meets the "statically typed" criterion without a runtime check, and the `cast` in `App.__init__` goes away. `FakeApi.helpers` holds a `FakeHelperClient`, and `FakeApi.sync` holds the production `ApiSyncFacade`. That makes the "consistent async/sync terminology" criterion automatic: there is only one sync class.

**Weighed against the issue.** The owner's comment defers the rename until the redesign settles whether the class stays one object. The peer evidence answers that question, so the rename can land as part of the first redesign PR rather than waiting for the others. Splitting into modules is an internal matter (see #2731).

### #1349: truthful, mutation-safe records

**Peers.** HTTP-level tools snapshot for free because a request is already serialized bytes. Method-level tools store references. `unittest.mock` documents the hazard and leaves copying to the user. HA guards the top level with `ReadOnlyDict`, but nested values stay mutable. Stubber avoids the problem by checking `expected_params` at call time, so it never stores anything. Hassette's production `ApiWriteRow` is a `frozen=True, slots=True` dataclass.

**Recommend.** Use `@dataclass(frozen=True, slots=True) class ApiCall: method: str; kwargs: Mapping[str, Any]`. Build it through one function: bind the call to the method's signature, deep-copy the values, and wrap them in `MappingProxyType`. That gives #1349 its "one central record-construction helper", and every assertion already reads only `kwargs`. Drop `args`: its own docstring says assertions don't check it. If an opaque argument fails `deepcopy`, store the reference and say so in the docstring. That is the one case `unittest.mock`'s identity warning is about. `get_calls()` returns a tuple of frozen records, so no copy is needed. hautomate's `.args` hits are almost all `AsyncMock.await_args`, not `ApiCall`, so the break is small. The planned work is about right. Choose the frozen mapping and skip the "smaller compatible fix", since pre-v1 rules out the shim.

### #1350: helper storage and copy isolation

**Peers.** Fakes own their state behind a small API (Google's `FakeBlogService` keeps a private set; moto keeps per-account backends). None found exposes nested public dicts.

**Recommend.** Put a private `HelperStore` (seed, list, create, update, delete, duplicate rule) inside `FakeHelperClient`, and have `AppTestHarness.seed_helper()` delegate to it. Deep-copy every record on the way in and on the way out (`model_copy(deep=True)`), and delete `DEEP_COPY_RECORD_TYPES`. Helper records are small Pydantic models, so the allowlist saves nothing that matters and fails silently when a new nested field appears. The issue's stateful/reference-model test and HA ID contract vectors go beyond anything a peer ships. Keep them only if exact ID parity is promised in the docs.

### #1351: configurable outcomes

**Peers.** All of them converge on value / exception / sequence / callable per call target, applied after recording (HA `async_mock_service`, `AiohttpClientMocker`). For sequences, a list is consumed in order and errors when it runs out, while a single value repeats (Nullables; respx's iterable `side_effect`; `AsyncMock(side_effect=[...])`). Strictness differs: pytest-httpx and respx fail on unused configuration by default, and Stubber has `assert_no_pending_responses()`.

**Recommend.** Add one method, for example `fake.set_outcome("call_service", CommandNotSentError("ws closed"), None)`. An outcome is a return value, an exception instance, or a callable that receives the frozen `ApiCall` and returns or raises. One outcome repeats; several are consumed in order and raise a clear error when exhausted. The order is: record, then outcome. Callable hooks cover the Thermoscura "observe state at the instant of the call" case. Unsupported methods (`get_history`, `get_camera_image`, `render_template`, ...) still raise `not_implemented` by default, with a message pointing at `set_outcome`. Name the delivery states in docs with the existing exceptions; no enum. One fidelity rule is worth considering: fire-and-forget `call_service` can only raise `CommandNotSentError` in production (hautomate `test_bedtime.py:1608-1611` relies on this). The fake could refuse a configured `CommandRejectedError` there. This is lighter than the issue implies: it is one method and one dispatch point on the shared call path, not a mini-mock framework.

### #1353: observations vs state reset

**Peers.** Moq's `Invocations.Clear()` vs `Reset()`, `unittest.mock`'s `reset_mock()` (configured responses survive by default), respx's `reset()` (calls only), and AppDaemon-Test-Framework's `mock_functions_are_cleared()` all give a calls-only clear. respx's `snapshot()`/`rollback()` is the only checkpoint-like API, and it restores state rather than scoping queries. No peer keeps earlier calls for failure output after a clear.

**Recommend.** `clear_calls()` forgets calls and keeps helpers, notifier seeds and configured outcomes. `reset()` returns the fake to construction state, outcomes included. Update the 29 hautomate `reset()` calls, most of which mean `clear_calls()`. Drop the checkpoint/`since=` option and the causal-history criterion: they are heavier than every peer. The current `reset()` rebinds lists to protect `saved = api.calls` snapshots; immutable records make that unnecessary.

### #1352: signature parity

**Peers.** Parity comes from three sources: inheritance or interfaces (HA `MockConfigEntry`, C# interfaces), wrapping the real object (Stubber, `async_mock_service` on the real registry, `create_autospec`), or generating from a spec (stripe-mock). None runs a hand-written classification table.

**Recommend.** With `FakeApi(Api)`, use three checks:
1. A unit test that every public `Api` attribute is defined in `FakeApi.__dict__`. Otherwise a missed override silently runs real transport code.
2. `# pyright: reportIncompatibleMethodOverride=error` at the top of the fake's module (hassette runs `basic`, where the rule is `"none"`).
3. A small `inspect.signature` comparison of parameter name, kind and has-default per method, with a short explicit exception list.

Check 3 is needed because a pyright probe confirmed that `*args: Any, **kwargs: Any` and a `**data` that swallows `record` both pass the override check. All four drifts on main would slip through on pyright alone. A 15-line version of check 3 found them in this research. Delete `ApiProtocol`, `HelperClientProtocol` and their parity tests: once the fake is an `Api`, `Api` itself is the protocol. Async and sync contracts are then checked from one source automatically, because there is one sync facade.

### #1348: one core for async and sync

**Peers.** unasync codegen (httpcore, elasticsearch-py) exists because I/O code really does differ between sync and async. A fake does no I/O, so that reason doesn't apply. HA derives the sync helper from the async one by wrapping it (`threadsafe_callback_factory`), not by copying it.

**Recommend.** Go a step lighter than the issue's "private sync core plus two thin adapters". Make `FakeApi` an `Api`, and let the production `ApiSyncFacade` (already generated as `run_sync` wrappers) be the sync surface. `HelperClientSyncFacade` wraps `fake.helpers` the same way. Then delete `RecordingSyncFacade`, `_sync_facade.py`, the recording half of the generator (967 lines), `RECORDED_API_METHODS`'s generated origin, and the authoring constraints in `RecordingApi`'s docstring. Sync and async then behave identically by construction, because sync calls run the async fake on the loop, as in production.

**Costs.** `run_sync` refuses to run on the event-loop thread (`task_bucket.py:380-385`), so a test body can't call `harness.api.sync.turn_on()` directly. Sync calls must come from sync app code, which is what the docs snippet `testing_sync_facade.py` does. hautomate has 0 direct `.sync` calls; hassette's own `tests/unit/test_recording_sync_facade.py` (23 tests) would be rewritten to drive a sync app. If that restriction is unacceptable, the issue's sync-core design is the fallback.

### #1861: HTTP-level mocking

**Peers.** HTTP-level fakes serve two jobs: testing the client library itself (stripe-mock for Stripe's SDKs; hassette's own `HassetteHarness.with_api_mock` / `SimpleTestServer`), and testing code against a third party's HTTP API (`aioclient_mock`). For a framework's own API, consumers get a method-level double (`async_mock_service`). Nullables states the rule: configure responses "from the perspective of the dependency's externally-visible behavior, not its implementation".

**Recommend.** Rescope to #1351. The garage_proximity case becomes `set_outcome("get_history", [...entries])` plus `assert_called("get_history", entity_id=..., start_time=...)`. Asserting the exact URL and query string tests hassette's `Api`, which hassette's own suite covers. The issue's description of `AppTestHarness` wiring a bare `AsyncMock` is stale: it wires `RecordingApi` via `api_factory` now. Keep `with_api_mock` as internal (Tier 2) tooling.

### #2731: module split, before or after?

**Recommend after, folded into the redesign.** #2731 is mechanical, but its required codegen changes (a third parsed module, symbol maps, new CLI flag, prek regex) all serve the body-copy generator that #1348 deletes. The redesign produces the split naturally: `api_call.py` (frozen record), a helper-store/fake-helper-client module, an assertions mixin, and `fake_api.py`, each well under 800 lines. Close #2731 into the redesign, or retarget it to "keep the redesigned modules under 800", and remove #1348's `blocked_by` link. The roadmap row for Module Boundaries already says it comes after the testing redesign because the redesign reshapes `recording_api.py`.

## Suggested order

1. **`FakeApi(Api)` with parity checks** (#1347, #1352, #1348): one sketch, because subclassing decides all three. Build it with the frozen `ApiCall` (#1349) so the record type changes once.
2. **`HelperStore`** (#1350): independent once step 1 lands.
3. **`set_outcome`** (#1351, absorbs #1861), then **`clear_calls`** (#1353). The two interact only through "`clear_calls` keeps outcomes".

## Open questions

- [ ] Is losing direct `harness.api.sync.x()` calls from async test bodies acceptable? (This decides #1348's lighter route versus the issue's sync-core route.)
- [ ] Should unused finite outcome sequences fail at harness exit (pytest-httpx's default), or only through an explicit `assert_outcomes_consumed()`?
- [ ] Should the fake enforce the fire-and-forget rule (no `CommandRejectedError` without `wait_for_ack`/`return_response`), or accept any configured exception?
- [ ] Does `FakeApi.__init__` need to bypass `Api.__init__` (which reads `hassette.api_service` and builds real `HelperClient`/`ApiSyncFacade` children)? A short prototype should confirm the subclass constructs cleanly under `FinalMeta` and the harness's mock hassette. No `@final` methods were found under `src/hassette/api/`.
- [ ] Not verified: whether NetDaemon's current (V3/HassModel) docs still recommend raw Moq on `IHaContext`. The `NetDaemon.Fakes` evidence is from V2-era commits; the current claim relies on the 2026-05-30 brief.

## Sources

- Fowler, Test Double: https://martinfowler.com/bliki/TestDouble.html
- Fowler, Contract Test: https://martinfowler.com/bliki/ContractTest.html
- Google TotT, Fake Your Way to Better Tests: https://testing.googleblog.com/2013/06/testing-on-toilet-fake-your-way-to.html
- Google TotT, Increase Test Fidelity by Avoiding Mocks: https://testing.googleblog.com/2024/02/increase-test-fidelity-by-avoiding-mocks.html
- Google TotT, Exercise Service Call Contracts in Tests: https://testing.googleblog.com/2018/11/testing-on-toilet-exercise-service-call.html
- James Shore, Testing Without Mocks (Nullables, Configurable Responses, Output Tracking, Embedded Stub): https://www.jamesshore.com/v2/projects/nullables/testing-without-mocks
- HA core `async_mock_service`, `threadsafe_callback_factory`, `MockConfigEntry`: https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/common.py
- HA core `AiohttpClientMocker`: https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/test_util/aiohttp.py
- HA core `ServiceCall` (`ReadOnlyDict`): https://github.com/home-assistant/core/blob/dev/homeassistant/core.py
- Appdaemon-Test-Framework (`mock_functions_are_cleared`): https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/doc/unittest_example.py
- NetDaemon V2 `RxAppMock : Mock<INetDaemonRxApp>`: https://github.com/net-daemon/netdaemon/commit/4dbb28b6f0aa4ed8c21975c13e415ceff5a066fc
- Moq reset vs `Invocations.Clear()`: https://stakx.github.io/dissecting-moq4/2021/08/20/resetting-a-mock.html
- respx API and source (`reset`, `snapshot`/`rollback`, `Call`): https://lundberg.github.io/respx/api/ and https://github.com/lundberg/respx/blob/master/respx/router.py
- pytest-httpx README: https://github.com/Colin-b/pytest_httpx/blob/develop/README.md
- botocore Stubber source: https://github.com/boto/botocore/blob/develop/botocore/stub.py
- `unittest.mock` docs (`reset_mock`, `create_autospec`, "Coping with mutable arguments"): https://github.com/python/cpython/blob/main/Doc/library/unittest.mock.rst and https://github.com/python/cpython/blob/main/Doc/library/unittest.mock-examples.rst
- pyright configuration (`reportIncompatibleMethodOverride` is `"none"` in basic): https://github.com/microsoft/pyright/blob/main/docs/configuration.md
- stripe-mock README: https://github.com/stripe/stripe-mock
- httpcore unasync script: https://github.com/encode/httpcore/blob/master/scripts/unasync.py
- elasticsearch-py async support via unasync: https://github.com/elastic/elasticsearch-py/pull/1203
