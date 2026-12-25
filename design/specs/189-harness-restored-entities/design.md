# Design: Arrange restored entity values in AppTestHarness

**Date:** 2026-12-25
**Status:** ratified
**Mode:** sketch
**Issues:** #4623
**Prior art:** design/research/2026-12-04-harness-lifecycle-arrangement/research.md

## Summary

An app declares its own Home Assistant entities with `self.integration.add_sensor()` and its siblings. Production saves each entity's value and attributes in `hassette-state.db` and restores them at the next start, so `on_initialize` can read what the last run left. `AppTestHarness` keeps entities in memory only, and its integration service always starts empty, so a test can't cover that path. hautomate's tablet tests, for example, turn the night switch on after the start, and can't test an app that starts at night.

This change lets a test supply the values the last run saved, and documents how to check what the current run leaves for the next one.

Where things live:

- **The public way in (D2, D3, D4):** `AppTestHarness` in `src/hassette/testing/app_harness.py`, next to `store=`.
- **The supplied values, until the app's declarations commit:** `HarnessIntegrationService` in `src/hassette/testing/_harness_resources.py`, keyed by app instance and entity key. A supplied value has no platform or declaration, so it can't go in the base class's `_entities`, which needs both. Until the app's commit, the service answers `committed()` with the supplied value, paired with the declaration being asked about, and `entities()` includes the supplied values, each under a placeholder declaration (before the commit, only `Integration._commit_declarations` needs this, and it checks just whether the list is empty). When the commit starts, the service moves them into `_entities`, each under its declaration, or still under the placeholder if the app didn't declare the key. Production's `commit_job` then restores, counts and replaces them as it does stored rows.
- **The restore rules:** unchanged, in `resolve_state` (`src/hassette/integration/declarations.py`) and `IntegrationService.initial_state`. `IntegrationService.commit_job` (`src/hassette/core/integration_service.py`) needs no edit: it reads `_entities`, which holds the supplied values by the time it runs.
- **Checking the supplied values:** a function in `src/hassette/integration/declarations.py`, beside `check_value`, because which types an entity can hold is that module's knowledge.
- **Docs:** `docs/pages/testing/harness.md` (a section after "Seeding the App Store" that also says what happens to an undeclared key, a rejected value and an entity that changed platform; the constructor snippet and table, adding to its `tmp_path` row that the app store survives between two blocks on one directory and declared entities don't, with a pointer to `restored_entities`, "Declared Buttons, Switches and Sensors", "Nothing is saved"), a restore-test snippet, and "Testing" in `docs/pages/core-concepts/apps/integration-entities.md`.

**Out of scope:** `make_app` (its app never starts, so it never commits), `HassetteHarness`, failed writes and damaged files (they need the real service, as the harness service's docstring says), and moving hautomate's tests.

## Posture

- **Failure handling:** misuse raises at the call that got it wrong and names the fix. No fallbacks.
- **Compatibility:** break freely (pre-1.0, no shims). Existing tests need no change.
- **Scope:** what #4623 asks for, on `AppTestHarness` only.
- **Rollout:** ships outright in one PR, docs included, no flag.
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: Do the harness's entities stay in memory, or go into a real file?

**Situation:** The harness never writes declared entities anywhere. The app store (`self.store`) is different: the harness gives it a real file in its data directory, so two harness blocks that share a `tmp_path` already behave like a restart for the store. They don't for entities, which start empty in the second block. A real entity file would fix that and exercise production's own encoding, but a file record needs the entity's full declaration, so a test can't easily write one by hand. It would have to run the app once to produce it.

A probe ran both on the same app. Swapping in production's file code worked, and restored a number and a timestamp in a second block. Its median was 368 ms for one block, against 326 ms in memory (25 runs each, one machine).

**Deciding factor:** a test says "the last run left X" directly, without staging the last run.

**Options:**
- **A:** Stay in memory. The test supplies the saved values.
- **B:** Use the real file. A restart is two blocks sharing a `tmp_path`; nothing new to call.
- **C:** Use the real file, and also let a test supply values.
- **D:** Use the real file only when the test passes `tmp_path`, and memory otherwise. Supplied values win over the file's.

| | A | B | C | D |
|---|---|---|---|---|
| Arrange "it was 21.5" | One line | Run the app once to set it | One line | One line |
| Arrange a value an older version of the app saved | One line | Needs a second app class | One line | One line |
| Run the app twice on one `tmp_path` | Entities start empty, the store doesn't | Both survive | Both survive | Both survive |
| Covers the file encoding | No | Yes | Yes | Only with `tmp_path` |
| Cost per test | None | About 40 ms, in every test | About 40 ms, in every test | About 40 ms, only with `tmp_path` |
| Code | A few overrides in the harness service, and a check on supplied values | Remove the overrides | Overrides go, plus writing records without a declaration | Both paths, and a rule for which value wins |
| What peers do | Home Assistant: tests supply restored states, over in-memory storage | Home Assistant can also save and reload within a test, still in memory | None found | None found |

**Recommendation:** A, because it arranges a value in one line, costs other tests nothing, and leaves one way to do it. D also does the first two, but adds a second route that depends on an argument about directories. The encoding is hassette's own code, already covered by its tests, not something an app author needs to check.
**Pick B instead if** you want tests to prove restarts by running the app twice, and don't mind staging the first run. **Pick C instead if** a store that survives on a shared `tmp_path` while entities don't will confuse people more than the 40 ms costs. **Pick D instead if** you want that restart without slowing other tests, and accept that an argument about directories also decides how entities are saved.
**Reversibility:** easy; the file can be added later without changing how a test supplies values
**Ratified:** Chose staying in memory with test-supplied values (A) over a real entity file (B), both (C) or a real file only with `tmp_path` (D), to let a test state what the last run left in one line at no cost to other tests, accepting that entities don't survive between two harness blocks on one `tmp_path` while the app store does, and that the file encoding isn't exercised.

### D2: Where does a test supply the saved values?

**Situation:** The harness has two styles. States and helpers use methods, called before `start_app()` on a harness built with `start_app=False`. The app store uses a constructor argument, `store={...}`, and the app can start on entry. Saved entity values only matter before the app starts: once it has committed its entities, supplying one does nothing. hautomate builds a harness in over 500 places, and one of them uses `start_app=False`.

**Deciding factor:** a saved value can only be supplied where it has an effect.

**Options:**
- **A:** A constructor argument, like `store=`: `AppTestHarness(App, config, <name>={"visits": 21.5})`.
- **B:** A method called before `start_app()`, like `seed_helper()`: `harness.<name>("visits", 21.5)`.
- **C:** Both.

Entities are named by the key the app declared them with (`"visits"`), in every option. Keys are unique within one run's declarations, so a bare key finds its entity. It doesn't say which platform saved the value last time, so the value counts as saved by the platform the app declares now.

| | A | B | C |
|---|---|---|---|
| Lines for the common test | 0 extra | 3 extra (`start_app=False`, the call, `start_app()`) | 0 extra |
| Can be called too late | No | Yes, so it needs an error | Yes, so it needs an error |
| Matches how the store's saved values are supplied | Yes | No | Partly |
| A fixture yields an unstarted harness and each test arranges its own | No, the test builds its own harness | Yes | Yes |
| Ways to do it | One | One | Two |
| What peers do | None found for restored values | Home Assistant: `mock_restore_cache(hass, [...])` before setup | None found |

**Recommendation:** A, because it can't be called too late and it matches `store=`, the other thing a test says about the last run. It departs from Home Assistant, whose `hass` fixture has no constructor for the test to call.
**Pick B instead if** you expect shared fixtures that hand each test an unstarted harness. **Pick C instead if** you want both and accept two ways to do one thing.
**Reversibility:** hard once released (public API); adding B later is easy
**Ratified:** Chose a constructor argument keyed by entity key (A) over a method called before `start_app()` (B) or both (C), so a value can't be supplied too late and it reads like `store=`, accepting that a fixture which yields an unstarted harness can't leave this arrangement to each test, and that a test can't cover an entity that kept its key but changed platform, whose saved value production ignores (the docs say so).

### D3: How does a test supply attributes?

**Situation:** A saved entity has a value and, sometimes, attributes. Most tests only care about the value.

**Deciding factor:** the value-only case stays bare, with no new type for the rest.

**Options:**
- **A:** Give either the bare value, or an `EntityState(21.5, {"unit": "x"})`. `EntityState` is already public in `hassette.integration`, and is what `harness.integration_entities` returns for each entity's state.
- **B:** Bare values only. Attributes can't be arranged.
- **C:** Always `EntityState`.

| | A | B | C |
|---|---|---|---|
| Value-only test | Bare value | Bare value | Wrapped, plus an import |
| Attributes | Yes | No | Yes |
| Reuse a state read from another harness | Yes | Value only | Yes |
| Accepted forms | Two | One | One |
| What peers do | None found | None found | Home Assistant takes full `State` objects |

**Recommendation:** A, because it adds no type and lets a test pass a state it read from one harness straight into another. The docs already have tests import from `hassette.integration`, so `hassette.testing` doesn't re-export it.
**Pick B instead if** nothing restores attributes in practice. **Pick C instead if** one accepted form matters more than short tests.
**Reversibility:** easy to loosen, hard to tighten once released
**Ratified:** Chose accepting a bare value or an `EntityState` (A) over bare values only (B) or always `EntityState` (C), to keep value-only tests short and let one harness's states feed another, accepting two input forms, an import from `hassette.integration` for the second, and that a supplied state marked unavailable is restored as unknown, as after a real restart.

### D4: What is it called?

**Situation:** The harness already has `store=`, `integration_entities` (the app's declared entities and their current states), and `set_state()` for Home Assistant's own entities. The name must say "values from the last run" and not suggest Home Assistant states such as `light.kitchen`.

**Deciding factor:** someone who hasn't read the docs guesses right.

**Options:**
- **A:** `restored_entities={"visits": 21.5}`
- **B:** `integration_entities={"visits": 21.5}`, matching the property
- **C:** `entities={"visits": 21.5}`
- **D:** `saved_entities={"visits": 21.5}`

| | A | B | C | D |
|---|---|---|---|---|
| Says it's from the last run | Yes | No | No | Yes |
| Not mistaken for Home Assistant states | Mostly | Yes | No | Mostly |
| Uses the docs' word | Yes, "restores it at the next start" | Yes, the property's | No | No, the docs say "stores" |
| Same name, same thing | Yes | No: the property is the current state | Yes | Yes |
| What peers do | Home Assistant: `mock_restore_cache` | None found | None found | None found |

**Recommendation:** A, because "restored" is the word the docs and Home Assistant both use.
**Pick B instead if** matching the property matters more than saying when. **Pick C instead if** you want it as short as `store=`. **Pick D instead if** "saved" reads more naturally to you than "restored".
**Reversibility:** hard once released (public API)
**Ratified:** Chose `restored_entities` (A) over `integration_entities` (B), `entities` (C) or `saved_entities` (D), to use the word the docs and Home Assistant use for last-run values, accepting that a reader could still take it for Home Assistant entities such as `light.kitchen`, whose IDs raise as invalid keys.

### D5: What if a supplied value doesn't match what the app declares?

**Situation:** Three mismatches are possible once the app has declared its entities:
- **The key isn't declared**, through a typo or because the app no longer declares it. Production deletes the saved value without a warning; only the commit's log line counts it as removed.
- **The declaration rejects the value**, such as a number on what is now an enum sensor. Production resets it to the default and logs a warning.
- **The key is a button**, which has no value to restore.

The second is documented behavior an app author may want to test. #4623 asks for the first to behave as in production. A value no entity could ever hold, such as a list or an invalid key, isn't a mismatch: it raises from the constructor.

**Deciding factor:** the harness behaves as production does.

**Options:**
- **A:** All three behave as in production. An undeclared key and a button are ignored, a rejected value resets with a warning.
- **B:** An undeclared key or a button raises when the app starts. A rejected value behaves as in production.
- **C:** All three raise.
- **D:** As A, plus a harness warning at the first commit that names each supplied key the app didn't declare, or declared as a button.

| | A | B | C | D |
|---|---|---|---|---|
| A typo in a key | The handle reads its default, so an assertion on the restored value fails | Named by an error | Named by an error | As A, with the key named in the log; pytest hides a passing test's logs |
| A shared fixture supplies values for entities only some configs declare | Works | Raises | Raises | Works, with a warning in each such test |
| Test how the app handles a value its new declaration rejects | Yes | Yes | No | Yes |
| Matches #4623's criterion | Yes | No | No | Yes |
| Harness-only rules | None | One | Two | One |
| What peers do | Home Assistant ignores a restored state no entity asks for | None found | None found | None found |

**Recommendation:** A, because a mismatch then teaches the test what production would do. It also matches the earlier choice that an unused `set_outcome` doesn't fail a test (spec 188). The cost is a typo that shows up as a missing value, not as a named error.
**Pick B instead if** a clear error for a typo is worth more than sharing fixtures. **Pick C instead if** you'd never test a changed declaration. **Pick D instead if** you want the key named in a failing test's log and don't mind the noise from shared fixtures.
**Reversibility:** easy to loosen, hard to tighten once released
**Ratified:** Chose production's behavior for all three mismatches (A) over raising for an undeclared key or button (B), raising for every mismatch (C) or adding a warning (D), so the harness adds no rules of its own and shared fixtures can supply unused values, accepting that a mistyped key shows up as a missing value and not as a named error.

### D6: How does a test check what the next run would restore?

**Situation:** #4623 also asks that a test can read the saved value after the app sets it. Production saves a value before it updates memory, so an entity's current state is its saved state. `harness.integration_entities` already lists those states. There are two exceptions. `set_unavailable()` clears the saved value and doesn't save the mark, so after a restart the entity is unknown. And a value the app sets in `on_shutdown` lands as the block ends, when the property already raises. A full restart test can feed the first block's states into a second harness.

**Deciding factor:** no new API unless it does something the existing property can't.

**Options:**
- **A:** Nothing new. Document `integration_entities` for this, with both exceptions and a two-block restart example. The docs say in a sentence that awaiting `harness.app.on_shutdown()` inside the block shows what it sets, and that the hook then runs again at exit.
- **B:** A new property that returns what would be saved, by key, in the form D2's argument takes.
- **C:** A restart helper that ends the run and starts a new one from what it saved.
- **D:** Keep `integration_entities` readable after the block exits, as `app_failures()` is, showing the values left after shutdown.

| | A | B | C | D |
|---|---|---|---|---|
| Check one saved value | Find the entity in a list | Look it up by key | Look it up by key | Find the entity in a list |
| Carry everything into a second harness | A one-line dict comprehension | Pass the property | One call | A one-line dict comprehension |
| Shows unavailable as unknown | After the restart | At once | After the restart | After the restart |
| Shows values set in `on_shutdown` | Only if the test calls the hook, which then runs twice | Same as A | Yes | Yes |
| New public API | None | One property | One method, and a harness that runs twice | None, but a second exception to "a closed harness raises" |
| Two properties that nearly agree | No | Yes | No | No |
| What peers do | None found | Home Assistant: tests read the fake storage dict | Home Assistant: `async_mock_restore_state_shutdown_restart` | None found |

**Recommendation:** A, because the property already holds the answer. It departs from Home Assistant, whose states and saved states are separate things; here they are one.
**Pick B instead if** you expect many tests to look up saved values by key. **Pick C instead if** restart tests become common; it would undo the rule that a harness runs its app once. **Pick D instead if** apps commonly save values in `on_shutdown`; the hook is meant for teardown.
**Reversibility:** easy; B, C or D can be added later
**Ratified:** Chose documenting `integration_entities` (A) over a by-key property (B), a restart helper (C) or keeping the property readable after exit (D), to add no API for an answer the harness already gives, accepting a list lookup for one value, that an unavailable entity shows as unknown only after the second harness starts, and that a value set in `on_shutdown`, a hook meant for teardown, needs the test to call the hook itself.

## Assumed

- A value placed in the harness's integration service before `start_app()` reaches a handle in `on_initialize` and survives the commit, with no other change. Evidence: a throwaway test on `865448394` that wrote to `IntegrationService._entities`.
- Handles read restored state through `IntegrationService.committed()`, and `commit_job` reads the dict directly. Evidence: `Integration._read_state` in `src/hassette/integration/integration.py`; `commit_job` in `src/hassette/core/integration_service.py`.
- Keys are unique within an app instance across every platform. Evidence: `docs/pages/core-concepts/apps/integration-entities.md`, "Keys and Entity IDs"; `Integration._check_declarable`.
- Production restores a timestamp as an `Instant` and attributes as plain JSON data, so supplied values take the same form: a `ZonedDateTime` or `OffsetDateTime` becomes an `Instant`, attributes go through `check_attributes`, and a state marked unavailable loses the mark (D3). Evidence: `check_value`, `check_attributes` and `decode_value` in `src/hassette/integration/declarations.py`.
- A supplied value needs no encoding step to match production. Production decodes a saved value with the declaration it was saved under (`restore_state(row)` passes `row.declaration`, before any app has declared anything) and only then checks it against the new one, in `resolve_state`. So a saved timestamp on what is now a string sensor resets to the default, and so does ISO text on what is now a timestamp or date sensor. Evidence: `IntegrationService.on_initialize` and `restore_state` in `src/hassette/core/integration_service.py`; a throwaway test on `865448394` that ran production's file store over two harness blocks and changed the sensor's type between them, in all four directions.
- Reloading the app inside one harness restores from what the app committed, never from a supplied value again. Evidence: `commit_job` replaces the instance's set, which holds the supplied values by then. With values supplied, an app that declares nothing commits too, because `Integration._commit_declarations` skips the commit only when nothing is declared and `entities()` is empty.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [ ] Ship-time challenge

**Calls made during the build:**

- A supplied `str`, `int` or `float` is copied through JSON: production does that to every value it saves, so an enum member such as a `StrEnum`'s comes back as a plain `str`, and a test that kept the member would pass where production fails. This narrows the Assumed bullet that no encoding step is needed: it holds for plain values.
- `reset_integration` also clears supplied values, though only `AppTestHarness` supplies them and it never resets: it is documented to forget everything the service holds for a test.

## Addendum
