---
topic: "What a test double's recorded API call should describe: the method the app called, or the write Home Assistant received"
date: 2026-12-11
status: Draft
---

# Prior Art: Test-Double Call Vocabulary

## The Problem

Hassette's `Api` has one write primitive, `call_service`, plus sugar over it (`turn_on`/`turn_off`/`toggle`, `notify`, counter `increment`/`decrement`/`reset`) and some distinct writes (`set_state`, `fire_event`, helper CRUD, `delete_entity`). The app-test double (`RecordingApi`, becoming `FakeApi`) records **the method the app called** with raw kwargs. Production telemetry records **the write HA received**: `call_service` with operation `light.turn_on`, a normalized `target` (every value a list, `entity_id` split and lowercased, target-like data keys merged in), and data with `None` values dropped.

So `turn_on("light.x")` and `call_service("light", "turn_on", target={"entity_id": "light.x"})` are the same write to HA, but different records in the double, and users' tests have to guess which spelling the app used. The seam audit (`design/audits/2026-12-11-testing-milestone-seams/api.md`) left this as the open question gating the `Api` write-path rework (#1349, #1351): if the vocabulary is "the write HA received", the double should plug in at one production send step; if it is "the method called", the split is a choice.

## How We Do It Today

- **Double:** `ApiCall(method, args, kwargs)` (`testing/api_call.py`); `kwargs` is documented as "the primary assertion surface". `turn_on`/`turn_off`/`toggle` record under their own names with `{entity_id, domain, **data}`; `call_service` records the raw `target`. Counter helpers already record as `call_service`. The docs state this as a contract: "`turn_on`, `turn_off`, and `toggle` record under their own names, not under `call_service`" (`docs/pages/testing/harness.md:406-407`), with a snippet asserting `assert_not_called("call_service")` after a `turn_on`.
- **Production:** `_call_service` calls `begin_write("call_service", f"{domain}.{service}", target=service_call_target(...), data=service_call_data(...))` (`api/service_calls.py:220-275`; normalization in `api/write_targets.py`). `ApiWriteKind` in `hassette_wire/literals.py` states that the sugar methods "record as `call_service`".
- **Users (hautomate, 49 test files):** literal-string assertions are mostly on `call_service` (≈33) rather than `turn_on`/`turn_off` (≈4), and several tests loop over `get_calls("call_service")` reading `target["entity_id"]` as scalar-or-list (`test_light_flash.py:42-47`).

## Patterns Found

### P1. Record at the primitive (registry/context boundary), after sugar has lowered
**Used by:** Home Assistant core / pytest-homeassistant-custom-component, NetDaemon, botocore Stubber.
**How it works:** The fake sits where the one primitive is exposed. HA registers a handler on the service registry. NetDaemon mocks `IHaContext.CallService`. Botocore intercepts after the client method becomes (operation, params). Sugar never reaches the double, so there is one spelling to match.
**Strengths:** Test refactors between sugar methods don't matter. The record matches what the system received, and the same shape appears in HA's `call_service` events and HA's own debugging story. One path to maintain.
**Weaknesses:** Tests must know the primitive's argument shape. HA stores the user's raw `entity_id` string unless the real schema is passed, so string-vs-list still leaks. NetDaemon dodges that with a typed `ServiceTarget`, but target matching is still hand-written (`It.Is<ServiceTarget>(...)`).
**Example:** https://github.com/home-assistant/core/blob/3a91cf7a4d330a989450493e7a31aa330086b2eb/tests/components/light/test_init.py ; https://github.com/net-daemon/docs/blob/main/docs/user/extensions/scheduling.md
**Read:** HA core `packages/pytest-homeassistant/pytest_homeassistant/common.py` L379-413, `homeassistant/core.py` ~L2955-3010, `tests/components/light/test_init.py` L55-124; NetDaemon `IHaContext.cs`, `EntityTest.cs`, `EnumerableEntityExtensionsTest.cs`, docs `scheduling.md`; botocore `stub.py` L392-420.

### P2. Record the method the app called (sugar), plus a primitive record, with a semantic assertion that checks both
**Used by:** AppDaemon Test Framework.
**How it works:** Each `Hass` method (`turn_on`, `turn_off`, `call_service`, `notify`, `fire_event`) gets its own `unittest.mock` mock. `assert_that(x).was.turned_on()` passes if `call_service` was called with a `*/turn_on` service and the same entity_id, or `turn_on(entity_id, ...)` was called. `called_with(**kwargs)` stays a raw primitive assertion. This is option (C), built by hand.
**Strengths:** Users write intent-level assertions (`turned_on`) that survive switching between `turn_on()` and `call_service()`. The primitive stays available.
**Weaknesses:** The equivalence lives in the assertion code, which has to be extended per sugar method. Only turn_on/turn_off are bridged. `notify` and the others get raw mock assertions only. `ServiceOnAnyDomain` matches by `"/turn_on" in service`, which is a substring check. The either-or failure message reports two failures, and the match on `entity_id=` is a plain string equality, so a list spelling would not match.
**Example:** https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/appdaemontestframework/assert_that.py
**Read:** `assert_that.py` L8-24, L60-125; `hass_mocks.py` L255-290 (clone HEAD, 2025-06-30).

### P3. Don't bother: raw spelling asserted, limitation accepted
**Used by:** HA core's own tests (assert `call.data[ATTR_ENTITY_ID] == "entity_id_val"`), pyscript tests (no recorder; real handlers).
**How it works:** Tests assert on whatever shape they sent. Normalization is left to the schema that real services register, and tests that care pass it.
**Strengths:** No extra machinery. Failures show the real data.
**Weaknesses:** Equivalent spellings are not equal in assertions.
**Example:** see P1 sources.
**Read:** HA `tests/components/light/test_init.py` L55-124; pyscript `tests/test_state.py` L84 (and grep of `tests/` for recorders: none found).

### P4. Normalize in the registry via real schemas (fidelity route)
**Used by:** HA core (real services register `cv.make_entity_service_schema`-style schemas; `async_mock_service(..., schema=...)` accepts one). Opened for `async_call` only. The claim that real services coerce `entity_id` to a list rests on general HA knowledge; I did not open a schema definition.
**How it works:** `async_call` merges `target` into data and then runs `handler.schema(service_data)`. A double that reuses the schema yields one canonical recorded shape.
**Strengths:** Matches the fidelity argument (Google 2024).
**Weaknesses:** Needs a schema per service, which a Python framework without HA's registry doesn't have. The mock's default is `schema=None`, so nobody gets this for free.
**Read:** `homeassistant/core.py` ~L2955-3010; `pytest_homeassistant/common.py` L379-413; secondary: Google fidelity post (intro only).

## Anti-Patterns
- **Assertion bridges that only cover two sugar methods** (AppDaemon `turned_on`/`turned_off`): equivalence silently stops where the author stopped writing it (read in `assert_that.py`). The inference that other methods lack a bridge comes from the `Was` ABC defining only `turned_on`, `turned_off`, `called_with`.
- **Substring service matching** (`ServiceOnAnyDomain`: `'/turn_on' in other`): would also match any service whose name contains the string after a slash only if it begins with it; as written it is loose but works for the common case.
- Google's state-vs-interactions guidance warns that interaction assertions break on refactors. [secondary: only the opening of the post was read; the "breaks on refactor" claim is the post's thesis as I read it, not quoted.]

## Gaps
- **Documented pain about assertions breaking between equivalent spellings:** [no source found]. `gh search issues` on FlorianKempenich/Appdaemon-Test-Framework returned "invalid query / repo not searchable" errors, and exa-search returned only the README. I did not read the issue tracker directly, so absence is unverified, not shown.
- Did not open: respx, pytest-httpx, Node-RED websocket test helpers, an HA entity-service schema definition, or Fowler's article. Nothing above rests on them except the flagged lines.
- NetDaemon's `HaContextMock`/`AppTestContext` helpers: only the `TestHelpers/Extensions.cs` file exists in HassModel.Tests; I did not find a first-party recording double, so the documented test style is Moq on `IHaContext`.
- pytest-homeassistant-custom-component was cloned; only `common.py` L380 was confirmed to carry the same helper. Its README/docs were not read.

## Relevance to Us

- Every peer with a real recording double (HA's `async_mock_service`, NetDaemon's documented Moq-on-`IHaContext` recipe, botocore's Stubber) records **at the primitive, after the sugar has lowered** (P1). Only AppDaemon's test framework records the sugar, and it then needs a hand-written either-or bridge (P2) that covers just two methods and breaks on list spellings — the anti-pattern a per-method double drifts into.
- Hassette's production already does the lowering and normalization the peers rely on (`service_call_target`/`service_call_data`), and goes further than HA's default mock: HA only normalizes string-vs-list when the test supplies the real schema (P4), while hassette normalizes every target unconditionally. A double that records the production description inherits that for free, so hassette can be strictly better than the peers on spelling stability without any assertion-side machinery.
- Hassette's users already lean this way: most of hautomate's assertions are on `call_service`, and production telemetry plus the wire contract already define the record as `call_service`. The double is the outlier.
- Cost: a breaking change to the documented assertion contract (`assert_called("turn_on")`, the `assert_not_called("call_service")` snippet) and to tests that read `target["entity_id"]` as a scalar. Hassette is pre-1.0 and this milestone exists for exactly these breaks.

## Recommendation

**Record the write HA received (P1).** An `ApiCall` should be the same description production builds for telemetry: kind (`call_service`, `set_state`, `fire_event`, `helper_*`, ...), operation (`light.turn_on`), normalized target and data. Sugar methods produce `call_service` records, not records of their own. That resolves the audit's open question toward the seam: the double plugs in at the one production send step and overrides only what HA did, so the record shape can't drift from production.

Do **not** build an AppDaemon-style either-or bridge (P2). Optional and small: let the assertion helpers accept the same shorthand the API does (e.g. `entity_id=` matching against the normalized `target`, a bare string matching a one-element list), reusing `service_call_target` so assertions normalize by the same rule as the write. This is a convenience over one record shape, not a second vocabulary; decide it in the sketch.

Gaps: no documented user pain about spelling-sensitive assertions was found (AppDaemon's tracker wasn't searchable); respx, pytest-httpx and Node-RED helpers weren't opened; HA's real entity-service schemas weren't opened (P4's list-coercion claim is secondary). None of these change the recommendation, which rests on opened code for HA, NetDaemon, AppDaemon TF and botocore.

## Sources

### Reference implementations
- **HA core `async_mock_service`** — https://github.com/home-assistant/core/blob/3a91cf7a4d330a989450493e7a31aa330086b2eb/packages/pytest-homeassistant/pytest_homeassistant/common.py (L379-413; helper used to live in `tests/common.py`, now moved here; same function is vendored in pytest-homeassistant-custom-component `src/pytest_homeassistant_custom_component/common.py` L380). Type: code. **Opened:** yes (cloned, sparse). Takeaway: registers a fake handler for `domain.service` on the real service registry and appends each `ServiceCall` to a list. Records at the primitive (the registry), after the registry has processed the call. Relevance: the closest analogue to a (B) record.
- **HA core `ServiceRegistry.async_call`** — https://github.com/home-assistant/core/blob/3a91cf7a4d330a989450493e7a31aa330086b2eb/homeassistant/core.py (~L2955-3010). **Opened:** yes. Takeaway: `if target: service_data.update(target)` merges target into data, then runs `handler.schema(service_data)` if the service registered a schema, and builds `ServiceCall(domain, service, processed_data, ...)`. So `target={"entity_id": ...}` and `entity_id=` in data are the same recorded call (`call.data["entity_id"]`). Whether a string becomes a list depends on the schema: `async_mock_service` takes `schema=None` by default, so no coercion happens. Relevance: HA normalizes target-vs-data at the registry, but string-vs-list only if the test passes the real schema.
- **HA core light tests** — https://github.com/home-assistant/core/blob/3a91cf7a4d330a989450493e7a31aa330086b2eb/tests/components/light/test_init.py (L55-124). **Opened:** yes (grep). Takeaway: tests assert on `call.data[ATTR_ENTITY_ID] == "entity_id_val"`, the raw value as sent. Nothing hides the spelling. Relevance: HA's own tests accept the limitation and assert on the spelling they sent.
- **AppDaemon Test Framework `assert_that.py`** — https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/appdaemontestframework/assert_that.py (L8-24 `ServiceOnAnyDomain`, L60-125 `WasWrapper`; clone HEAD dated 2025-06-30). **Opened:** yes. Takeaway: `was.turned_on()` is a semantic assertion over two recordings. It runs `call_service.assert_any_call(ServiceOnAnyDomain('turn_on'), entity_id=..., **params)` and `turn_on.assert_any_call(entity_id, **params)`, and passes if either matches. It raises `EitherOrAssertionError` only if both fail. `was.called_with(**kwargs)` is the raw primitive check on `call_service`. Relevance: the only peer that records both the sugar and the primitive and asserts across both.
- **AppDaemon Test Framework `hass_mocks.py`** — https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/appdaemontestframework/hass_mocks.py (L255-290). **Opened:** yes. Takeaway: `MockHandler(Hass, "call_service")`, `"turn_on"`, `"turn_off"`, `"notify"`, `"fire_event"` are each patched as separate `unittest.mock` mocks. There is no normalization from `turn_on` to `call_service`. Relevance: this is (A), one record per method the app called, plus a hand-written bridge in the assertion layer.
- **NetDaemon `IHaContext`** — https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel/IHaContext.cs (L36: `void CallService(string domain, string service, ServiceTarget? target = null, object? data = null)`). **Opened:** yes. Takeaway: the app-facing context interface is the primitive. Entity sugar (`Entity.CallService` in `Entities/Entity.cs` L87, generated `TurnOn()` extensions) lowers into it before the mock boundary. Relevance: the mock sits at the primitive by construction.
- **NetDaemon tests** — https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel.Tests/Entities/EntityTest.cs (L~83-90) and `EnumerableEntityExtensionsTest.cs` (L66-95). **Opened:** yes. Takeaway: Moq `haContextMock.Verify(h => h.CallService("domain","service", It.Is<ServiceTarget>(t => t.EntityIds!.Single() == ...), data))`. Target is matched through a predicate on a typed `ServiceTarget`. Multi-entity calls get `Invocations[0].Arguments[2]` inspected by hand. Relevance: typed target means there is no string-vs-list spelling problem. Matching on target is still manual.
- **NetDaemon docs, scheduling/testing** — https://github.com/net-daemon/docs/blob/main/docs/user/extensions/scheduling.md (L178-200). **Opened:** yes. Takeaway: the documented test recipe is `haContextMoq.Verify(h => h.CallService("light","turn_off", It.Is<ServiceTarget>(s => s.EntityIds!.Single() == "light.living"), It.IsAny<LightTurnOffParameters>()))`. Relevance: users are taught to assert on the primitive call.
- **NetDaemon docs, troubleshooting** — https://github.com/net-daemon/docs/blob/main/docs/user/troubleshooting/call_service.md. **Opened:** yes. Takeaway: tells users to find "the actual service call" by listening for `call_service` events in HA's developer tools. Relevance: the primitive is the debugging ground truth, which supports (B).
- **pyscript tests** — https://github.com/custom-components/pyscript/blob/master/tests/test_state.py (L84 `hass.services.async_register("test","test",handler)`). **Opened:** yes (grepped `tests/`). Takeaway: no call-recording helper. It registers real handlers in HA's test registry and checks results. Relevance: the "don't bother" case; a thin primitive-level fake only.
- **botocore Stubber** — https://github.com/boto/botocore/blob/develop/botocore/stub.py (`_assert_expected_params`, L392-420) and https://docs.aws.amazon.com/botocore/latest/reference/stubber.html. **Opened:** yes (code), docs not read. Takeaway: hooks the `before-parameter-build` event, which runs after the sugar (`client.put_object(...)`) is mapped to an operation name plus a params dict. `expected_params` is matched by exact equality on that dict and rejects extra keys. Relevance: records the primitive operation (B-like), and the assertion is an exact match with no semantic helper.
- **Google Testing Blog, State vs Interactions** — https://testing.googleblog.com/2013/03/testing-on-toilet-testing-state-vs.html. **Opened:** yes (first part via exa-search contents). Takeaway: prefer asserting on the result over asserting on which collaborator methods ran, because the latter breaks when the implementation changes. Relevance: general support for not locking tests to the sugar spelling.
- **Google Testing Blog, Test fidelity / avoid mocks** — https://testing.googleblog.com/2024/02/increase-test-fidelity-by-avoiding-mocks.html. **Opened:** partial (intro only). Takeaway: fidelity is how closely the test's behavior matches production; prefer real or fake implementations over mocks. Relevance: argues for a double that behaves like HA's registry.
- **Fowler, Mocks Aren't Stubs** — https://martinfowler.com/articles/mocksArentStubs.html. **Opened:** no (surfaced in exa-search results only). Cited only as the standard state-vs-behavior verification reference. No claim here rests on it.
