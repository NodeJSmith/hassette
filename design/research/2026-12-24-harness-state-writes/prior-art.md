---
topic: "What an app's own state writes do in a test harness"
date: 2026-12-24
status: Draft
---

# Prior Art: What an app's own state writes do in a test harness

## The Problem

An app under test can write a state (`self.api.set_state`) or delete an entity. With real Home Assistant the write is stored, later reads see it, and a `state_changed` event updates the client's cache and runs handlers. A test tool has to pick how much of that happens, whether the fake server's states are the same thing as the client's cache, and how a test says "this entity changed". Issues: #5035, #1345, #1344.

## How We Do It Today

`AppTestHarness` runs production's bus, scheduler and state cache (`StateProxy`) on a frozen clock, and swaps only `Api` for `FakeApi`. `StateProxy.states` is both the app's cache and what `FakeApi` reads as Home Assistant. An app's `set_state` is recorded and answered but not stored, and sends no event. `delete_entity` removes the entry and sends no event. Tests seed silently with `harness.set_state()` and send events with `simulate_state_change(old_value=, new_value=)`.

A throwaway probe (2026-12-24, on `30079a45c`) kept written states in a separate dict and sent a `state_changed` event per write:

- The existing drain covered the events: both writes' handlers had finished when `simulate_state_change` returned.
- Right after a write, `self.api` read the new value and `self.states` the old one, as in production.
- On a seeded entity, writing `{"a": 1}` and then `{"b": 2}` lost `a`. Both writes and the seed shared one frozen `last_updated`, so production's own-write check (`get_fresh_state`, which compares `last_updated` with `<`) took the cache as caught up and merged from it.

## Per-peer answers

### Home Assistant core (and pytest-homeassistant / -custom-component)
This is the real state machine used in tests, not a fake.
1. App writes are stored, readable at once, and fire `state_changed`. Always. `@callback` listeners run inline during the fire; coroutine listeners are scheduled, so tests call `await hass.async_block_till_done()` (core.py#L990-L1006, #L1062). A write made from inside a listener is stored at once but its event is queued until the current dispatch ends (core.py#L1682-L1709). REST: POST calls `states.async_set`, returns 201 for new and 200 otherwise; DELETE calls `async_remove`, 404 if absent (api/__init__.py#L285-L319).
2. One store on the server. Clients are outside this scope.
3. Old state is inferred. Never set: `old_state=None`. Removal: `new_state=None`; removing an absent entity returns False with no event (core.py#L2396-L2413). Same state and attributes without `force_update`: no `state_changed`; `last_reported` is updated on the existing object and `state_reported` fires (core.py#L2552-L2570). No silent seeding API for live state: tests `async_set` before setting up the thing under test. `mock_restore_cache` seeds a different store (restore-after-restart) with `State` objects.
4. `async_set(entity_id, state, attributes, force_update, context, state_info, timestamp)`; state is `str()`-coerced and validated (core.py#L2466-L2495). No batch setter. `mock_restore_cache` takes a sequence of `State` and asserts no duplicate ids only after loading (common.py#L1369-L1371), so it is not validate-first.
5. `async_mock_service` only appends the `ServiceCall` (optionally returns a canned response or raises): no state change. With a real or demo entity platform loaded, the entity method writes state (homeassistant/components/demo/switch.py#L63-L66).
6. `timestamp or time.time()` (core.py#L2494). Under freezegun/`freezer` successive writes therefore get the same `last_updated` unless the test ticks. Inferred from code, not run. No tie-break exists.

### AppDaemon (runtime; no app test tool shipped)
1. Stored, readable, `state_changed` fires. In a namespace with no plugin the event is scheduled with `loop.create_task` (state.py#L870-L887), so it is asynchronous; the project's functional tests await an `asyncio.Event` set by the callback. No drain helper was seen. With the HASS plugin, `set_state` POSTs, writes the response into the local cache immediately, and does not fire locally: the event is expected back from HA (state.py#L847-L869).
2. AppDaemon keeps its own client cache; HA holds the server copy. The write-through above is the optimistic update.
3. Old state inferred from cache; unknown entity gives `old={"state": None, "attributes": {}}` (state.py#L832-L836). `set_state` merges attributes unless `replace=True`. It does no equal-state suppression of its own before firing (HA does it in the plugin case). Removal: `remove_entity` pops the cache and fires `__AD_ENTITY_REMOVED`; an incoming `new_state: null` from HA does the same and returns before state callbacks (events.py#L233-L240).
4. kwargs/dict; `_silent` only suppresses a log line, not events (state.py#L861-L863). `set_state_simple` is the internal no-event path used when events arrive.
5. Not examined (real HA's job).
6. `last_changed` is stamped from the scheduler clock on every `set_state`, rounded (state.py#L838-L839); identical under a frozen clock by inference.
Testing docs: "Testing plugins involves either connecting to or mocking external systems, so aren't yet covered" (AD/docs/TESTING.rst).

### Appdaemon-Test-Framework
1. Record-only, never stored. `set_state` is a bare mock returning None (hass_mocks.py#L266); `listen_state` too (#L264), so no handler ever runs. No delete handling.
2. One test-owned dict (`mocked_states`) serves `get_state`; app writes never reach it.
3. No "changed" verb. Test seeds with `given_that.state_of(x).is_set_to(...)` and calls the callback by hand with explicit old/new. Maintainer: intentional, the given phase should not trigger anything, "no magic" (issue 24). Reading an unseeded entity raises `StateNotSetError` (given_that.py#L7).
4. Single only: state, attributes dict, optional `last_updated`/`last_changed` datetimes (given_that.py#L79-L96). No validation, no context.
5. Record-only (`call_service`, `turn_on`, `turn_off` mocks).
6. No automatic timestamps.

### appdaemon-testing (nickw444)
1. App's `set_state` is `mock.Mock()` (hass_driver.py#L44): not stored, no events.
2. One driver-owned store behind `get_state`; only the test writes it.
3. `hass_driver.set_state(entity, state, attribute_name=..., previous=None, trigger=None)` fires `listen_state` handlers synchronously. Old inferred unless `previous` given (`previous or ...`, so a falsy override is ignored). Never set: old=None. Equal old/new: returns early, no callbacks (hass_driver.py#L124-L131). Silent path: `with hass_driver.setup():` or `trigger=False`. No removal.
4. One attribute per call; no batch, timestamps or context. The store is a `defaultdict`, so reading an unknown id yields None (and creates it).
5. Record-only.
6. None.
Note the name collision: `hass_driver.set_state` (test side, stores and fires) vs the patched `Hass.set_state` (app side, does nothing).

### NetDaemon, current (HassModel)
No published harness found; the repo's `HaContextMock` is `internal sealed`, a Moq `IHaContext` plus two Rx subjects.
1. `IHaContext` has `GetState` and `CallService` but no state write; writes are service calls, so record-only under a mock.
2. In tests the two are unconnected: `Setup(m => m.GetState(id)).Returns(...)` and `StateAllChangeSubject.OnNext(new StateChange(entity, old, new))` (NetDaemon.HassModel.Tests/Entities/NumericEntityTest.cs#L149-L158 does both). In production, one cache is updated before subscribers are notified (EntityStateCache.cs#L35-L50).
3. Old and new passed explicitly; no suppression or removal semantics in the mock.
4. Typed `EntityState` objects, one at a time.
5. Record-only (`Verify(CallService(...))`).
6. Time is the Rx `TestScheduler`; no state timestamps generated.

### NetDaemon, legacy `NetDaemon.Fakes` (deprecated; read at tag 21.17.0)
1. The mocked `SetState` returns a `HassState` built from the arguments and stores nothing.
2. Two stores, two overloads of one name: `SetEntityState(HassState)` writes `FakeStates` (server side, loaded into the daemon at connect); `SetEntityState(entityId, state, area)` writes `DefaultDaemonHost.InternalState` (client cache) (DaemonHostTestBase.cs#L126-L147). No bug report about it was searched for.
3. `AddChangedEvent(id, from, to)` enqueues an event with explicit old/new; it does not update `FakeStates`. The daemon drops events with a null old or new state (NetDaemonHost.cs, `HandleStateChangeEvent`), so creation and removal do not reach apps.
4-6. Typed/dynamic singles, optional lastUpdated/lastChanged; service calls verified, not applied.

### pyscript
1-3. Tests run real HA (`hass.states.async_set`, then await a handshake queue with a timeout); no fake. Semantics are HA's. `state.set` writes the real state machine and also immediately overwrites its own monitored-variable cache "since it could take a while for the state changed event to propagate"; `delete` does the same (state.py#L321-L327, #L440-L450).
4-6. HA's.

### client-go fake clientset
1. Stored in `ObjectTracker`; later gets see it; watchers get Added/Modified/Deleted over buffered channels (fixture.go `add`). Default, always. Asynchronous: tests wait on handlers or `WaitForCacheSync`. Over 100 unhandled events panics (fixture.go#L298-L301).
2. Separate: tracker is the server, informer store is the client cache fed by List+Watch. This split is the source of the known bugs: writes between List and Watch were lost (#88508 closed stale in 2020, #95372 open from 2020 to 2026, fixed for creates via #135953/#136143); deletions in the same window were then lost (#141528, filed 2026-08, closed; the current code keeps a bounded deletion history).
3. Explicit verbs: Create on existing errors AlreadyExists, Update on missing errors NotFound. Every update bumps the version and emits Modified (no equality check in `add`). Seeding (`NewSimpleClientset(objs...)` calls `tracker.Add`) emits through the same code; it is silent only because no watcher exists yet, and replays to later watchers.
4. Typed objects; lists accepted but added one by one (`addList`), not atomic; the constructor panics on error.
5. No server behaviour: "no server side defaulting, validation, or conversion" (fixture.go, `ObjectReaction` doc).
6. Uses counters (resourceVersion), not time. #133557 asked for object-level ResourceVersion; closed NOT_PLANNED by the triage bot, not by a maintainer decision.
The example test's comment still says the fake "doesn't support resource version" although fixture.go now supports List+Watch with it: the doc lags the code.

### controller-runtime fake client
1. Stored; `Watch` delegates to the tracker's watch (client.go#L444-L464).
2. No client cache of its own in the fake.
3. Same create/update errors; seeding via `WithObjects` before any watcher.
4. Typed objects; seeded objects without a version get the sentinel "999" (versioned_tracker.go#L75-L84); Create with a version set is rejected.
5. No server behaviour; no OpenAPI validation.
6. Counters.
doc.go: "When in doubt, it's almost always better not to use this package and instead use envtest.Environment", and `Generation`/`ResourceVersion` "don't behave properly".

### fakeredis
A modifying command publishes keyspace/keyevent messages to subscribers from the same single store (`_keyspace_notifications`). From the code, key-level ones are not gated on `notify-keyspace-events` (real Redis has them off by default); only subkey ones are.

## Patterns Found

### 1. One authoritative store; a write is visible and emits
- **Used by:** HA core, client-go, controller-runtime, fakeredis, AppDaemon runtime (local namespace).
- **How it works:** app and test writes go through one mutation path that derives old state, stores, and notifies.
- **Strengths:** read-after-write and handler behaviour match production with no extra test steps; old state can't be wrong.
- **Weaknesses:** needs a drain or wait; app writes can re-trigger the app's own handlers (HA queues nested fires and caps the queue).
- **Example:** HA/homeassistant/core.py#L2498-L2614
- **Read:** HA core.py; CG/testing/fixture.go; CR client.go; fakeredis _notifications.py; AD state.py.

### 2. Record-only app writes; test-owned state
- **Used by:** Appdaemon-Test-Framework, appdaemon-testing, NetDaemon current and legacy.
- **How it works:** writes and service calls are mocks to assert on; reads come from what the test seeded.
- **Strengths:** no hidden cause and effect; trivial to implement. ATF's maintainer chose it deliberately for readability.
- **Weaknesses:** an app that writes then reads sees stale data; users asked for auto-triggering (ATF #24, #69).
- **Example:** ATF/appdaemontestframework/hass_mocks.py#L264-L266
- **Read:** the files listed per project above.

### 3. Two distinct test verbs: silent "given" and firing "changed"
- **Used by:** appdaemon-testing (`setup()` / `trigger=False` vs `set_state`), ATF (given only; firing is manual), NetDaemon mocks (`Setup(GetState)` vs `OnNext`). HA and client-go have one verb and get silence from ordering (seed before anyone subscribes).
- **Strengths:** seeding never runs handlers by accident.
- **Weaknesses:** where the two write different places (NetDaemon mocks), a test can deliver an event whose new state reads don't show.
- **Example:** ADT/appdaemon_testing/hass_driver.py#L77-L146
- **Read:** hass_driver.py; given_that.py; NumericEntityTest.cs; HA test_init.py; CG fixture.go.

### 4. Client cache is separate, updated before notify, sometimes written through
- **Used by:** NetDaemon production, client-go informers, AppDaemon, pyscript.
- **How it works:** events feed the cache, then handlers run; AppDaemon and pyscript also update the cache at write time rather than waiting for the echo.
- **Strengths:** handlers always read a cache at least as new as their event.
- **Weaknesses:** a fake that emits events unreliably leaves the cache permanently wrong (client-go #141528); write-through means the cache changes before the event, so it differs from a client that has no write-through.
- **Example:** ND/src/HassModel/NetDaemon.HassModel/Internal/EntityStateCache.cs#L35-L50
- **Read:** EntityStateCache.cs; CG fixture.go and issues; AD state.py#L847-L869; PS state.py#L321-L327.

### 5. Service calls don't move state unless something opts in
- **Used by:** HA `async_mock_service`, ATF, appdaemon-testing, NetDaemon; no smart-home test double read here simulates `turn_on`.
- **How it works:** the call is recorded; behaviour exists only if a real handler or entity is registered.
- **Strengths:** no reimplementation of device semantics.
- **Weaknesses:** tests must push the resulting state change themselves.
- **Example:** HA/packages/pytest-homeassistant/pytest_homeassistant/common.py#L379-L413
- **Read:** common.py; demo/switch.py; hass_mocks.py; hass_driver.py; HaContextMock.cs.

## Anti-Patterns
- Same method name, different store (legacy NetDaemon `SetEntityState` overloads) or different behaviour (appdaemon-testing `set_state` test side vs app side).
- A fake that emits for some mutations but not all, or only to subscribers already attached (client-go: creates fixed first, deletes later).

## Emerging Trends
- Home Assistant core now ships its test fixtures as `packages/pytest-homeassistant`; the community extraction package declares itself broken.
- client-go made its fake more faithful (List+Watch replay, expired-watch errors) after years of flakes.

## Gaps
- Frozen-time behaviour (HA, AppDaemon) is inferred from code; no test was run.
- NetDaemon third-party harnesses: `gh search code "TriggerStateChange IHaContext"` and `"HaContextFake : IHaContext"` returned nothing and an Exa search showed only per-repo helpers; not exhaustive.
- The last published `NetDaemon.Fakes` (22.1.11) has no matching git tag (`git fetch origin tag 22.1.11` failed); 21.17.0 is the newest tag found that contains the source.
- None of the smart-home projects read documents a stated position on validating a batch before applying it; none has a batch state setter besides HA's restore-cache mock.

## Relevance to Us

- **Every smart-home test double records an app's write and stops there**, and one maintainer defends it. Those tools also mock the bus: no handler can run on its own. `AppTestHarness` runs the real bus and cache, so its nearest comparisons are Home Assistant's own tests and client-go's fake, and both store the write and emit.
- **client-go is the closest structural match** (fake server, events, separate client cache). Its long-running bugs came from mutations that didn't reach the cache. The harness has no list/watch gap, because the cache is subscribed before the app exists, but the lesson holds: every path that changes the fake server has to emit or write the cache too.
- **The tools that send events** (Home Assistant, appdaemon-testing) work out the old state themselves. Both treat an entity that was never set as old state `None`. An explicit old value is an override in appdaemon-testing, and unavailable in Home Assistant.
- **An unchanged write sends no `state_changed`** in both Home Assistant and appdaemon-testing.
- **Nobody applies service calls.** Keeping `turn_on` record-only matches every peer.
- **No peer has an atomic or validate-first batch.** #1345's criteria for that go beyond peers. A loop that checks first is cheap; anything more is machinery no one carries.
- **Frozen time:** Home Assistant would give two writes the same `last_updated` under a frozen clock (inferred, not run). It doesn't matter there because no client compares them. Here production's cache does, so stamps have to differ.

## Recommendation

Follow Home Assistant for the app's own writes: one place that stores the state, works out the old one, skips an unchanged write and sends the event, kept apart from the client's cache. Keep a separate silent verb for seeding. Keep service calls record-only. If that is judged too much, record-only plus documentation is what every smart-home test double does, and then `delete_entity` should be record-only too.

## Sources

- HA = https://github.com/home-assistant/core/blob/29df86d38192ac61036682be041ad4151dbd59d6
- AD = https://github.com/AppDaemon/appdaemon/blob/ba41184666848ea198bd6774673d59c257a25e70
- ATF = https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/90515787e200d7fc3ee8affb6fae9ad9852c707e
- ADT = https://github.com/nickw444/appdaemon-testing/blob/19a0cbaf0a15f67ec42cbbe4c1d5a28a3c2c96c4
- ND = https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3
- NDL = https://github.com/net-daemon/netdaemon/blob/21.17.0 (legacy v2 fakes)
- PS = https://github.com/custom-components/pyscript/blob/f627d49fc0d171ce709696c3cdee238493a2f868
- CG = https://github.com/kubernetes/client-go/blob/cd977426cd2cf215e1437a2976dbba3e62e8ed29
- CR = https://github.com/kubernetes-sigs/controller-runtime/blob/2d47743cb31c055d319b7d84e71babc85a0b52e6


| Source | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| HA/homeassistant/core.py#L2388-L2614 | code | yes | One state machine: set/remove, no-op suppression, timestamps | high: the behaviour being imitated |
| HA/homeassistant/components/api/__init__.py#L240-L319 | code | yes | REST POST/DELETE go straight into the state machine | high |
| HA/packages/pytest-homeassistant/pytest_homeassistant/common.py#L379-L413, #L1344-L1377 (plus patch_time.py, README.md) | code | yes | Mock services are record-only; restore cache is a separate seeded store | high |
| HA/tests/components/api/test_init.py#L221-L244, HA/tests/test_core.py#L1779 | tests | yes | Same-state POST yields zero events; force_update yields one | high |
| https://github.com/MatthewFlamm/pytest-homeassistant-custom-component | README | yes | It now says it is broken and points to core's `pytest-homeassistant`; it was extracted from core's fixtures, so no separate state behaviour | low |
| AD/appdaemon/state.py#L789-L896, AD/appdaemon/events.py#L233-L246, AD/appdaemon/plugins/hass/hassplugin.py#L858-L915 | code | yes | Runtime write/cache/event behaviour | high |
| AD/tests/functional/test_state.py, AD/tests/conftest.py, AD/docs/TESTING.rst | tests/docs | yes | No app test harness; plugin testing "aren't yet covered" | medium |
| ATF/appdaemontestframework/{given_that.py,hass_mocks.py} | code | yes | Seeded dict store; app writes and listeners are pure mocks | high |
| https://github.com/FlorianKempenich/Appdaemon-Test-Framework/issues/24 and /69 | issues | yes | Not firing callbacks on seeding is intentional; event triggering requested, project called unmaintained | high |
| ADT/appdaemon_testing/hass_driver.py | code | yes | In-memory store with firing `set_state` and silent `setup()` | high |
| ND/src/HassModel/NetDaemon.HassModel.Tests/TestHelpers/HassClient/HaContextMock.cs, ND/src/HassModel/NetDaemon.HassModel/Internal/EntityStateCache.cs#L35-L50 | code | yes | Internal Moq mock; production cache updated before subscribers | high |
| NDL/src/Fakes/NetDaemon.Fakes/{HassClientMock.cs,DaemonHostTestBase.cs}, NDL/src/Daemon/NetDaemon.Daemon/Daemon/NetDaemonHost.cs | code | yes | A published fake with two state stores | high |
| https://www.nuget.org/packages/JoySoftware.NetDaemon.Fakes | package page | search text only | That package is deprecated | low |
| PS/custom_components/pyscript/state.py#L283-L328, PS/tests/test_function.py | code/tests | yes | Real HA in tests; write-through of its own cached value | medium |
| CG/testing/fixture.go#L298-L530, #L569-L800; CG/examples/fake-client/main_test.go | code | yes | Server tracker plus watch; informer cache separate | high |
| https://github.com/kubernetes/kubernetes/issues/88508, /95372, /135953, /141528, /133557; PR /136143 | issues | yes | Years of races between fake writes and the client cache | high |
| CR/pkg/client/fake/{doc.go,client.go,versioned_tracker.go} | code | yes | Documented limits, "almost always better not to use this package" | medium |
| https://github.com/cunla/fakeredis-py (fakeredis/_socket/_notifications.py, commit c7ffee2) | code | yes | A write publishes to subscribers | low |
