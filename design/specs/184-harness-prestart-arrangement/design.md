# Design: Arrange state before the app starts in AppTestHarness

**Date:** 2026-12-22
**Status:** built
**Mode:** sketch
**Issues:** #1330, #1338
**Prior art:** design/research/2026-12-04-harness-lifecycle-arrangement/research.md

## Summary

Entering `AppTestHarness` (`src/hassette/testing/app_harness.py`) starts the offline root, builds the app and runs `on_initialize` before the test gets control. A test therefore can't seed entity states, helpers or API results that startup code reads. An `on_app_running` handler has the same problem (KI-001 in `design/specs/183-harness-production-execution/known-issues.md`). The harness also has no lifecycle checks: it can be entered twice, and it keeps answering after exit (#1338).

This change adds a pre-start phase and makes the harness single-use. A probe on `2cbee44d0` that paused `_setup` between `construct_app` and `start_app` gave working seeding with no other change. It also showed what needs guarding: before the start, `simulate_state_change` sends its event to nobody and returns normally, and a second start does nothing silently.

Where things live:

- **Lifecycle phase:** one field on `AppTestHarness`. The enum itself is defined in `src/hassette/testing/_simulation.py`, because the checks there compare it and `app_harness.py` imports that module. It replaces the `None` checks as the test for "is this harness usable". Phases: not entered, arranging, started, failed to start, closed. `start_app()` moves the harness to "failed to start" before its first await and to "started" only once it finishes, so a cancelled start needs no handler. That phase's message says the start failed or hasn't finished. A failure anywhere in `__aenter__`, including a failed automatic start or an `AppConfigurationError`, unwinds and leaves the harness closed, the same as after exit. Closed is final: a start that finishes later doesn't change it.
- **Phase checks:** two rules, both in `SimulationMixin` (`src/hassette/testing/_simulation.py`).
  - *Usable* (arranging or started): `set_state`, `set_states`, `seed_helper`, `advance_time`, `set_time`. `require_harness` enforces it. `seed_helper` reaches the harness only through `api_recorder` today, so it has to make the check itself.
  - *Started*: `simulate_*`, `drain_task_bucket`, `integration_entities`. A new check enforces it.
  - `AppTestHarness.app`, and `bus`, `scheduler`, `states` and `api_recorder` which read it, need only an open harness: they also answer after a `start_app()` the test called inside the block has failed.
- **Missing-start check (D3):** `AppTestHarness.__aexit__`, which reads the phase before it marks the harness closed.
- **The second half of today's `_setup`** (`start_app`, then `_wait_for_startup_handlers`) moves into the new public `start_app()` method. Automatic start calls the same method.
- **Constructor and renames (D2):** `AppTestHarness` gets the new option and the renamed clock argument. `make_app` (`src/hassette/testing/make_app.py`) gets the rename and nothing else. `ManualClock`'s own `start` parameter keeps its name.
- **hautomate:** its tests install hassette from the main clone in editable mode, so the rename breaks them as soon as that clone has it. The matching rename there lands right after this PR merges, as a separate change in that repo.
- **Handled startup failure (D5):** on `AppTestScope` (`app_harness.py`), which already decides what `finish` raises.
- **Docs:** `docs/pages/testing/harness.md` (a pre-start section, the constructor table, "Other Framework Events", "Testing Startup Failures", the "Startup handlers" difference, the Properties table, and an example for D6), `docs/pages/testing/time-control.md`, `docs/pages/testing/make-app.md`, every snippet that passes `start=`, the `set_time` docstring in `src/hassette/testing/_time_control.py`, the button and switch docstrings in `src/hassette/testing/_integration_simulation.py` (they say the rejection covers an app that hasn't started), and "Testing" in `docs/pages/core-concepts/api/managing-helpers.md`, which says the harness runs `on_initialize` before the test body.
- **KI-001** is marked resolved in spec 183's `known-issues.md`.

**Out of scope:** configurable API results that keep recording (#1351), restored values for declared entities (#4623), typed state records and atomic batches (#1345), the drain contract (#1346). `make_app` gets no pre-start phase.

## Posture

- **Failure handling:** misuse raises a `RuntimeError` naming the problem and the fix, at the call that misused it. No fallbacks or retries.
- **Compatibility:** break freely (pre-1.0, no shims). Plain `async with AppTestHarness(App, config)` keeps starting the app on entry.
- **Scope:** close #1330 and #1338, nothing beyond them. `store=` stays the only way to seed the store before the start.
- **Rollout:** ships outright in one PR, no flag.
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: How does a test arrange things before the app starts?

**Situation:** `set_state`, `seed_helper` and `api_recorder` all need a live root and a built app, and by the time a test can call them the app has started. The harness already takes three things as constructor arguments that apply before the start: `store=`, `start=` and `timezone=`. Tests in hautomate work around the gap by seeding after entry and calling `app.on_initialize()` a second time (eight tests in `test_household_jobs.py`).

**Deciding factor:** one mechanism covers states, helpers and API stubs, and the arrangement reads in the test body with the methods tests already use.

**Options:**
- **A:** Staged start. With automatic start off, `async with` returns before the app starts; the test calls the usual seeding methods, then starts the app.
- **B:** Constructor arguments: `states={...}` and `helpers=[...]` next to `store=`.
- **C:** Both: A, plus `states=` as a shortcut for the most common case.
- **D:** A setup callback the harness awaits before starting the app.

| | A | B | C | D |
|---|---|---|---|---|
| Seeds states and helpers | Yes | Yes | Yes | Yes |
| Stubs an API read such as `get_history` | Yes | No | Yes | Yes |
| Lines to seed one state | 2 extra | 0 extra | 0 extra | A function |
| A shared fixture can yield a harness each test arranges | Yes | No | Yes | No |
| Arrangement reads in the test body | Yes | Yes | Yes | No, in a separate function |
| Ways to seed a state | One | Two | Three | One |
| The start can be forgotten, and its failure caught inside the block | Yes, needs D3 and D5 | No | Yes, needs D3 and D5 | No |
| Room for #4623 and #1345 | New methods work before the start | Another argument each | Either | New methods work |
| What peers do | HA's `hass` fixture, appdaemon-testing's `initialize=False` | NetDaemon passes in fakes it built | None found | None found |

**Recommendation:** A, because it covers API stubs, which B doesn't, and keeps the arrangement in the test body and open to shared fixtures, which D doesn't. It is also the shape Home Assistant and appdaemon-testing use. The cost is a start a test can forget (D3) and a startup failure caught inside the block (D5). `states=` can be added later without breaking anything.
**Pick B instead if** seeding states is all you need and stubs can wait for #1351. **Pick C instead if** two extra lines per test will annoy you in practice. **Pick D instead if** a test must never be able to forget the start.
**Reversibility:** hard once released (public API)
**Ratified:** Chose a staged start (A) over constructor arguments, both, or a setup callback, to cover states, helpers and API stubs with one mechanism that stays in the test body, accepting two extra lines in a test that only seeds state, a start that can be forgotten, and a startup failure that can be caught inside the block.

### D2: What are the clock argument, the option and the start method called?

**Situation:** The constructor already has `start=`, which sets the clock's starting time, so a method named `start()` beside it would mean something else. `start=` is unreleased (v0.70.0 doesn't have it), so renaming it breaks no released user; it has 31 calls in this repo and 269 in hautomate. `autostart` is taken too: in `hassette.toml`, `autostart = false` registers an app that starts only on demand, and a harness option with that name could be read as setting it. `make_app` takes the same clock argument.

**Deciding factor:** each name can only mean one thing.

**Options:**
- **A:** `autostart=False`, then `start_app()`; `start=` stays the clock.
- **B:** `autostart=False`, then `start()`; `start=` stays the clock.
- **C:** A separate constructor `AppTestHarness.unstarted(...)`, then `start_app()`.
- **D:** Rename the clock argument to `start_time=`; `start_app=False`, then `start_app()`.
- **E:** `start_app=False`, then `start_app()`; `start=` stays the clock.
- **F:** Rename the clock argument to `start_time=`; `start=False`, then `start()`.

| | A | B | C | D | E | F |
|---|---|---|---|---|---|---|
| Clock and app can't be confused | Mostly | No | Mostly | Yes | Mostly; bare `start=` is vague | Mostly; `start_time=` next to `start=` |
| Avoids the config's `autostart` | No | No | Yes | Yes | Yes | Yes |
| Constructor signatures to keep in step | One | One | Two | One | One | One |
| Existing calls to rename | 0 | 0 | 0 | 300 | 0 | 300 |
| A leftover `start=noon` | Correct | Correct | Correct | `TypeError` | Correct | Starts at the wrong time, silently |
| What peers do | None found | Go `httptest`: `Start()` | Go `httptest`: `NewUnstartedServer` | appdaemon-testing: option and method share a name | Same as D | None found |

**Recommendation:** D, because every name says what it refers to and a leftover `start=` fails loudly.
**Pick E instead if** you don't want to touch existing calls. **Pick F instead if** you want the shortest names. **Pick A, B or C instead if** the overlap with the config's `autostart` or with `start=` doesn't bother you.
**Reversibility:** hard once released (public API)
**Ratified:** Chose renaming the clock argument to `start_time=` on `AppTestHarness` and `make_app`, with `start_app=False` and `start_app()` (D), over keeping `start=` or using `autostart`, to make each name mean one thing, accepting a mechanical rename of 300 existing calls, 269 of them in hautomate's tests.

### D3: What happens when the block ends and the app was never started?

**Situation:** A test turns automatic start off and forgets the start call. If it then simulates anything, that call raises (D4). But a test that only checks `assert_not_called("turn_on")` passes without ever running the app. `make_app` already covers testing an app that is never started. The cost of raising falls on fixtures: when a fixture yields an unstarted harness and the test fails or skips before the start, the fixture's block ends normally, so pytest reports an extra error at teardown.

**Deciding factor:** a test that never ran the app doesn't pass.

**Options:**
- **A:** Raise `RuntimeError` when the block ends without an exception and `start_app()` never ran, meaning the harness is still in the arranging phase. A start that failed doesn't count as missing: the test already received its exception (D5). Two cases are accepted as not caught, both from running `start_app()` in a task the test never awaits: the block ends while it is still running, or it fails and nothing receives the exception. Teardown runs first. If the block raised, its exception propagates and this check adds nothing. The message names both fixes: call `start_app()`, or use `make_app` for a test that doesn't start the app. Any app failure collected while arranging is attached as a note, as `finish` does for every failure after the first.
- **B:** Tear down quietly.
- **C:** Tear down and issue a Python warning, which pytest lists in its summary.

| | A | B | C |
|---|---|---|---|
| Forgotten start is caught | Always | Only if the test simulates something | Seen if someone reads the summary |
| Fixture whose test failed or skipped first | One extra error | Clean | One extra warning |
| Added code | One check | None | One check |
| What peers do | None for a missing start; respx and pytest-httpx fail when arranged responses go unused | HA, appdaemon-testing, Go `httptest` | None found |

**Recommendation:** A, because a test that passes without running the app is the worst outcome, and `make_app` is there for tests that don't want a start. It departs from HA, appdaemon-testing and Go, which stay quiet. A search found no stated reason for that and no complaints about a forgotten start; HA's `hass` has no single app that must start, appdaemon-testing's fixture has no teardown step, and Go's `Close()` can't fail a test. The tools that do fail at exit (respx, pytest-httpx, Mockito) kept that default; complaints are about shared fixtures that leave arrangements unused on purpose, which here is `make_app`'s job. Mockito's docs advise against its warning mode because console output is mostly ignored.
**Pick B instead if** you expect to use unstarted harnesses on purpose. **Pick C instead if** the extra teardown error in shared fixtures bothers you more than a missed start.
**Reversibility:** easy
**Ratified:** Chose raising at exit (A) over cleaning up quietly or warning, to keep a test that never ran its app from passing, accepting an extra teardown error when a fixture's test fails or skips before the start, which turns a run with such a skip red.

### D4: Which operations work before the start?

**Situation:** Before the start the root is running but the app has no listeners or jobs. `simulate_*` and `drain_task_bucket` can't do anything useful then. Moving the clock can: `set_state` stamps `last_changed` with the harness clock, so seeding a state, advancing ten minutes and then starting gives an app that finds a door that has been open for ten minutes. A probe confirmed this works and fires no jobs. #1330's acceptance criteria say time control before the start should fail; they were written before the clock argument existed, when time control could only mean choosing the start time.

**Deciding factor:** before the start, an operation is refused only when it would silently do nothing. (While `start_app()` is running everything is refused, to keep one phase; the ratified sentence records that cost.)

**Options:**
- **A:** `advance_time` and `set_time` work before the start. `simulate_*` and `drain_task_bucket` raise.
- **B:** All of them raise, as #1330 says.

| | A | B |
|---|---|---|
| Arrange a state that is already old at startup | Yes | Only once #1345 accepts timestamps |
| Silent no-ops | None | None |
| Ways to set the time the app starts at | Two: `start_time=`, or moving the clock | One |
| Matches #1330's text | No, one criterion changes | Yes |
| What peers do | Appdaemon-Test-Framework's `time_is` and NetDaemon's `AdvanceTo` run before the app starts | None found |

**Recommendation:** A, because moving the clock before the start has a real use and nothing to go wrong.
**Pick B instead if** you want `start_time=` to be the only way to control startup time.
**Reversibility:** easy to loosen, hard to tighten once released
**Ratified:** Chose letting `advance_time` and `set_time` work before the start while `simulate_*` and `drain_task_bucket` raise (A) over refusing all of them, to let a test arrange a state that is already old at startup, accepting that #1330's time-control criterion changes and that `simulate_*`, seeding and the clock are also refused while `start_app()` is running, so a test can't feed an `on_initialize` that waits for an event.

### D5: A test catches the app's startup failure. Does the block still fail at exit?

**Situation:** With automatic start, a failing `on_initialize` raises from `async with` itself, so `pytest.raises` wraps the whole block. With a staged start the natural test is:

```python
async with AppTestHarness(App, config, start_app=False) as harness:
    await harness.set_state("sensor.door", "unavailable")
    with pytest.raises(DoorMissingError):
        await harness.start_app()
```

A probe showed this fails: the harness also collected the failure, and raises it again when the block ends. The docs already have a rule for tasks: awaiting a failed task counts as handling its failure, so the harness doesn't raise it too.

**Deciding factor:** a failure the test has already received isn't raised a second time.

**Options:**
- **A:** The exception the start call raised counts as handled. The block's exit doesn't raise it again, and doesn't attach it as an "Also failed" note to another exception. Every other collected failure still raises, and `app_failures()` still lists all of them.
- **B:** Leave it. Tests wrap the whole block in `pytest.raises`, as with automatic start.

| | A | B |
|---|---|---|
| The natural test passes | Yes | No, with a confusing second failure |
| Assertions after the failure, such as what the app called first | Yes | Yes, if `pytest.raises` wraps the block |
| A swallowed failure (`except Exception: pass`) goes unnoticed | Yes | No |
| Added code | One reference on `AppTestScope` | None, one docs warning |
| What peers do | HA's setup call reports failure once, to the caller | None found |

**Recommendation:** A, because the start call hands the failure straight to the test, which is what "handled" already means for tasks.
**Pick B instead if** you want one rule with no exceptions: every app failure fails the block.
**Reversibility:** easy
**Ratified:** Chose treating the exception `start_app()` raised as handled (A) over raising it again at exit, to never fail a test for a failure it already received, accepting that a test which swallows that exception hides it.

### D6: How does a test check what the app did at shutdown?

**Situation:** The harness runs `on_shutdown` only as the block ends, so an API call made there can only be checked afterwards. Today `harness.api_recorder` still answers after the block. #1338 asks for every property to raise once exit begins, which removes that. A probe showed that a recorder saved inside the block (`recorder = harness.api_recorder`) can still be asserted on after it. A scan found no hassette or hautomate test that reads `api_recorder` after the block.

**Deciding factor:** shutdown calls stay testable without weakening "a closed harness raises".

**Options:**
- **A:** Keep the rejection. Document saving `harness.api_recorder` inside the block and asserting on it after, and pin that a saved recorder stays readable.
- **B:** Exempt `api_recorder` after exit, as `app_failures()` is exempt.

| | A | B |
|---|---|---|
| Shutdown calls can be asserted | Yes, one extra line | Yes, directly |
| Meets #1338's criterion | Yes | One more exception to it |
| Exceptions to "closed raises" | One | Two |
| Accidental use after exit is caught | Yes | Not for the recorder |
| Added code | None; one docs example and one test | A kept reference and a phase exemption |
| What peers do | A mock saved from `unittest.mock.patch` stays readable; respx clears its calls on exit by default | None found |

**Recommendation:** A, because #1338 asks for the rejection and the saved recorder already works.
**Pick B instead if** shutdown tests are common and should read like every other assertion.
**Reversibility:** easy to loosen later
**Ratified:** Chose keeping the rejection and documenting the saved recorder (A) over exempting `api_recorder`, to keep one simple rule for a closed harness, accepting one extra line in a shutdown test.

## Assumed

- The harness is single-use: entering a second time raises, in every phase. Evidence: #1338's criteria and the posture; the prior-art brief finds the same rule in httpx and `asyncio.TaskGroup`.
- On a closed harness, which it is from the moment exit begins, every property and operation raises except `app_failures()`, and the app and root references are dropped in a `finally`. Evidence: #1338's criteria; `docs/pages/testing/harness.md` ("Testing an expected failure") documents reading `app_failures()` after exit. Dropping the references after teardown broke none of the 596 tests in files that use the harness.
- Starting twice raises, including on a harness that started automatically, whose start failed, or whose start is still running. Evidence: #1330 asks for defined behavior; the posture makes misuse raise.
- After a failed start, the operations under both of the Summary's phase checks raise, because the app is stopped and nothing will read what they change. Evidence: a probe's `set_state` after a failed start returned normally with no effect, and the recorder still showed the app's earlier `turn_on`.
- States seeded before the start reach `on_initialize` and the startup `on_app_running` handler through both `self.states` and `self.api`. Evidence: the probe; `StateProxy` belongs to the root, which app start doesn't touch.
- An API method can be stubbed before the start by assigning a mock on `harness.api_recorder` (or its `sync` attribute for sync apps). It replaces recording for that method. Evidence: the probe stubbed `get_history`; `docs/pages/testing/snippets/testing_outcome_unknown.py` documents the same technique after the start.
- `harness.app.store` isn't open before the start and raises its existing error, which stays as it is; the docs point to `store=`. Evidence: the probe raised `RuntimeError: AsyncStore is not initialized`.
- `simulate_button_press`, `simulate_switch_toggle` and `integration_entities` use the same started-app check as the other `simulate_*` methods, so they raise its `RuntimeError` before the start and after a failed one. For the two commands the check runs in `command_event` (`src/hassette/testing/_integration_simulation.py`), before the command is admitted. After a completed start, an undeclared key or an app that has since stopped still raises `IntegrationCommandRejectedError`. Evidence: `admit_command` in `src/hassette/core/integration_service.py` returns `NOT_RUNNING` with no live owner, an error that never mentions `start_app()`; declarations commit at the end of the start, so the entity list is always empty before it.
- A harness entered in a pytest fixture and started in the test works, since the current root is a module-level slot and not a `ContextVar`. Evidence: `src/hassette/context.py`.
- Closing a harness whose app never started has to cancel the app's own tasks before the root stops. The root doesn't own an unstarted app, so its shutdown leaves a task the app spawned while arranging still running. The cancellation applies only when `start_app()` never ran: a started app's tasks must stay alive until production's shutdown stops them, so `on_shutdown` still sees them. Evidence: a comb probe found such a task running after teardown; `build_app` in `src/hassette/testing/make_app.py` registers `bucket.cancel_all` for the same reason.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**

- The phase the ledger calls "failed to start" is `HarnessPhase.START_UNFINISHED` in code: it also covers a start that is still running, and `START_FAILED` read as "if it failed, mark it started".
- Re-entry is refused by whether a scope exists, not by the phase: the phase stays "not entered" while the first entry is still building the root, so a concurrent second entry would pass a phase check.
- `require_app` became `require_started_app`, and the module function `start_app` became `start_app_instance`: the old names would each have meant two things.
- `IntegrationCommandRejectedError`'s docstring and `NOT_RUNNING` text (`src/hassette/integration/errors.py`) no longer say "hasn't started": only the harness raises it, and it now refuses earlier.
- `docs/pages/operating/upgrading.md` gained an `AppTestHarness` entry: single use and closed-raises change released behavior.
- A `pytest.fail()` collected while arranging is raised in preference to the missing start, which becomes its note: D3 attaches failures "as `finish` does", and `finish` already prefers a failure that isn't an `Exception`.
- Cancelling `start_app()` only stops the wait; `on_initialize` keeps running until the block's exit cancels it, as in production. Documented on the method rather than guarded.

## Addendum

- **2026-12-22:** An app that never started is closed with its own `shutdown()`, its shutdown hooks skipped, as production does after a failed start. This replaces cancelling only the app's own task bucket (see "Assumed"), which left tasks in its children's buckets running, such as a job fired before the start by an advance the test abandoned.
