# Design: set_state merges from the state cache

**Date:** 2026-12-14
**Status:** built
**Mode:** sketch
**Issues:** #4814
**Prior art:** design/research/2026-12-14-set-state-cache-merge/prior-art.md

## Summary

`Api.set_state` (`src/hassette/api/entity_data.py`, `_set_state`) GETs the entity's current attributes inside a `prepare` callable on `Api.send_write` before every POST, then merges the caller's attributes over them. The merge is required because HA's `POST /api/states/<id>` replaces the whole attribute set. This change takes the current attributes from the StateProxy cache (`src/hassette/core/state_proxy.py`, `get_state`) whenever the cache can answer, so the common write sends one POST and builds its `ApiWrite` with a finished `RestRequest`, with no `prepare`. When the cache can't answer (D3), `set_state` keeps today's GET inside `prepare`. `HelperClient.update` (`src/hassette/api/helpers.py`) keeps its `prepare` unchanged.

What moves where:
- **The merge source** stays in `_set_state`, which picks the cache or the GET per D3. It reaches the cache through `self.hassette.state_proxy`, checks `cache_freshness` before calling `get_state` (which raises `ResourceNotReadyError` while UNAVAILABLE, where D3 takes the GET instead), and merges `cached_attributes | caller_attributes` on a FRESH hit.
- **The write-back** (D1) is one new `StateProxy` method, `store_write_reply(entity_id, state)`, in `src/hassette/core/state_proxy.py`, called by `_set_state` after a successful POST. It is a per-entity write path beside `apply_state_change` (and, after the ship-time challenge, `evict_deleted_entity`) (synchronization commits and reset replace the whole map), and its docstring says so. It returns whether it stored or which skip condition applied, so `_set_state` can log the outcome.
- **Own-write freshness** (D1) decides how a second `set_state`, made right after the first, sees the first one's attributes.
- **RecordingApi's `set_state`** (`src/hassette/testing/recording_api.py`) is D2.
- **Docs and docstrings** that describe the pre-read are reworded so the read happens only on a cache miss or when the cache isn't FRESH (D3): `set_state`'s docstring (its "read got no answer" `CommandNotSentError` clause stays, scoped to that case), `docs/pages/core-concepts/api/methods.md` (the `set_state` section and the "A write that reads first" paragraph under Errors and unknown outcomes), and `docs/pages/core-concepts/api/index.md` (the retry paragraph's "`set_state` first reads the entity" sentence). The `set_state` section says where the current attributes come from, and states its limitations: the cache can lag a write made elsewhere (another app's REST call, HA itself, a UI change whose `state_changed` event hasn't arrived), a burst of three or more writes with differing attributes on one entity can drop keys, and a write racing a delete can leave a cached entry until the next sync (D1).
- **Tests:** `tests/unit/test_api_set_state.py` is rewritten for the cache merge. The `set_state` pre-read cases in `tests/unit/test_api_write_recording.py` (`test_failed_preliminary_get_is_not_sent`, `test_preliminary_get_failure_that_is_not_unknown_passes_through`, and the GET-based parametrizations) stay and run under the miss or not-FRESH setup, since D3 keeps that read. `tests/system/test_api.py::test_set_state_preserves_unnamed_attributes` stays as the pin, and its docstring is updated. `make_api` (`tests/unit/conftest.py`) gets a stub `state_proxy` with a controlled `get_state` and a recorded write-back call in place of the MagicMock, defaults the stub to a FRESH cache with a miss (so tests that set `get=EntityNotFoundError` keep exercising the GET path), and its POST reply carries a realistic HA state (`entity_id`, `state`, `attributes`, `last_updated`, `context`). D1's tests assert the store happened, not only the skip cases, including one that reads the stored reply back through `DomainStates`, and one per skip condition (cache not FRESH, cached entry same or newer, reply without `last_updated`). D3's tests pin which path each case takes: FRESH hit sends one POST; miss and not-FRESH send the GET then the POST.
- **Logging:** `_set_state` logs at DEBUG the entity, whether the merge found a cached entry, the cache freshness, and whether the write-back stored or skipped and why, as `extra=` fields.

Out of scope: helper `update`'s read, a `replace=` opt-out, any per-entity locking, and the RecordingApi rename and record-shape work (#1347, #1351).

## Posture

- **Failure handling:** fail loudly, with the cache trusted only while FRESH. Where the cache can't answer (D3), `set_state` falls back to today's GET, whose failure modes (recorded `not_sent`, `CommandNotSentError` when the read gets no answer) are unchanged. A POST that fails to connect still records `not_sent` through the REST failure mapping.
- **Compatibility:** break freely (pre-v1). The changed read source is documented in the docs and in the PR title and body (release-please writes the changelog), with no deprecation path.
- **Scope:** minimal. Only `set_state` and the StateProxy write-back it needs change, and helper `update` keeps its `prepare`. No `replace=` opt-out.
- **Rollout:** ships directly.
- **Hardening:** project defaults.
- **Concurrency:** concurrent `set_state` calls on one entity race and the last POST wins. No per-entity lock, since no peer has one.
- **Altitude:** build. One PR, about 9 files, built in one session.

## Decisions

### D1: How does a second set_state see the first one's attributes?

**Situation:** the cache changes only when HA's `state_changed` event arrives over the websocket and `StateProxy.apply_state_change` applies it, which is the cache's only per-entity writer today (synchronization commits replace the whole map). Its writes are generation-fenced and journaled, under the proxy lock. `set_state` returns once HA's POST reply arrives, which can be before the echo is applied. So `await set_state(e, "on", {"a": 1, "b": 2}); await set_state(e, "on", {"a": 9})` can merge the second call against the attributes from before the first, and send `{a: 9}` only, dropping `b`. Dropping attributes silently is the failure the merge exists to prevent. That sequence is the system test `test_set_state_preserves_unnamed_attributes`. AppDaemon, which also merges from its own cache, overwrites its cache entry with HA's POST reply after every write. No peer documents the lag as a limitation.

**Deciding factor:** back-to-back writes from the same code keep their attributes deterministically, with the cache keeping one owner of its invariants.

**Options:**
- **A: Write HA's reply into the cache through a new StateProxy method.** On a successful POST, `_set_state` hands the reply (HA's full new state) to a StateProxy method. The method stores a deep copy of the reply, under the proxy lock, so the cache owns an object no app holds; `_set_state` returns the parsed reply unchanged. It stores only while the cache is FRESH, and only when the cached entry is absent or its `last_updated` is older than the reply's, both parsed as `whenever.Instant`; a reply without `last_updated` is not stored. The store is not journaled and carries no generation: it's a freshness hint for the next merge, not an event. A synchronization that commits over it is corrected by the entity's echo, which is journaled. A failed POST writes nothing, which avoids AppDaemon's optimistic write. Listeners still fire only from the real `state_changed` event. The cache keeps one owner, StateProxy, with two documented entry points.
- **B: Accept the lag and document it.** No write-back. The docs say a `set_state` made right after another one on the same entity can miss the first one's attributes until its event arrives. The system test waits for the echo between its two writes.
- **C: Api keeps its own overlay of recent replies.** `Api` remembers each entity's last POST reply and merges from whichever of that and the cache entry has the later `last_updated`. That is a second, unsynchronized cache outside StateProxy.
- **D: Keep the GET.** Close #4814 as not worth it. Two requests per write, with no lag.

| | A | B | C | D |
|---|---|---|---|---|
| Back-to-back writes keep attributes | Yes, for two in a row | Only if the echo lands first | Yes | Yes |
| Requests per write (FRESH hit; D3 covers the rest) | 1 | 1 | 1 | 2 |
| Owners of cached state | 1 (StateProxy, 2 entry points) | 1 | 2 | 1 |
| New machinery | One proxy method | None | Overlay plus a comparison | None |
| Other readers see the write before the echo | Yes | No | No (Api only) | No |
| What peers do | AppDaemon | No peer documents it | None | HA core's advice ("GET first") |

**Recommendation:** A, because it's the only one-request option that keeps two back-to-back writes' attributes, and it puts the write in the cache's own owner, under its lock. It matches AppDaemon, the one peer with this design. The `last_updated` guard and the no-write-on-failure rule cover the two weaknesses AppDaemon has, and staying out of the sync journal and generation fencing keeps a REST reply from being ordered as if it were a websocket event.
**Pick B instead if** you'd rather keep StateProxy to one writer and accept that quick successive writes can drop keys. No peer documents that tradeoff, so the docs would be the only warning. **Pick C instead if** StateProxy must stay untouched by Api writes. **Pick D instead if** one extra request per write isn't worth any new cache path.
**Reversibility:** easy (internal; one proxy method and one call site).
**Ratified:** Chose A, a new StateProxy method that stores a deep copy of HA's successful POST reply only while the cache is FRESH and only over an absent or older entry (parsed `last_updated`), with no journal entry and no generation, over accepting the lag (B), an Api-side overlay (C), or keeping the GET (D). This keeps two consecutive writes' attributes with one request, accepting that a burst of three or more writes with differing attributes can drop keys while earlier echoes trail (the echo steps the cache back), and that a `set_state` racing a delete of the same entity can leave a cached ghost until the next sync or poll.

### D2: What does RecordingApi's set_state do?

**Situation:** `RecordingApi.set_state` records an `ApiCall` with the caller's attributes and returns `{}`. It never reads or writes the harness's seeded proxy, and no other RecordingApi write changes proxy state (`turn_on` doesn't flip the entity either). Issue #4814 asks that it "behave consistently with the new merge source".

**Deciding factor:** consistency with how every other RecordingApi write behaves, until the double's record shape and outcomes are reworked (#1347, #1351).

**Options:**
- **A: Stay record-only.** The `ApiCall` keeps the caller's attributes, the method returns `{}`, and the proxy is untouched. Only the docstring changes, to say that production merges from the cache and the double records what the app passed.
- **B: Merge and write the proxy.** Merge the seeded entity's attributes with the caller's, store the result in the harness proxy (mirroring D1-A), and return the merged state, so a test's later `self.states` read sees the write.
- **C: Merge for the return value only.** Return the merged state dict, but leave the proxy untouched.

| | A | B | C |
|---|---|---|---|
| Matches other RecordingApi writes | Yes | No (only write that changes state) | Partly |
| Test reads after set_state see it | No | Yes | No |
| Code added | Docstring | Merge plus a proxy write | Merge |
| What peers do | The project's own prior art (`2026-12-11-test-double-call-vocabulary`): record what the app called today, moving to the write HA received | Not researched | Not researched |

**Recommendation:** A, because no other write in the double changes harness state, and making `set_state` the exception would get ahead of #1351's configurable-outcomes design.
**Pick B instead if** apps commonly read back an entity they just `set_state`-ed in the same test, and you want the harness to model that now. **Pick C instead if** a test needs the returned state's shape but not a proxy change.
**Reversibility:** easy (test double).
**Ratified:** Chose A, keeping RecordingApi's set_state record-only with a docstring update, over merging into the harness proxy (B) or merging for the return value only (C), so that it stays consistent with every other RecordingApi write until #1351 designs test outcomes, accepting that a test read after set_state doesn't see the write.

### D3: Where do the current attributes come from when the cache can't answer?

**Situation:** the cache can't answer in two cases. **Not FRESH:** after a websocket drop the cache is STALE (UNAVAILABLE before the first sync), and `get_state` returns stale data without raising, so any attribute HA gained or changed meanwhile would be wiped by the POST, since HA replaces the attribute set (`src/hassette/core/state_proxy.py` `get_state`, `downgrade_cache_freshness`). **Miss:** an entity absent from the cache may not exist, or may have just been created elsewhere with its `state_changed` event not yet applied, for example `Api.helpers.create` followed by `set_state`. A caller-only POST then drops the new entity's attributes, as in AppDaemon #904.

**Deciding factor:** never merge against attributes the framework knows may be out of date or missing, while keeping the one-request path for a FRESH hit.

**Options:**
- **A: GET whenever the cache can't answer.** On a miss or when `StateProxy.cache_freshness` isn't FRESH, `_set_state` uses today's suppressed GET inside `prepare` (a 404 means no current attributes, and the POST creates the entity). A FRESH hit merges from the cache and sends one POST.
- **B: Refuse the write when not FRESH.** Raise `CommandNotSentError` (recorded `not_sent`), and treat a miss as no current attributes.
- **C: Merge from the cache anyway.** Not FRESH logs a WARNING; a miss means no current attributes. Both limitations documented.

| | A | B | C |
|---|---|---|---|
| Attributes correct when not FRESH | Yes | Nothing sent | No |
| Just-created entity keeps attributes | Yes | No | No |
| Requests (FRESH hit / miss / not FRESH) | 1 / 2 / 2 | 1 / 1 / 0 | 1 / 1 / 1 |
| Read paths in `_set_state` | Two (cache, GET) | One plus a check | One plus a log |
| Behavior vs today when degraded | Same as today | Writes that work today raise | Wipes attributes |
| What peers do | No peer GETs; AppDaemon has no freshness concept | unknown | AppDaemon and pyscript (caller-only on a miss) |

**Recommendation:** A, because it keeps today's correctness exactly where the cache is known to be unreliable, and only those cases pay the second request. It departs from AppDaemon because hassette tracks its cache's freshness, and its own `helpers.create` makes create-then-set_state reachable.
**Pick B instead if** writes during a reconnect should raise rather than cost a GET. **Pick C instead if** one read path matters more than these windows.
**Reversibility:** easy (internal branch in `_set_state`).
**Ratified:** Chose A, a GET (today's path, inside `prepare`) on a cache miss or whenever the cache isn't FRESH, over refusing the write (B) or merging from the cache anyway (C), so that a merge never runs against attributes known to be stale or missing, accepting two read paths in `_set_state` and two requests for a new entity.

## Assumed

- `StateProxy.get_state` returns the cache's own dict, which must not be mutated. `current_attributes | caller_attributes` builds a new dict, so the merge doesn't mutate it. Evidence: `src/hassette/core/state_proxy.py` `get_state` docstring.
- A POST that fails to connect records `not_sent` without `prepare`, through the REST failure mapping in `Api.send_write`. Evidence: `src/hassette/api/api.py` `send_write`; issue #4814 body.
- HA's `POST /api/states/<id>` reply is the entity's full new state, including `last_updated`, and `set_state` already returns it (`parse_json=True`). Evidence: `src/hassette/api/entity_data.py` `_set_state`; AppDaemon's write-back uses the same reply (prior-art brief, P1).
- `DomainStates` reuses a converted model only while the stored dict is the same object, so a newly stored dict is reconverted on the next read. Evidence: `src/hassette/core/state_proxy.py` `apply_state_change` docstring.

## Build

- [x] Implementation and tests committed
- [x] Docs (`methods.md`, `index.md`, the `set_state` docstring and its generated sync facades; persona and accuracy reviews run, one accuracy fix applied)
- [x] Ship-time challenge

**Calls made during the build:**
- The FRESH check lives in a new `StateProxy.get_fresh_state(entity_id)`, not in `_set_state`: the module-boundary hook forbids `hassette.api` importing `hassette.core` at runtime, so `_set_state` can't compare against `StateCacheFreshness`. It returns None when the cache isn't FRESH or misses, and never raises (so UNAVAILABLE takes the GET, per D3).
- `_set_state` reaches the proxy through `hassette.try_state_proxy()` rather than `hassette.state_proxy`: with no proxy wired (a harness without one) it takes the GET path and skips the write-back, instead of raising.
- `store_write_reply` checks the reply's `last_updated` before taking the lock, so a reply without one reports `MALFORMED` even when the cache is also stale. A cached entry with no parsable `last_updated` counts as older, so the reply replaces it.
- The write-back's outcome is logged at DEBUG with the rest of `_set_state`'s fields; a malformed reply is logged at WARNING inside `store_write_reply` (see the challenge resolutions below), because `hassette.api` can't import `WriteReplyOutcome` to compare it.
- `make_api`'s `StubStateProxy` mirrors the one-line FRESH rule of `get_fresh_state`; the real rule is pinned by `test_fresh_state_reads_only_a_fresh_cache`.
- `.claude/rules/core-services.md`'s "never edits a stored state dict" invariant now names the write-back as one of the paths that store a new dict.

**Ship-time challenge resolutions** (user's choices, recorded in `review-log.jsonl`):
- Mechanism kept as ratified (finding 1); the own-write cases below were handled one at a time.
- `delete_entity` now evicts the entity from a FRESH cache through `StateProxy.evict_deleted_entity` after a 204 (finding 3), so a `set_state` that recreates it misses the cache, GETs (404), and sends only the caller's attributes. This matches AppDaemon's `remove_entity`, which pops its own cache. The `set_state`-racing-a-delete ghost accepted in D1 is unchanged.
- `apply_state_change` stays unconditional (finding 4): spec 174 D1 rejected a parsed-instant "drop strictly older" guard two days earlier. The docs warning now also says `self.states` and duration listeners can briefly read the older state during a burst; spec 174's KI-001 receive-sequence fence remains the route if it bites.
- Cache-lag wording left as is (finding 5).
- `store_write_reply` takes `entity_id` from `_set_state` and treats a non-dict reply or one without a parsable `last_updated` as `MALFORMED`, logged at WARNING (findings 6 and 8). A cancellation during its lock wait still raises after HA applied the write.
- An `immediate=True` listener registered between a `set_state` and its echo can fire twice: accepted, recorded as KI-001 in `known-issues.md` (finding 9).
- New tests pin back-to-back writes through a real StateProxy, delete-then-set, the echo replacing a stored reply, and a poll sync committing an older fetch over a stored reply (findings 2 and 7).

## Addendum

### 2026-12-15: the reply write-back is replaced by an own-write high-water guard

PR review (CodeRabbit) found two races that come from the write-back being a second, unordered writer of the cache beside `state_changed` events. In a burst, write A's reply and write B's reply are stored, then A's delayed echo (applied unconditionally by `apply_state_change`) steps the cache back, and a third write merges from the rolled-back entry and drops B's keys. A `set_state` reply arriving after `delete_entity`'s eviction was stored over the absent entry, so a later `set_state` merged the deleted entity's attributes.

The convergence decision removed the write-back (`store_write_reply` and its outcomes). `state_changed` events, synchronization commits, seeds and shutdown are again the cache's only writers of entity state. In its place `StateProxy.note_own_write(entity_id, reply)` records the reply's `last_updated` as a per-entity high-water mark, and `get_fresh_state` reports a miss while the cached entry is older than the mark, so `_set_state` takes its GET path until the write's event lands. `evict_deleted_entity` also clears the mark. A malformed reply still logs a WARNING and records nothing.

KI-001 (an `immediate=True` listener firing twice) and both race limitations go away, since the cache no longer shows a write before its event. Remaining limitations: `self.states` shows a write only once its event lands (as before this spec), and a merge can overwrite another writer's change whose event hasn't arrived.

### 2026-12-15: the mark is set before the write is sent

Two review findings showed the guard learned about a write only after it returned, from the reply. A removal event landing after two recreating writes popped the newer mark, so the first recreation's event made the cache look current. A write whose POST applied but whose reply was lost or unusable recorded no mark, so a retried `set_state` merged from the older entry and dropped the attributes the first POST added.

The rule is now: a write marks its entity before it is sent, and the mark lifts when the cache shows a state at least as new as HA's reply. `_own_write_marks` holds an `Instant`, or `UnconfirmedWrite.UNCONFIRMED` from `StateProxy.note_write_sent` until a usable reply replaces it. `get_fresh_state` always misses while the mark is unconfirmed. A failed send or a malformed reply leaves it unconfirmed, and the next write reads HA first. Both mark pops (removal event, `evict_deleted_entity`) are gone. `delete_entity` also calls `note_write_sent`, so an earlier write's delayed event can't put the deleted entity back in front of a later `set_state`. Overlapping writes on one entity remain the documented limitation.

### 2026-12-15: only the latest write's reply lifts the mark

The unconfirmed mark is now per write: `note_write_sent` returns a fresh `PendingWrite` and `note_own_write` takes it, lifting the mark only while it is still the entity's latest. A reply to a `set_state` sent before a `delete_entity` (or before a later `set_state`) no longer lowers the later operation's guard, so the deleted attributes can't come back through that write's event. The high-water comparison between replies is gone: the latest write's reply sets the mark. `delete_entity` overlapping a `set_state` on one entity, which can briefly drop a recreated entry from the cache, joins the documented overlapping-writes limitation.
