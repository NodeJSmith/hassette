# Design: What state changes do in AppTestHarness

**Date:** 2026-12-24
**Status:** ratified
**Mode:** sketch
**Issues:** #5035, #1345, #1344
**Prior art:** design/research/2026-12-24-harness-state-writes/prior-art.md

## Summary

`AppTestHarness` runs production's bus, scheduler and state cache (`StateProxy`), and swaps the app's `Api` for `FakeApi`. One dict, `StateProxy.states`, stands for two things: what Home Assistant knows (`self.api` reads) and what the app has cached (`self.states`). An app's `set_state` is recorded and answered but changes neither. `delete_entity` removes the entry and sends no event. Tests seed with `harness.set_state()` and send changes with `simulate_state_change()`, which makes them repeat the old value they just seeded.

This change gives the harness a copy of Home Assistant's states that is separate from the app's cache, makes an app's own writes change it and send the event that follows, works out the old value of a simulated change from it, and gives seeding one typed record.

Where things live:
- **Home Assistant's states:** a new class `FakeStates` in `src/hassette/testing/fake_states.py`, next to `fake_helpers.py`'s `HelperStore`. It stores raw `HassStateDict`s, applies one change at a time, and says what changed (old state, new state, or nothing). Copies go in and out. It sends nothing. Its owner is D2. What writes to it is in D2 too.
- **Sending the event for an app's write:** `FakeApi` (`src/hassette/testing/fake_api.py`), in the transport step that answers the `states/<entity_id>` POST and DELETE. It asks `FakeStates` what the write would change and sends that event; sending is what stores it.
- **Simulated changes:** `simulate_state_change` and `simulate_attribute_change` in `src/hassette/testing/_simulation.py`.
- **Seeding:** `set_state` and `set_states` in `src/hassette/testing/app_harness.py`, over a new `HassetteHarness.seed_states` in `src/hassette/testing/_harness.py`, which writes both places.
- **The harness root and its doubles** (`HarnessHassette`, `HarnessWebsocketService`, `OfflineApiResource`, `HarnessStateProxy`; D2 and D3): `src/hassette/testing/_harness_resources.py`.
- **State factories' return type** (`HassStateDict` instead of `dict[str, Any]`): `src/hassette/testing/_factories.py`.

Docs: `docs/pages/testing/harness.md` (Seeding State, State Changes, Attribute Changes, "What `self.api` Answers in a Test" and its warning), `index.md` ("Seed silently, then simulate"), `factories.md` ("The harness doesn't accept these dicts"), `time-control.md`, their snippets, `docs/pages/migration/testing.md` and its snippets, and an upgrade section in `docs/pages/operating/upgrading.md`. Also `tests/TESTING.md`, `.claude/rules/test-conventions.md`, `make_fake_api` in `tests/support/factories.py`, and `tools/release/wheel_smoke_harness.py` where they use what changes.

**hautomate:** its tests install hassette from the main clone. Every `simulate_state_change` call there passes `old_value`, so none has to change. A follow-up there can drop repeated old values and replace the 13 `require_harness().seed_state(...)` calls with `set_states([...])`.

**Out of scope:** service calls changing states, configurable outcomes (#1351), what `FakeApi.reset()` clears (#1353; it keeps leaving states alone), restored values (#4623), and values an app publishes through `self.integration`. `make_app` keeps its mocks.

**Upgrade notes cover** the behavior changes in D1, D4, D7 and D9, and that a `FakeApi` built by hand now needs a harness root (D2).

## Posture

- **Failure handling:** bad test input raises straight away and says how to fix it. No fallbacks: `simulate_attribute_change` never makes up an `"unknown"` state for an entity that wasn't seeded.
- **Compatibility:** break freely (pre-1.0), no aliases or shims. Upgrade notes in the docs, and a matching hautomate change after merge.
- **Scope:** all three issues, limited to what tests see for entity states.
- **Fidelity:** copy Home Assistant only for storing a state, removing one, and sending the `state_changed` event that follows. No other Home Assistant behavior, and `turn_on` and other service calls stay record-only.
- **Rollout:** one PR, no flag.
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: What happens after the app itself writes or deletes a state?

**Situation:** In production, `await self.api.set_state("sensor.visits", 5)` stores the value, `self.api` reads show it at once, and a `state_changed` event then updates `self.states` and runs matching handlers. In the harness the write is only recorded. A following `self.api.get_state` returns the seeded value, or raises if nothing was seeded, and no handler runs. `delete_entity` does change later reads but sends no event. So an app where one handler publishes a sensor and another reacts to it can't be tested without the test sending the second half by hand.

**Deciding factor:** a test sees what the app would see in production, without the test acting as Home Assistant.

**Options:**
- **A:** Record only, for deletes too, and document it.
- **B:** Store the write so `self.api` reads show it. No event, so `self.states` and handlers don't change.
- **C:** Store it and send the event, always.
- **D:** C, but only when the test turns it on, such as `AppTestHarness(..., follow_writes=True)`.

| | A | B | C | D |
|---|---|---|---|---|
| Write then `self.api` read | Old value | New value | New value | Depends on flag |
| `self.states` and handlers follow | No | No | Yes | Depends on flag |
| Catches an app that triggers itself in a loop | No | No | Yes | With the flag |
| Existing tests change | Tests of deletes | Few | Where an app writes states | None |
| Harness code | Least | Some | Most, about one small class | C plus a flag |
| What peers do | Appdaemon-Test-Framework, appdaemon-testing, NetDaemon mocks | None found | Home Assistant's own tests, Kubernetes fake client | None found |

Under C:
- A write that changes neither the value nor the attributes sends no event, as in Home Assistant, and keeps `last_changed` and `last_updated`. A write that changes only attributes keeps `last_changed`.
- Writing an entity that doesn't exist creates it: the event's old state is `None`. Deleting sends an event whose new state is `None`.
- The event goes through the bus like any other, so `simulate_*`, `start_app()` and `advance_time()` already wait for the handlers it runs. A test that calls an app method directly calls `await harness.drain()` afterwards. The docs say so.
- After `set_state`, `self.states` changes when the event is applied, not when the write returns. After `delete_entity`, the entity is gone from `self.states` as soon as the call returns, because production's `delete_entity` drops it from the cache itself; its handlers still run when the event is dispatched. The docs say both, and say not to rely on `self.states` showing a write within the same handler, as in production.
- `set_state` is still recorded in `harness.api.calls`, with what the app passed.

**Recommendation:** C. The tools that only record also fake the event bus, so no handler could run there. This harness runs the real bus and cache, so stopping halfway is the surprising choice. A flag would leave two behaviors to document, and the default would be the less accurate one.
**Pick A instead if** you want a test to show every state change in its own lines. **Pick B instead if** handlers starting by themselves is unwelcome but reads must be right. **Pick D instead if** you expect many existing tests to break.
**Reversibility:** hard after 1.0; tests will rely on which handlers run.
**Ratified:** Chose C, store the write and always send the event, over record only (A), storing without an event (B) or a flag (D), so a test sees what the app would see in production, accepting that handlers now run in tests where an app writes or deletes a state.

### D2: Where does the harness keep Home Assistant's states?

**Situation:** Under D1's B, C or D, `self.api` reads and `self.states` must be able to differ for a moment, so one dict can't serve both. Besides `FakeApi`, two other places in the harness stand in for Home Assistant: the root's offline WebSocket and REST doubles (`HarnessWebsocketService` and `OfflineApiResource` in `src/hassette/testing/_harness_resources.py`), which always answer "no states". `HassetteHarness.seed_state` is used by hassette's own bus tests, which have no `FakeApi`, and by hautomate through `harness.require_harness().seed_state(...)`.

**Deciding factor:** no way to change one copy and forget the other.

**Options:**
- **A:** On the harness root, `HarnessHassette`. `seed_state` writes it together with the cache, `FakeApi` reads and writes it, and the root's offline doubles answer state reads from it.
- **B:** On `FakeApi`, beside `helper_store`. `AppTestHarness` writes both on seeding.
- **C:** No second copy: an app's write goes straight into `StateProxy.states`, and the event is sent afterwards.

| | A | B | C |
|---|---|---|---|
| `self.api` and `self.states` can differ, as in production | Yes | Yes | No, `self.states` is early |
| `require_harness().seed_state()` reaches `self.api` reads | Yes | No, silently | Yes |
| A state sync in a test keeps the seeds | Yes | No, wipes the cache | No, wipes them |
| Fits what's there | One root, one Home Assistant | Matches `helper_store` | Today's shape |
| New coupling | `FakeApi` needs a harness root | None | None |
| What peers do | Kubernetes fake: the fake server is shared, each client has its own cache | None found | AppDaemon writes its cache early |

Under A, three things write the root's copy:
- **Seeding**, through `HassetteHarness.seed_states`, together with the cache.
- **Sending an event:** `HarnessHassette` overrides `send_event` to store a `state_changed` event's new state, or remove the entity, before it queues the event. Every `state_changed` event goes through it: an app's write, a `simulate_*` call, `simulate_event` with an event from `create_state_change_event`, and `harness.require_harness().send_event(...)`. No sender stores anything itself.
- **`HassetteHarness.reset()`**, which clears it before resetting `StateProxy`, whose new sync would otherwise read the old seeds back.

**Recommendation:** A. There is one Home Assistant behind a harness, and everything that stands in for it should give the same answer. With B, a leftover `seed_state` call would change what `self.states` says but not what `self.api` says. With C, a test passes for an app that reads `self.states` right after a write, which fails in production.
**Pick B instead if** keeping the fake's data in one class matters more than the offline doubles agreeing. **Pick C instead if** you want the smallest change and accept `self.states` being early.
**Reversibility:** easy; tests don't see where it lives.
**Ratified:** Chose A, one copy on the harness root shared by seeding, `FakeApi` and the offline doubles, over keeping it on `FakeApi` (B) or writing the cache directly (C), so nothing that stands in for Home Assistant can disagree with the rest, accepting that `FakeApi` needs a harness root.

### D3: How does `set_state` merge attributes when the clock is frozen?

**Situation:** Production's `set_state` keeps attributes the app didn't name. To save a request it takes the current ones from the cache, once the cache's `last_updated` shows it has caught up with the app's previous write. In a test the clock is frozen, so the seed and every write have the same `last_updated`, and the cache always looks caught up. A probe wrote `{"a": 1}` and then `{"b": 2}` to a seeded entity, and `a` was lost. Production doesn't have this problem because its clock moves.

**Deciding factor:** the merge is right, and states keep the exact clock time that tests compare against.

**Options:**
- **A:** Under the harness, `set_state` always reads the current attributes from the fake Home Assistant: `HarnessStateProxy` answers "not in the cache" to that one question (`get_fresh_state`). `make_fake_api` already does this in hassette's unit tests.
- **B:** Stamp each change at least 1µs after the entity's last one. States then read as 1µs in the future, so `now - last_changed` is negative.

| | A | B |
|---|---|---|
| Attributes merge correctly | Yes | Yes |
| Timestamps equal the harness clock | Yes | No |
| Runs production's cache shortcut | No | Yes |
| New code | One small override | Stamping rule in every writer |
| What peers do | pyscript, inside Home Assistant, reads the real state | None found; Home Assistant doesn't separate the stamps |

`tests/integration/test_state_proxy_write_hints.py` tests the shortcut itself, but on `HarnessStateProxy`, which its helper `build_state_proxy` (`tests/integration/state_proxy_helpers.py`) picks only because it doesn't poll. With A applied, 9 of those tests fail and no other state, API or harness test does (2,566 passed). Under A the helper switches to its own no-poll subclass of the real `StateProxy`; the tests and what they assert stay as they are, because they check production behavior.

**Recommendation:** A. Production has this same path for a stale cache, and the shortcut keeps its own tests.
**Pick B instead if** you want the harness to run the cache shortcut too.
**Reversibility:** easy.
**Ratified:** Chose A, always read the current attributes from the fake Home Assistant, over stamping changes 1µs apart (B), so attributes merge correctly and timestamps stay exact, accepting that the harness doesn't run production's cache shortcut.

### D4: How does a test say "this entity changed"?

**Situation:** `simulate_state_change("binary_sensor.door", old_value="off", new_value="on")` asks for an old value the harness already has. A common hautomate pattern is worse: `set_state(door, "on")` and then `simulate_state_change(door, old_value="off", new_value="on")`, which seeds the new state first and then has to invent the old one. With Home Assistant's states kept separately, the harness can work out everything but the new value.

**Deciding factor:** the usual change needs only the entity and its new value, and silent seeding can't run handlers by accident.

**Options:**
- **A:** Keep `simulate_state_change` and `simulate_attribute_change`, and make the old value optional: `simulate_state_change(door, new_value="on")`.
- **B:** One verb, as in Home Assistant's tests: once the app has started, `harness.set_state(door, "on")` changes the state and runs handlers. Silent seeding after the start gets its own method.
- **C:** As A, but without `old_value` and `old_attrs`. A made-up history goes through `simulate_event(create_state_change_event(...))`.

| | A | B | C |
|---|---|---|---|
| The usual change | One line | One line, shortest | One line |
| Name says whether handlers run | Yes | Depends on whether the app started | Yes |
| Impossible or out-of-order histories | Optional arguments | Through an event | Through an event |
| hautomate calls that change | None | About 340 `set_state` calls to check | 87 |
| Matches the other `simulate_*` methods | Yes | No | Yes |
| What peers do | appdaemon-testing: old value inferred, `previous=` overrides it | Home Assistant's tests | None found |

Under A:
- The change reaches Home Assistant's states when its event is sent (D2), and the handlers are then waited for, as today.
- An omitted `old_value` or `old_attrs` comes from the stored state, with its real `last_changed`. A given one overrides only itself.
- `old_value=None` still means "didn't exist", and `new_value=None` still means "removed". Omitting is different from `None`.
- `new_attrs` keeps today's rule: omitted keeps the current attributes, given replaces them all.
- The new state's `last_changed` follows the event's own old state: it is kept when the two values are equal, and is the harness clock's current time when they differ. An `old_value` that matches the stored value keeps the stored `last_changed`; any other given `old_value` is stamped with the current time, as today.
- `simulate_attribute_change` takes the old attribute from the stored state. D9 covers when it can't.
- `set_state` and `set_states` stay silent whenever they are called, and write both places.

**Recommendation:** A. With the old value inferred, the call is already what Home Assistant's tests do, and the name still says it runs handlers. Changing what `set_state` does once the app starts would make the same line do two things.
**Pick B instead if** you'd rather tests read like Home Assistant's and don't mind the rewrite. **Pick C instead if** you want one way to give a history.
**Reversibility:** A to C is easy later; B is hard to undo.
**Ratified:** Chose A, keep the `simulate_*` methods with the old value optional, over one `set_state` verb that runs handlers once the app has started (B) or dropping the old value entirely (C), so the usual change needs only the new value and the name still says handlers run, accepting two verbs and an override for made-up histories.

### D5: The test omits the old value and nothing was seeded. What happens?

**Situation:** `simulate_state_change("binary_sensor.motion", new_value="on")` on an entity the harness has never seen. Either the entity appears (old state `None`) or the test forgot to seed it. A probe showed that an event with no old state runs plain and `changed_to="on"` handlers, but not `changed_from="off"` ones, and nothing says why.

**Deciding factor:** a forgotten seed or a mistyped entity id is easy to notice.

**Options:**
- **A:** Raise, saying to seed it with `set_state`, or pass `old_value=None` for a new entity.
- **B:** Treat it as a new entity, as when the app itself writes one.

| | A | B |
|---|---|---|
| Shortest first test | Seed, then change | One line |
| Mistyped entity id | Error naming it | Handler doesn't run, no reason given |
| `changed_from` handler | Error | Silently doesn't run |
| Same rule as an app's own write | No | Yes |
| Creating an entity in a test | `old_value=None` | Nothing extra |
| What peers do | None found | Home Assistant, appdaemon-testing |

**Recommendation:** A. An app's write to a new entity is normal, but in a test an unseeded entity is usually a mistake, and `old_value=None` already says "new entity" when it isn't. This departs from peers. Home Assistant has no choice, because its state machine can't tell a test from an integration.
**Pick B instead if** short tests matter more than catching the mistake.
**Reversibility:** easy from A to B, hard the other way.
**Ratified:** Chose A, raise and name both fixes, over treating the entity as new (B), so a forgotten seed or mistyped id is noticed, accepting that this departs from peers and that a test's first change needs a seed or an explicit old value.

### D6: The test omits the old value and nothing would change. What happens?

**Situation:** The door is seeded `"on"` and the test calls `simulate_state_change(door, new_value="on")`. Home Assistant would send no event. This is what the hautomate pattern in D4 turns into if someone deletes `old_value` but keeps the seed of the new state.

**Deciding factor:** a test whose handler never ran says why.

**Options:**
- **A:** Raise: "`binary_sensor.door` is already 'on', so Home Assistant would send nothing."
- **B:** Send nothing and return, as Home Assistant does. The method then sometimes has no event to return.
- **C:** Send an event whose old and new states are equal.

| | A | B | C |
|---|---|---|---|
| Test learns why its handler didn't run | Yes | No | No |
| Always returns an event | Yes, or raises | No | Yes |
| Can show that repeating a state does nothing | No | Yes | No |
| Sends something Home Assistant never would | No | No | Yes |
| What peers do | None found | Home Assistant, appdaemon-testing | None found |

**Recommendation:** A. It applies only when nothing about the old state was passed. With `old_value` or `old_attrs` given, the event is always sent, as today.
**Pick B instead if** tests should be able to check that repeating a state does nothing. An app's own unchanged write already behaves that way under D1's C.
**Reversibility:** easy.
**Ratified:** Chose A, raise and say the entity already has that state, over sending nothing (B) or sending an event with equal states (C), so a test whose handler couldn't run says why, accepting that a test can't use this call to show that repeating a state does nothing.

### D7: What does a test pass to seed a full state, or several?

**Situation:** Tests can seed three ways. `set_state(entity_id, state, **attributes)` can't set timestamps, or an attribute that is itself called `entity_id` (which every light group has). `set_states({"light.a": "on", "sensor.b": ("5", {...})})` has the same first limit. The `make_*_state_dict` factories build complete states, but the harness doesn't accept them. hautomate works around that in 13 places with `harness.require_harness().seed_state(id, cast("HassStateDict", make_state_dict(...)))`, mostly to say "it has been off for an hour".

**Deciding factor:** one shape that can say everything, and no cast.

**Options:**
- **A:** `set_states([...])` takes `HassStateDict`s, the shape the factories return and Home Assistant sends: `set_states([make_state_dict(DOOR, "off", last_changed=an_hour_ago)])`. The mapping form goes. `set_state(...)` stays as the short form for one entity.
- **B:** A, and `set_states` keeps the mapping form too.
- **C:** Typed state models, such as `LightState`.
- **D:** A new small dataclass for seeds.

| | A | B | C | D |
|---|---|---|---|---|
| Timestamps, context, any attribute name | Yes | Yes | Yes | Yes |
| Works with today's factories | Yes | Yes | No | No |
| Shapes to learn | One, plus the short form | Two, plus the short form | One, plus the short form | One more than today |
| Two plain states | Two factory calls | `{"light.a": "on", ...}` | Longest | Two constructors |
| New code | Least | A little more | Converting models back to raw | A class and its conversion |
| Calls to rewrite | 7 in hassette, 0 in hautomate | None | 7 | 7 |
| What peers do | Appdaemon-Test-Framework: arguments, with timestamps | None found | Home Assistant `mock_restore_cache([State(...)])` | None found |

Under every option:
- The whole batch is checked before anything is stored: valid entity ids, no entity twice, a state that isn't `None`, attributes that are a mapping. A bad entry raises `ValueError` naming it, and nothing is seeded. No peer checks first, but #1345 asks for it and it is one loop.
- Values that aren't text are converted with `str()`, as Home Assistant does for the app's own writes.
- Timestamps and context given in a record are kept. Missing ones are filled in from the harness clock.
- The batch is checked and stored by one new method, `HassetteHarness.seed_states(records)`. `set_state`, `set_states` and `HassetteHarness.seed_state` all call it, and it doesn't loop over `seed_state`. `seed_state(entity_id, record)` raises `ValueError` when the record names a different entity.
- The batch is stored in one step, so no handler on the event loop sees half of it. The docs say a sync app's worker thread could.

**Recommendation:** A. The record already exists and the factories already build it. The mapping form saves a few characters and is a second way to say the same thing.
**Pick B instead if** you want the short form for several plain states. **Pick C instead if** seeding should read like app code. Accepting C alongside A was considered: hassette has no typed-to-raw conversion, and a probe of Pydantic's own export gave `True` for a light that is `"on"`, `current_cover_position` for `current_position`, and a zoned timestamp for an `input_datetime`. It would need a reverse converter per value type, including classes users write. **Pick D instead if** you want raw dicts out of the public test API.
**Reversibility:** adding B later is easy; removing it later isn't.
**Ratified:** Chose A, a list of `HassStateDict`s, over also keeping the mapping form (B), typed state models (C, alone or alongside A) or a new dataclass (D), so one existing shape says everything without a cast, accepting a factory call per entity and that seeded attributes keep the Python types the test passed (a tuple stays a tuple until the app writes the entity); typed models can be added later without breaking tests.

### D8: How does a seed order itself against events already sent?

**Situation:** Under D1 an app's write reaches `self.api` at once and `self.states` when its queued event is applied, while seeding writes both at once. So a seed can overtake a write. When a test calls an app method that writes "A" and then seeds "10" without `drain()`, the queued event arrives last: `self.api` says 10, `self.states` says "A", and nothing raises. A probe on `30079a45c` that sent the event by hand ended that way.

**Deciding factor:** the seed always wins, because it is the last thing the test said.

**Options:**
- **A:** Seeding first waits until every event already sent has been applied to the cache, then writes both copies. It doesn't wait for their handlers, and the wait has a timeout.
- **B:** Seeding raises if an event is still queued, and says to call `await harness.drain()` first.
- **C:** A seed goes through the event queue as an update that runs no handlers.
- **D:** Leave it, and document that a test drains before it re-seeds.

| | A | B | C | D |
|---|---|---|---|---|
| Both copies agree afterwards | Yes | Yes, once the test drains | Yes | No |
| Test with the forgotten `drain()` | Works | Fails, naming the fix | Works | Silently wrong |
| Can fail because of an unrelated event | No | Yes, unless limited to the same entity | No | No |
| `self.states` shows the seed when `set_state` returns | Yes | Yes | Only if it also waits | Yes |
| New code | A short wait before seeding | One check and a message | A new kind of event through production's dispatch | None |
| What peers do | None found | None found | Kubernetes fake: seeds and writes share one path | None found |

The wait covers only events in transit (`BusService.dispatch_inbound_count`). `await_dispatch_idle` also waits for handlers, so it would hang a seed made while a handler is waiting for the test. When the wait times out, seeding raises `TimeoutError` naming the entities being seeded and how many events are still in transit, and stores nothing. The wait sits in `HassetteHarness.seed_states` (D7), so every way of seeding gets it. A test pins the sequence above, and that a seed returns while a handler is still running.

**Recommendation:** A. Seeding a value means "this is the state now", and the wait makes that true without the test knowing about the queue.
**Pick B instead if** tests should spell out every wait. **Pick C instead if** seeds should be ordered exactly with events. **Pick D instead if** no extra code is worth more than the silent mismatch.
**Reversibility:** easy.
**Ratified:** Chose A, wait for sent events to reach the cache before seeding, over raising (B), seeding through the queue (C) or documenting it (D), so a seed always wins and both copies agree, accepting a short bounded wait in every seed.

### D9: `simulate_attribute_change` is called without an old value it can work out. What happens?

**Situation:** D5 and D6 settle this for a whole state. For one attribute there are three cases, all with `old_value` omitted:
1. The entity isn't seeded, but the test passes `state=`, which gives the value the entity has both before and after the change.
2. The entity is seeded without that attribute, such as `brightness` on a light that is off. Or the name is mistyped.
3. The attribute already has the new value.

In each, sending an event anyway means the attribute's handler can fail to run with no reason given.

**Deciding factor:** the same as D5 and D6: a mistake in the test is easy to notice.

**Options:**
- **A:** Raise in all three. The message says to seed the entity and the attribute, or to pass `old_value` (`None` for an attribute that is new).
- **B:** Send an event anyway: `state=` stands in for a seed, a missing attribute shows as added, and an unchanged one gives equal states.

| | A | B |
|---|---|---|
| Mistyped entity id or attribute name | Error naming it | Passes silently |
| Attribute that really is new | One more argument | Nothing extra |
| Same rule as whole states | Yes | No |
| Calls that work today | Unchanged, except an unseeded entity with `old_value` and no `state=`, which now raises | Same |
| What peers do | None found | appdaemon-testing: a missing attribute's old value is `None`; an unchanged one sends nothing |

"Omitted" means the test's own arguments: the method hands `old_attrs` to `simulate_state_change` itself, and that must not turn off the check. With `old_value` given, the event is always sent, as today, and `state=` keeps its meaning, overriding the stored value both before and after. An unseeded entity with `old_value` but no `state=` raises too, because the Posture allows no made-up `"unknown"`. `test_simulate_attribute_change_without_set_state` in `tests/integration/test_app_test_harness.py` pins the old behavior and changes to expect the error.

**Recommendation:** A. One rule covers both methods.
**Pick B instead if** short attribute tests matter more. Home Assistant adds and drops attributes more often than entities.
**Reversibility:** easy from A to B, hard the other way.
**Ratified:** Chose A, raise in all three cases, over sending an event anyway (B), so both `simulate_*` methods follow one rule and a mistyped name is noticed, accepting one more argument when an attribute really is new.

## Assumed

- An event sent from the fake's transport during an app's write is covered by the existing waits: the handlers for two writes made in one handler had finished when `simulate_state_change` returned. Evidence: throwaway probe on `30079a45c`, 2026-12-24; `src/hassette/core/core.py` (`send_event` counts an event from the moment it is sent).
- The cache is updated from an event before any handler runs, in the order events are sent. Evidence: `src/hassette/core/bus_service.py` (`apply_to_state_cache`, awaited ahead of the fan-out).
- `StateProxy` and `DomainStates` no longer compare `last_updated`, so equal timestamps matter only to `get_fresh_state`. Evidence: `src/hassette/core/state_proxy.py` (`apply_state_change` docstring), `src/hassette/state_manager/state_manager.py:136`, `src/hassette/core/state_proxy_write_hints.py` (`get_fresh_state`).
- Home Assistant sends no `state_changed` for an unchanged write, keeps `last_changed` when only attributes change, and gives a new entity's event an old state of `None`. Evidence: `homeassistant/core.py` (`async_set_internal`) at `29df86d`, read directly.
- No hautomate app writes or deletes a state through `self.api`, so D1 changes none of its tests. Evidence: a search of hautomate for `api.set_state` and `api.delete_entity` outside its tests, 2026-12-24, found none.
- Factories called in a test body stamp states with the harness clock. Evidence: throwaway probe; `src/hassette/testing/_factories.py` (`default_timestamp`).
- Omission can be told apart from `None` with the existing `NOT_PROVIDED` sentinel. Evidence: `src/hassette/const/misc.py`, used the same way in `src/hassette/task_bucket/task_bucket.py`.

## Build

- [x] Implementation and tests committed
- [ ] Docs (written; page reviews not run yet)
- [ ] Ship-time challenge

**Calls made during the build:**
- `simulate_attribute_change(..., old_value=None)` leaves an attribute the entity doesn't have out of the old state, where the old code put it there as `None`: D9 says `None` means the attribute is new, and in production a new attribute is absent, so `changed_from=C.Missing()` matches.
- "Nothing changed" compares attributes as JSON, for an app's write and a simulated change alike: a seeded tuple stays a tuple (D7), so a plain comparison would send an event Home Assistant wouldn't.
- `FakeApi` raises `TypeError` when built on anything but a harness root: a mock root would otherwise answer reads with mocks.
- The bad-input errors in D5, D6 and D9 are `ValueError`, matching D7.
