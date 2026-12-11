# Seam audit: state (StateManager, StateProxy, DomainStates, STATE_REGISTRY, declared-entity restore, harness seeding)

Repo HEAD audited: `fd9572550` (main).

## 1. Verdict

**CLEAN, high confidence.** Production state has one authoritative store per entity, derived caches that check themselves on every read, and real production entry points for both pre-start arrangements (the initial snapshot and `open_store()`). The #1517 class of bug is the harness making up `last_updated` values that break a contract production rightly depends on. That fix belongs in test tooling, but #1517 as written is too narrow (see section 2).

## 2. Seams found

### No production seam. One test-tooling root cause that #1517 understates

**What production assumes.** `last_updated` is the version key for an entity in two production layers. Both follow Home Assistant's contract: `last_updated` moves forward whenever the state or attributes change.

- `StateProxy.apply_state_change` drops an event whose `last_updated` is older than or equal to the cached one (`src/hassette/core/state_proxy.py:356`, `_is_older_or_equal_state` at :702-713). A sync merge also keeps the baseline dict when it is the same age or newer (:615).
- `DomainStates._validate_or_return_from_cache` returns the cached typed model when `last_updated` matches, without comparing content (`src/hassette/state_manager/state_manager.py:143-144`).

Both are correct for real HA data. Cache invalidation is derived, not pushed: every read compares against the raw dict, so no invalidation hook is missing. Rebuilding the cache by hand isn't needed and wouldn't be the right fix.

**What the harness does.** It fabricates `last_updated` with no ordering source:

- `set_state` stamps the constant `EPOCH_TIMESTAMP` on every seed (`src/hassette/testing/app_harness.py:495-504`). It writes `proxy.states[entity_id]` directly (`src/hassette/testing/_harness.py:270`), skipping the ordering check, the journal and the generation fence.
- `simulate_state_change` builds states through `make_state_dict`, which stamps `date_utils.now()` (`src/hassette/testing/_factories.py:169`). Under `freeze_time`, `now()` returns the same instant every time.

**#1517's root cause, confirmed by probe** (`probes/state_stale_view.py`, run on main). Two `set_state("sensor.temp", ...)` calls both stamp the epoch. The second call's raw dict lands in the proxy, because seeding skips the ordering check, but the `DomainStates` fast path matches the epoch and serves the first model:

```
view1 71.0 get1 71.0
view2 71.0 get2 72.0 raw2 72.0
```

`self.states.get()` reads 72.0 and `self.states.sensor["temp"]` reads 71.0 in the same test. `StateManager.get()` and `states[Model]` don't use the cache (`state_manager.py:452`, :480-485).

**A sibling bug #1517 doesn't mention.** Two `simulate_state_change` calls for the same entity under one frozen instant get equal `last_updated` values. Production `StateProxy` correctly drops the second one as out of date:

```
after two frozen simulations: raw 73.0 view 73.0     # second simulation sent 74.0
```

The handler receives an event whose `new_state` is 74.0 while `self.states` still says 73.0. This bug sits at the proxy layer, not the cache, so #1517's option 2 ("monotonic timestamp in `set_state`") doesn't fix it. Switching seeds to `now()` would also break the documented "seed, then simulate" order whenever a test freezes time to an earlier instant.

**What this forces, and the fix.** Nothing in production. The fix is test tooling: one harness-owned version clock stamps every state the harness writes, seeds and simulations alike, strictly increasing per entity whatever `freeze_time` says (for example, the max of `now()` and the previous stamp plus 1µs). With it, #1517, the frozen-simulation drop, and #1344's inferred old values all read consistently through the existing production rules. #1517 should be widened to cover simulations, or the clock should become a #1345 acceptance criterion.

### Optional production hardening (not required by any issue)

#1345 asks that raw metadata "such as timestamps … can be preserved when supplied". A test that supplies the same `last_updated` twice brings the stale view back, because the cache trusts the writer's timestamp. `DomainStates` could check raw-dict identity before checking `last_updated`. `StateProxy` never mutates a stored dict in place, and a sync keeps the baseline object for unchanged entities (:615), so in production an identity check would only hit where the timestamp check hits today. That would make the typed view correct no matter what a writer stamps. It is cheap and has no production downside, but it is optional: the harness clock alone is enough if supplied timestamps are documented as the caller's job to keep moving forward.

### Not seams, but worth knowing when sketching

- **The proxy doubles as fake HA.** `StateProxy.states` is a public mutable dict. The harness writes it (`_harness.py:270`). `RecordingApi` reads it as "Home Assistant" (`src/hassette/testing/recording_api.py:689, 720, 749, 779`), and so does simulation (`_simulation.py:175, 236`). The harness keeps no parallel seed store, so there is no second copy to keep in sync. That makes the arrangement simple and fine for #1345 and #1344. The cost: seeding is a third writer with looser rules than the two production writers (`apply_state_change`, and the sync commit's whole-dict swap at :665). That gap is where the "call `set_state` before `simulate_state_change`" warning in the docstring comes from. If a sketch wants seeding to go through production, the existing path is a sync: set `hassette.api.get_states_raw` (an `AsyncMock`, `_harness.py:449`) and trigger `load_cache()`. That needs the harness to hold the full HA state set, because a sync drops entities that aren't fetched (:597-618). It's a design choice for the sketch, not a prerequisite.
- **Atomic batches (#1345).** Writing N entries with no `await` between them is atomic for coroutines. It is not atomic for an `AppSync` handler reading from a worker thread. Production gets full atomicity by swapping the whole dict (:665). The harness can do the same, or document the weaker guarantee as the acceptance criterion allows.

## 3. Issues that are fine as written

- **#1330, pre-start arrangement.** No startup race. `AppTestHarness._setup` runs `harness.start()` (initial sync and capability latch, `app_harness.py:328`), then builds the app (:345-358), then `start_app` (:370). The harness skips `AppBootstrapCoordinator` entirely. Seeding between `harness.start()` and `start_app`, as `store=` already does at :357, sees the same production state that `on_initialize` would. A pre-start seed can also go in as the initial snapshot (`get_states_raw` return value, `state_proxy.py:558`), so production's commit and latch handle it. The API-double half is `RecordingApi` work, not state.
- **#4623, restored values.** There is an explicit, documented production seam. `IntegrationService.on_initialize` loads `open_store()`'s `list[StoredRow]` into memory with `restore_state()` (`src/hassette/core/integration_service.py:87-97`, :119-140), before any app is built. The class docstring names `open_store`/`persist_*` as the harness seam (:58-61). The harness only has to return arranged `StoredRow`s from `HarnessIntegrationService.open_store()` (`src/hassette/testing/_harness_resources.py:110-111`), and the base class's `restore_state`/`initial_state` rules then apply unchanged, as the acceptance criteria want. "Read the persisted value after set" reads production's own `entities()` (already exposed as `integration_entities`, `_integration_simulation.py`), because `persist_state` rebuilds the stored document from that memory (:176-192). Building a `StoredRow` needs a `Declaration` for `decode_value`, but declarations are made at runtime, so the test or harness has to supply the platform. That is API-design work.
- **#1344, infer old state.** It reads the proxy, which every seeding path fills, so the inference itself is fine as written. It depends on the clock fix above, or the "old value" read after a dropped frozen simulation will be wrong.
- **#1345, typed records.** Nothing in production stands in the way. `make_state_dict`/factories are test tooling, and the harness writes raw `HassStateDict`s into the one authoritative store. The design questions are the clock and preserving supplied timestamps (above).
- **#1357, config races.** Entirely in `src/hassette/testing/app_harness.py:67-120` and `src/hassette/testing/config.py:64-151`: closure cells plus a cache. No production code is involved, and the issue's description matches the code.

Process-global state in this area: `STATE_REGISTRY` registers on subclass definition, `__init_subclass__` at `src/hassette/models/states/base.py:177`. That happens once per class, not per test, and no milestone issue depends on it. The harness assigns the same global registry (`_harness.py` `_start_state_registry`). Nothing here forces a workaround.

## 4. Could not verify / out of area

- **Outside my area, relevant to #4623 and #1330.** `AppTestHarness` re-runs production's instance-start sequence by hand. It calls `start_app(app)` and then the private `app.integration._commit_declarations()` (`app_harness.py:370-374`). Production does this in `app_lifecycle_instances.py:127-160`, with admission checks, failure reporting and the RUNNING status write. Restored values reach the app at that commit (`initial_state`), so any change to production's commit ordering has to be copied into the harness by hand. That's a mirror-type seam in the lifecycle area. The lifecycle auditor should judge it.
- I did not check whether app-declared entity values ever show up in `StateProxy` under the harness. In production, HA echoes them back as `state_changed`. Nothing in `integration_service.py` or `integration/` writes to the proxy, so under the harness an app reading its own declared sensor through `self.states` presumably sees nothing. Not tested, and none of the listed issues needs it.
- I did not test whether triggering `load_cache()` under the harness's mocked websocket actually runs a POLL sync end to end. That was read from code only (`state_proxy.py:421-453`).
