# Design: Stop treating `last_updated` as the identity of a state

**Date:** 2026-12-12
**Status:** built
**Mode:** sketch
**Issues:** #4765, #1517
**Prior art:** design/research/2026-12-02-state-cache-before-dispatch/prior-art.md

## Summary

Hassette decides whether an incoming Home Assistant state is new by comparing its `last_updated` string with the stored one, in three places:

- `StateProxy._is_older_or_equal_state` (`src/hassette/core/state_proxy.py:702-712`) compares ISO strings with `<=`. The live `state_changed` path (`apply_state_change`, line 356) drops any event that fails the check.
- `StateProxy._build_candidate_states` (`state_proxy.py`) uses the same check during a full re-fetch. It keeps the pre-fetch baseline over a fetched state that isn't newer.
- `DomainStates._validate_or_return_from_cache` (`src/hassette/state_manager/state_manager.py:123-152`) returns the cached typed model whenever `last_updated` matches (line 143), without looking at content.

None of the peers do this (see the prior-art brief and D1). It has also forced test-side workarounds:

- `stamp_after_stored` (`src/hassette/testing/_simulation.py:763-776`), which moves each simulated stamp past the stored one.
- `advance_time` calls in `tests/integration/test_states.py` (near line 194) and `tests/integration/test_sensor_shape_accessors.py` (near line 152), made only so a new state's `last_updated` is newer than the stored one; the calls and their comments go.
- Epoch-stamped seeding in `AppTestHarness.set_state` (`src/hassette/testing/app_harness.py:476-509`, `EPOCH_TIMESTAMP` at line 60) and in `tests/integration/bus/helpers.py` (`seed()`, line 64).
- Two docs warnings: one about hand-built events colliding at the same clock time (`docs/pages/testing/time-control.md:59-67`), and one about writing stamps in HA's text format (`docs/pages/testing/factories.md:112-114`).

The `DomainStates` cache's stamp match causes #1517: a second `set_state` for one entity reads stale, because the epoch stamp matches the cached model.

This change takes `last_updated` out of state identity:

- `StateProxy` gets the rules from D1 and D2.
- `DomainStates`' cache gets the rule from D3.
- The harness and test helpers drop their workarounds (D4).
- The two docs warnings go. In `time-control.md`'s "Simulated state changes" paragraph, the sentences about the one-microsecond bump and treating a not-newer state as already seen go; "stamp with the clock's time" and "repeated changes need no `advance_time`" stay, as does the `simulate_event` line minus "without that adjustment".
- The "Type Conversion and Model Caching" paragraph in `docs/pages/core-concepts/internals/service-details.md` is rewritten for D3's rule; today it describes the `last_updated` fast path.
- `RawStateChangeEvent`'s state dicts and `StateProxy.get_state` get docstring notes that the dicts are shared with the cache and must not be mutated (D3).
- The tests that pin the old behavior are inverted.

No new component is added; every piece of mechanism is removed or narrowed in its current home (D3 swaps a `CacheValue` field and re-points the cache on a content hit). KI-005 in `design/specs/173-instance-clock/known-issues.md` is this follow-up, and its `Status:` line is set to resolved by this change. That file is a known-issues log, not the frozen `design.md`.

Out of scope: `last_updated` as a field users read, predicates and accessors over it (`event_handling/accessors.py`), the factories' default stamp format, and the generation fence in `apply_state_change`, which stays as it is.

## Posture

- **Failure handling:** happy path; the change removes checks. One accepted transient: events queued on the bus when a sync commits can briefly step an entity back to an older value (D1).
- **Compatibility:** break freely (pre-v1). No shim for drop-on-equal-stamp behavior. The PR title and body say that `StateProxy` now applies every event, that the harness no longer drops repeated events, and that harness-seeded states (`set_state`, the bus test helper) carry the harness clock's time instead of the epoch, so a seeded state's age reads as zero at seed time, and that an entity can briefly read an older value right after a sync while queued events drain (D1).
- **Scope:** complete: both components, every workaround the issue names plus the `set_state` epoch seeding, both docs warnings, and the pin tests inverted.
- **Rollout:** ships directly; no flag or migration.
- **Hardening:** project defaults; no new metrics. Per-read cost in `DomainStates` is weighed in D3.
- **Altitude:** build; one session builds it from this ledger.

## Decisions

### D1: What does the live `state_changed` path do with an event for an entity it already holds?

**Situation:** `apply_state_change` drops an event whose `last_updated` string is `<=` the stored one. On the wire this check guards nothing:
- Events arrive in order on one websocket.
- The generation fence just above the check (`state_proxy.py:330-342`) already rejects events from an earlier connection.
- HA never sends two different contents under one `last_updated`.

What the check does do is drop repeated harness events whose stamps are equal under the frozen clock (`stamp_after_stored` exists to dodge this). It also makes correctness depend on every stamp having the same text format: a local-offset stamp caused the DST fall-back bug fixed in #4768.

One case it does catch arises inside Hassette, not on the wire. The receive loop resolves the `get_states` result's future directly (`WebsocketIO.dispatch`, the `"result"` case), while events reach `apply_state_change` only when `BusService` dispatches them from the bus channel (`dispatch_hass_event` → `send_event`). So when a sync commits, events HA sent before the result can still be queued; their content is already in the fetch, or older. Today the stamp check drops those that dispatch after the commit. Without it they apply, and the entity reads the older value until the next queued event for it lands (the event that produced the fetched state is in the same backlog). Those dispatched before the commit are journaled and replayed over the fetch today too (D2 leaves that window as it is).

**Deciding factor:** the cache always reflects the last event received, with no rule that depends on the stamp.

**Options:**
- **A:** Apply every event: delete the check from the live path.
- **B:** Skip an event whose `state` and `attributes` equal the stored ones (HA core's `async_set_internal` no-op rule), and apply everything else.
- **C:** Parse both stamps to instants and drop only a strictly older one, applying equal and newer ones.

| | A | B | C |
|---|---|---|---|
| Harness repeated events apply | Yes | Only if content differs | Yes |
| Depends on stamp format | No | No | No, if parsing succeeds |
| Out-of-order event with different content | Applied | Applied | Dropped |
| Post-sync backlog event older than the fetch | Applied (entity steps back until the backlog drains) | Applied | Dropped |
| Per-event cost | None | Deep compare | Two parses |
| Code left | None | A comparison helper | A parsing helper |
| What peers do | AppDaemon, NetDaemon, Node-RED assign every event | HA core, but as the writer of state, not a consumer | None found |

Under B, a skipped event changes nothing a reader could see except the stored dict's `last_updated`/`last_reported`. So B's only effect is skipping writes that would refresh those fields; its one niche is fewer journal entries.

**Recommendation:** A, because the generation fence already covers the only real ordering hazard (a superseded connection), and every peer that consumes HA's event stream assigns every event. An out-of-order event on one connection can't happen; the post-sync backlog above is a transient that heals once the bus drains, which AppDaemon (no journal, wholesale refresh) lives with too.
**Pick B instead if** you expect HA to resend identical states often enough that the extra journal entries matter (no evidence of this). **Pick C instead if** you won't accept the post-sync step-back, and accept keeping a stamp parser (and the format dependency behind #4768) to avoid it.
**Reversibility:** easy (restoring a guard in one function)
**Ratified:** Chose A (apply every event) over content-skip and parsed-instant ordering, to keep the cache equal to the last event received with no stamp-dependent rule, accepting that an out-of-order event on one connection would be applied (HA's websocket doesn't produce one), and that events queued on the bus when a sync commits can step an entity back to an older value until the backlog drains; an event applied out of order leaves no log.

### D2: During a full re-fetch, which side wins for an entity: the pre-fetch baseline or the fetched state?

**Situation:** `_run_synchronization` copies the cache as a baseline (`_begin_synchronization`), calls `get_states_raw()`, and starts journaling live events for the sync's generation at baseline time. `_build_candidate_states` keeps the baseline over a fetched state unless the fetched `last_updated` is strictly newer. `_commit_candidate_states` then replays the journal on top.

The baseline is taken before the fetch is sent, and HA writes its state machine before firing the event, so the fetch always holds every change the baseline holds. Anything that arrives after the baseline is in the journal. The baseline branch can therefore only win on an equal stamp, where it keeps an equal-content copy, or on a malformed stamp. On reconnect, the baseline comes from the old connection and is older by definition.

**Deciding factor:** one source of truth per sync: the fetch, plus the journal for anything after it.

**Options:**
- **A:** The fetched state wins. Drop the baseline merge and the baseline copy: `_begin_synchronization` stops returning a baseline and `_build_candidate_states` loses its baseline parameter (`_run_synchronization` is their only caller; `tests/integration/test_state_proxy.py:235-248` wraps `_begin_synchronization` as a gate and adjusts to the new return). Keep the journal replay. The `_run_synchronization` and `_build_candidate_states` docstrings, which describe the baseline merge, are updated with the signatures.
- **B:** Keep the merge, but compare parsed instants instead of strings.
- **C:** Keep the merge, but prefer the baseline only when its content equals the fetched content.

| | A | B | C |
|---|---|---|---|
| Correct given write-then-fire ordering | Yes | Yes | Yes |
| Uses stamps | No | Yes (parsed) | No |
| Code left | Journal replay only | Merge plus parser | Merge plus deep compare |
| Observable difference from A | — | None on HA traffic | None (equal content) |
| What peers do | AppDaemon's periodic refresh replaces the cache wholesale (`plugin_management.update_plugin_state` → `set_namespace_state`) | None found | None found |

**Recommendation:** A, because the journal already covers the only window in which the baseline could hold something the fetch lacks, and the merge then has no case left to decide. AppDaemon replaces the cache wholesale on refresh, and its fetch has no journal at all.
**Pick B instead if** you want a belt-and-braces guard against a fetch served from a stale HA replica (HA has no replicas). **Pick C instead if** keeping the baseline's dict objects matters to something downstream (D3's identity check would then hit more often on a re-fetch, but the content fallback already covers it).
**Reversibility:** easy
**Ratified:** Chose A (fetched state wins, journal replay on top) over a parsed-instant or equal-content merge, to keep one source of truth per sync, accepting no guard against a fetch older than the baseline (HA's write-then-fire ordering rules it out).

### D3: How does `DomainStates`' model cache decide that a stored state is the one it already converted?

**Situation:** The cache returns the cached model when `last_updated` matches, and falls back to comparing a `deepfreeze` of the whole state dict. The stamp match is what makes #1517 happen: two different `set_state` seeds both carry the epoch stamp, so the second one returns the first one's model. The fast path exists for cost. Iterating a domain (`self.states.sensor.items()`) calls this once per entity per read, and a deepfreeze of every entity's attributes on every read is the expensive part. `StateProxy` stores a fresh dict for every event, fetch, and seed (`state_proxy.py:360`, the candidate dicts, `testing/_harness.py:381`) and never mutates a stored dict. The stored dict is shared, though: the live path stores `event.payload.data.new_state` itself (`apply_state_change`), so every raw listener, predicate, and accessor for that event holds the same object, and `get_state` and `get_domain_states` return it uncopied.

**Deciding factor:** never returning a stale model, at a cost close to today's on the common unchanged-state read.

**Options:**
- **A:** Content only: always compare the frozen state, and drop `last_updated` from `CacheValue`.
- **B:** Identity, then content: hit when the stored dict is the very object last converted (`is`), otherwise compare the frozen state. `CacheValue` keeps a reference to the source dict instead of `last_updated`. On a content-fallback hit, the cache stores a new `CacheValue` whose source is the incoming dict (same frozen state and model), so the next read hits identity again. The field holds the dict object itself (a strong reference), never `id()`, so a recycled address can't match a new dict.
- **C:** Keep the stamp fast path but require `state` to match as well.

| | A | B | C |
|---|---|---|---|
| Fixes #1517 | Yes | Yes | Only if `state` differs |
| Unchanged-read cost | Deepfreeze per entity | O(1); one deepfreeze per entity after each sync | O(1) |
| Wrong if a caller mutates a stored dict in place | No | Yes | Yes |
| Uses stamps | No | No | Yes |
| What peers do | No peer has a typed-model cache. HA core's `State` objects are immutable and replaced on every write, so identity tracks content there. | (same) | (same) |

The B mutation case: a raw-event handler or a `get_state`/`get_domain_states` caller that edits the shared dict in place corrupts the raw cache for every reader under any option. Under A the frozen compare notices the edit and re-converts, so the typed model stays right; under B and C the stale model is served. The build adds docstring notes on `RawStateChangeEvent`'s state dicts and on `StateProxy.get_state` that these dicts are shared and must not be mutated.

**Recommendation:** B, because it keeps today's O(1) hit without trusting the stamp, and dict identity is exact under `StateProxy`'s write-a-new-dict rule. The content fallback catches a re-fetch that delivers equal content in a new dict.
**Pick A instead if** you'd rather not depend on `StateProxy` never mutating a stored dict, and accept a deepfreeze per entity per read. **Pick C instead if** you want the smallest diff and accept attribute-only reseeds still reading stale.
**Reversibility:** easy (private cache internals; `CacheValue` is in the `.pyi` stub but isn't exported)
**Ratified:** Chose B (source-dict identity, then a frozen-content compare that re-points the cache at the incoming dict) over content-only and stamp-plus-state, to keep reads O(1) between syncs without trusting the stamp, accepting one deepfreeze per entity after each sync, a stale model if a handler or `get_state`/`get_domain_states` caller mutates the shared dict in place, and a model-cache entry (model, frozen copy, last source dict) for every entity id ever read until restart.

**Build note (2026-12-13, ship-time challenge):** the periodic poll (`state_proxy_poll_interval_seconds`) is a full sync, so every stored dict is replaced each poll and the first read of each entity after it, per view, takes the content path; an entity whose `last_reported` moved converts again. Accepted (challenge Finding 1). The content compare now uses the held source dict (`cached.source == state`) and `CacheValue.frozen_state` is gone (Finding 2): under the never-mutated rule the two compares agree, and the dropped copy guarded only a corner of the mutation hazard D3 already accepts. `HassetteHarness.seed_state` now deep-copies its argument (Finding 3), so "a new dict for every seed" holds for direct `seed_state` callers too.

### D4: What `last_updated` do the harness's seeded and simulated states carry once no comparison needs it?

**Situation:**
- `AppTestHarness.set_state` stamps seeds with `EPOCH_TIMESTAMP` (`1970-01-01T00:00:00+00:00`) so that later simulated changes compare as newer. Its docstring explains that ordering.
- `simulate_state_change` and `simulate_attribute_change` stamp with `stamp_after_stored(clock.now(), stored)`.
- `tests/integration/bus/helpers.py`'s `seed()` also uses the epoch stamp.

With D1, none of these stamps affect whether a state applies. They only change what an app sees in `last_updated` and `last_changed`, and in derived values such as time-since-last-change.

**Deciding factor:** a seeded or simulated state looks like one HA would send at the harness clock's time.

**Options:**
- **A:** Stamp seeds and simulated changes with the harness clock's time in HA's UTC format, for both `last_updated` and `last_changed` (`set_state` passes the epoch for both today; the bus `seed()` keeps its `last_changed` parameter, defaulting to the clock time). Delete `EPOCH_TIMESTAMP`, `stamp_after_stored`, and the `set_state` docstring's first paragraph about the epoch stamp and the newer-than check. Its second paragraph (call `set_state` before `simulate_state_change`, since seeding overwrites the cache) stays true and stays, minus the "bypassing that newer-than check" clause.
- **B:** Delete `stamp_after_stored`, but keep epoch seeding in `set_state` and the bus helper.

| | A | B |
|---|---|---|
| Seeded state's age as an app sees it | Zero at seed time | ~56 years |
| Matches what the factories already default to | Yes | No |
| Code left | None | A constant only seeding uses |
| What peers do | Not compared: harness seeding has no peer equivalent (AppDaemon and NetDaemon test helpers aren't covered by the prior-art brief) | Same |

**Recommendation:** A, because once the stamp no longer gates anything, the epoch value only makes seeded states look ancient, and the factories already default to the clock's time.
**Pick B instead if** some test relies on a seeded state reading as very old (none found; the build greps `tests/` for assertions on seeded states' `last_changed`/`last_updated` or age, and the test run would surface the rest).
**Reversibility:** easy
**Ratified:** Chose A (harness clock time in HA's UTC format) over keeping epoch seeding, so seeded and simulated states look like ones HA would send now, accepting that a test relying on an ancient seed would need updating (the build greps `tests/` for them).

## Assumed

- HA delivers `state_changed` events over one websocket connection in the order it fired them. Evidence: HA's websocket API sends subscription messages on one ordered connection; `BusService.serve` awaits `dispatch` per event (`design/research/2026-12-02-state-cache-before-dispatch/prior-art.md`, "How We Do It Today").
- HA never sends two different contents under one `last_updated`: `async_set_internal` stamps `last_updated` with the write time on every state or attribute change, and skips writes that change neither. Evidence: `homeassistant/core.py` `async_set_internal` (same brief).
- HA writes its state machine before firing `state_changed`. Evidence: `homeassistant/core.py` `async_set_internal` assigns then fires (same brief, line 79).
- Events from a superseded connection are rejected before the stamp check runs, and that fence stays. Evidence: `state_proxy.py:330-342`; `tests/integration/test_state_proxy.py::test_pre_sync_state_event_does_not_overwrite_reconnect_snapshot` (its stale event carries a *newer* stamp and is still rejected).
- The journal is replayed unconditionally on top of the candidates, and the replay wins. Evidence: `state_proxy.py` `_commit_candidate_states`, the `for operation in active_sync.journal` loop; `test_journaled_updates_and_tombstones_win_over_snapshot`.
- `StateProxy` and the harness store a new dict for every update and never mutate a stored one. The stored dict is also the event payload's `new_state` and the uncopied return of `get_state`/`get_domain_states`, so a user handler that mutates either changes it in place (D3 covers the consequence). Evidence: `StateProxy.get_state`, `get_domain_states`, `apply_state_change`, `_build_candidate_states`, `testing/_harness.py:381`.
- The behavior-pinning tests that change are `tests/integration/test_app_harness_state_stamps.py:67` (inverted: both hand-built events apply), `tests/unit/test_state_manager.py:120-170` (`test_last_updated_match_returns_cached_object`), and the #1517 note in `tests/integration/bus/test_bus_presence_where.py:3`. `tests/unit/test_state_manager.py` also exercises the stamp path in its no-`last_updated` hit (near line 150) and its `BAD_TIMESTAMP` case (near line 229). `test_fresher_snapshot_replaces_older_cached_state` (`tests/integration/test_state_proxy.py`) exercises the deleted merge but stays green, since the fetched state now always wins. The new behavior tests pin: two hand-built events with equal stamps both apply (D1), a second `set_state` for one entity reads its new value (#1517, D3), and a read after a re-fetch with equal content hits identity (D3). Evidence: issue #4765's acceptance criteria; KI-005.
- `CacheValue` is declared in `src/hassette/state_manager/state_manager.pyi` as well as the `.py`, so both change together. Evidence: `state_manager.pyi:30-33`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `set_state` and the bus `seed()` read the stamp from `harness.clock` explicitly instead of relying on `make_state_dict`'s default: the default reads the active Hassette context, which a test body need not have, and the explicit read pins the stamp to the harness clock D4 names.
- `test_frozen_state_match_returns_cached_object` (the no-`last_updated` content hit) was folded into the new equal-content-in-a-new-dict test: with no stamp path left, a missing `last_updated` is no longer a distinct case.
- The DST fall-back test in `test_app_harness_state_stamps.py` stays as a pin that harness stamps are UTC (HA's format) whatever the clock's zone; only its docstring's string-ordering rationale went.
- `light_at` in `test_state_cache_before_dispatch.py` keeps its growing stamps (realistic events); only the docstring claim that `StateProxy` needs them went.
- `utc_stamp`'s docstring lost its sentence about `StateProxy` comparing stamp strings; the UTC format rationale stays.
- `get_domain_states` got the same don't-mutate note as `get_state`, since D3 names both as returning the shared dict.
- `StateProxy`-level pins (in `tests/integration/test_state_proxy_stamps.py`, kept out of the oversized `test_state_proxy.py`, whose `build_state_proxy` moved to `state_proxy_helpers.py`) for D1 (`test_live_event_applies_whatever_its_stamp`, equal and older stamps) and D2 (`test_fetched_state_replaces_cached_state_whatever_its_stamp`, cached stamp later than the fetched one) were added alongside the harness pins; the old `test_fresher_snapshot_replaces_older_cached_state` became the D2 test.
- `clock_stamp(clock)` in `testing/_factories.py` names "the harness clock's time as an HA stamp", used by `set_state`, `simulate_state_change`, and the bus `seed()` helper, so the D4 stamp rule has one spelling.
- Spec 173's frozen `design.md` got a dated Addendum entry noting its Build notes on stamp ordering are superseded, rather than a body edit.
- The #1517 harness test changes only an attribute on the second seed, so it also fails under D3's rejected option C.
