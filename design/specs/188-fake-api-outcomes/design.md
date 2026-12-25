# Design: Configurable outcomes and a calls-only clear for FakeApi

**Date:** 2026-12-24
**Status:** built
**Mode:** sketch
**Issues:** #1351, #1353
**Prior art:** design/research/2026-12-04-test-api-double/research.md

## Summary

`AppTestHarness` gives the app under test a `FakeApi` (`src/hassette/testing/fake_api.py`), reached as `harness.api`. It runs production's `Api` code, records each write, and answers from the harness's states. Two things are missing:

- **A test can't choose how a write turns out (#1351).** Its only tool is replacing `call_service` with an `AsyncMock`, which stops the recording. hautomate's tests hand-write wrappers that save the real method, fail the second call or look at the app's store at the moment of the call, and delegate.
- **A test can't forget earlier calls without also losing its seeded helpers (#1353).** `reset()` clears the calls, the notifier names and the stored helpers together. hautomate calls it 33 times, always to start a new phase.

This change adds a way to configure a write's outcome while it is still recorded, and a way to clear only the calls.

Where things live:
- **The configuration method, the configured outcomes and the calls-only clear:** `FakeApi`, next to the recorded calls and the seeds.
- **The outcome type and the choice of which one applies to a call:** a new module, `src/hassette/testing/api_outcomes.py`. It matches calls with `expect_call`, `filter_calls` and `compare_call` from `src/hassette/testing/api_call.py`, so outcomes and assertions read arguments the same way.
- **Where an outcome is applied:** `FakeApi.send_write` picks it when it records the call. The transport override that sends the write (`ws_send_and_wait`, `ws_send_json` or `rest_request`) applies it, so production's own code does the read before it and the rewrapping after it. The handoff is a context variable: set once `prepare` has returned (or at once when there is none), taken before the outcome runs, and cleared when `send_write` ends. That keeps it away from the read, from a concurrent write, and from a write an outcome function makes.

Reads stay as they are: `harness.api.get_history = AsyncMock(return_value=[...])` already sets a value, an error or a sequence, and loses nothing, because reads are never recorded.

Docs: `docs/pages/testing/harness.md` (recording, "Returning service data", "Simulating an unknown outcome", `reset`, the answers table) and its snippets, `docs/pages/core-concepts/api/managing-helpers.md`, and `docs/pages/operating/upgrading.md`. `FakeApi`'s docstrings, and the messages in `fake_api.py` and `fake_helpers.py` that mention mocking or `reset()`, change too. So does the "FakeApi Coverage" question in `src/hassette/testing/REVIEW.md` if its description of the fake no longer holds.

**hautomate** moves over right after the merge, as a separate change in that repo: its `reset()` calls, and the `call_service` wrappers in `test_meeting_app.py`, `test_light_flash.py`, `test_porch_lights.py`, `test_vyvanse.py`, `test_vacuum_alert.py` and `test_thermoscura.py`.

**Out of scope:**
- Configuring reads (above).
- Checkpoints and `since=` queries, and showing cleared calls in later failure messages (#1353 asks for both). No peer has either. A test that wants the history doesn't clear.
- Recording how a call ended on `ApiCall` (#1351 asks). The test chose the outcome, so it already knows.
- HTTP-level mocking.

Two acceptance criteria are answered differently from how the issues put them: #1353's separately named full reset (D5) and #1351's unchanged defaults (D4).

## Posture

- **Failure handling:** a setup mistake raises and names the fix. A configured failure reaches the app the way production would deliver it.
- **Compatibility:** break freely, with upgrade notes. `FakeApi` isn't in a release yet (0.70.0 has `RecordingApi`).
- **Scope:** minimal: only what `AsyncMock` can't already do. No checkpoints and no general mocking framework.
- **Rollout:** one PR, no flag.
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: How does a test configure what a write does?

**Situation:** hautomate's tests need three things while the call stays recorded: make a call fail, return service data, and run code at the instant of the call. Several need this for some service calls only, such as the restore call of a light flash. Every service call goes through `call_service`, so "all of `call_service`" is often too wide: in the docs' doorbell example the counter call must fail while a later `fire_event` works.

**Deciding factor:** a test says which call and what happens in one line, in words it already uses for assertions.

**Options:**
- **A:** One method that takes a write's name, an outcome, and optional arguments that narrow it, read as `assert_called` reads them:

      harness.api.set_outcome("turn_off", CommandNotSentError("down"), entity_id="light.porch")
      harness.api.set_outcome("call_service", {"events": []}, domain="calendar", service="get_events")
      harness.api.set_outcome("call_service", check_store)   # called with the ApiCall

- **B:** The same method without the narrowing arguments. A test that cares which call it is writes a function that checks the `ApiCall`.
- **C:** One attribute, `harness.api.on_write`, holding a function or `AsyncMock` that receives every `ApiCall`.

| | A | B | C |
|---|---|---|---|
| Fail one entity's call | One line | A function | A function |
| Fail every service call | One line | One line | A function, or it fails other writes too |
| A typo in the method name | Raises | Raises | Not caught |
| A typo in an argument name | Raises, except on service calls, which accept any field | Not applicable | Not caught |
| `turn_off` also covers `call_service("light", "turn_off")` | Yes | Yes | Left to the function |
| New matching code | None, reuses the assertions' | None | None |
| New concepts for a test author | One method | One method | One attribute, plus `ApiCall`'s fields |
| What peers do | respx, pytest-httpx, Moq, WireMock match on arguments; HA's `async_mock_service` on domain and service | None found for a double with one busy method | None found |

Under A and B:
- An outcome is an exception to raise (an instance, or a class that `set_outcome` instantiates at once, so one that needs arguments fails there and not inside the app), a mapping to return as a service call's `response`, a function, or `None` for the normal answer. D2 adds lists.
- The order is: record the call, do any read the write needs first, apply the outcome, then answer normally if the outcome didn't decide it. A write that fails changes no state or helper in the fake.
- A function may be `async`. It receives the recorded `ApiCall`. Raising fails the write (D3 covers a call the app doesn't wait for), returning a mapping gives the `response`, and returning `None` gives the normal answer. An `AsyncMock` works as the function. D7 covers any other return value.
- A mapping is accepted only for `call_service`, because no other write returns service data. Given for any other name, `turn_on` and the other shortcuts included, `set_outcome` raises.
- An exception a function raises, a failed `assert` included, reaches only the app, so the app's `except` can hide it. The docs show saving a value in the function and asserting after the call.
- The method name and the outcome are positional-only, so any service field name can narrow a call.
- A read's name, such as `get_history`, raises `ValueError` and points to `AsyncMock`.
- Outcomes can be set before `start_app()`, and apply to calls made through `self.api.sync` as well.

**Recommendation:** A. The matching code exists, and a test author already knows it from the assertions.
**Pick B instead if** you'd rather start smaller and add arguments when a test asks for them. **Pick C instead if** you want the least public surface and don't mind tests filtering calls themselves.
**Reversibility:** B to A is easy later. Leaving C is hard after release.
**Ratified:** Chose A, `set_outcome` with arguments that narrow it, over no narrowing (B) or one `on_write` handler (C), so a test names the call and its outcome in one line that reads like an assertion, accepting a larger public method than B.

### D2: How long does an outcome last, and which one wins?

**Situation:** hautomate's tests want "every call fails", "only the second call fails", and "fails now, works in the next phase". Two outcomes can also match the same call, such as one for every service call and one for a single light.

**Deciding factor:** those cases each take one line, with rules a `unittest.mock` user would guess.

**Options:**
- **A:** A single outcome applies to every matching call. A list is used up one matching call at a time, and then stops applying. The newest matching outcome wins, and `None` means the normal answer:

      set_outcome("call_service", err)            # every call fails
      set_outcome("call_service", [None, err])    # only the second fails
      set_outcome("call_service", None)           # works again

- **B:** Like A, but a used-up list raises on the next call.
- **C:** Each outcome is used once unless marked reusable, and the oldest unused one goes first.
- **D:** Like A without lists. A test that needs a sequence passes `AsyncMock(side_effect=[...])` as the function.

| | A | B | C | D |
|---|---|---|---|---|
| Every call fails | One value | One value | Needs a flag | One value |
| Second call fails, the rest work | `[None, err]` | Needs an entry for every later call | Two calls | Needs an entry for every later call, or `StopAsyncIteration` is raised inside the app |
| Works again in the next phase | Set `None` | Set `None` | Only once the queue is used up | Set `None` |
| A general rule plus an exception to it | Add the exception last | Add the exception last | Order-dependent queue | Add the exception last |
| An unexpected extra call is caught | Use `assert_call_count` | Yes | No, answered normally | Yes, as an error the app may catch |
| What peers do | Newest wins: Moq, WireMock. Moq's maintainer now favors a used-up sequence falling back (moq#1159) | `Mock` and respx raise when a list runs out | pytest-httpx | None found |

A list entry is used up when the matching call is recorded, even if the write then fails before the outcome applies (a helper update whose helper doesn't exist, for example). Once a list is used up, the next-newest matching outcome applies, or the normal answer when there is none.

**Recommendation:** A. Peers that raise on a used-up list mostly have no normal answer to go back to. The fake does. Lists stay despite the minimal Scope stance, because an `AsyncMock` can't go back to the normal answer, and all three hautomate tests that fail one call need the later ones to work.
**Pick B instead if** an extra call should fail the test by itself. **Pick C instead if** you prefer pytest-httpx's queue. **Pick D instead if** the smallest surface matters most; lists could be added later.
**Reversibility:** hard after release; tests rely on the rule.
**Ratified:** Chose A, a single outcome repeats, a list is used up and then stops applying, and the newest match wins, over raising on a used-up list (B), a use-once queue (C) or leaving sequences to `AsyncMock` (D), so "always", "only the second" and "works again" each take one line, accepting that an unexpected extra call after a list is answered normally.

### D3: What does the app see when a call it doesn't wait for is set to fail?

**Situation:** By default `call_service` doesn't wait for Home Assistant's reply. In production such a call can raise `CommandNotSentError`, but never `CommandRejectedError` or a timeout, because those arrive with a reply nobody waits for: a rejection only logs a warning. An app that forgot `wait_for_ack=True` therefore never runs its `except CommandRejectedError`. An `AsyncMock` raises it anyway, so the test passes and the app fails in the house. hautomate's `test_vyvanse.py` guards against this by hand.

**Deciding factor:** a passing test means the app's error handling would run in production.

**Options:**
- **A:** Deliver it as production does. For a call that doesn't wait, a configured `CommandRejectedError` or `OutcomeUnknownError` (`ResponseTimeoutError`, `ResponseLostError`) isn't raised. The fake logs a warning saying the app didn't wait for the reply. Anything else, `CommandNotSentError` included, is raised.
- **B:** Fail the test: raise an error saying production could never do this.
- **C:** Raise whatever the test configured.

| | A | B | C |
|---|---|---|---|
| Catches a missing `wait_for_ack=True` | Yes, the handler doesn't run | Yes, with a clear message | No |
| Can test that the app carries on after an unseen rejection | Yes | No | No |
| App code with a broad `except` | Behaves as in production | Can swallow the error | Behaves unlike production |
| Surprise for the test author | The configured error doesn't appear; the log says why | None | None until production |
| What peers do | botocore's Stubber keeps the real client's error handling | None found | HA's `async_mock_service`, `Mock` |

The same principle covers a response set for a call that didn't ask for one: the app gets `None`, as in production. It logs nothing, since one mapping may be set for every service call. The rule for exceptions is the same however one was supplied: set directly, from a list entry, or raised by a function.

**Recommendation:** A. It is the rule the docs already teach, applied to the fake.
**Pick B instead if** a silent non-failure is worse than not being able to test one. **Pick C instead if** the test author should have the last word.
**Reversibility:** hard after release.
**Ratified:** Chose A, not raising a configured rejection or unknown outcome on a call the app didn't wait for and logging a warning instead, over a setup error (B) or raising it anyway (C), so a test catches a missing `wait_for_ack=True`, accepting that the author has to read the log to see why the error didn't appear, and that nothing checks whether a waited write could really raise the configured error (a `CommandRejectedError` set for `set_state`, which goes over REST, is raised as given).

### D4: What does `return_response=True` get when the test configured nothing?

**Situation:** Today the fake returns a `ServiceResponse` with an empty `response`. An app that reads a forecast sees `{}`, so its test can pass without exercising anything. The fake raises `NotImplementedError` for everything else it can't answer. This was left as an exception because generated entity methods such as `TimerListEntity.create_timer` always ask for a response, most apps ignore it, and there was no way to supply one without losing the recording. D1 adds that way.

**Deciding factor:** the fake never hands an app data nobody supplied.

**Options:**
- **A:** Raise `NotImplementedError` naming the service, with the `set_outcome` line to add, and also report the error through the harness's failure channel (`Hassette.report_failure`, owned by the app), so the block fails at exit even when the app caught it. An app that ignores the response needs `set_outcome("call_service", {}, service="create_timer")`.
- **B:** Keep the empty response.
- **C:** Keep the empty response and log a warning.
- **D:** Raise as in A, without reporting it at block exit.

| | A | B | C | D |
|---|---|---|---|---|
| A test can pass on an empty forecast | No | Yes | Yes, with a log line | No |
| A test can pass because the app's `except RuntimeError` caught the error | No | No error | No error | Yes |
| Same rule as unanswered reads | Stricter: they raise, but a caught error doesn't fail the block | No | No | Yes |
| Test for an app that ignores the response | One extra line | Nothing | Nothing, but a noisy log | One extra line |
| hautomate tests affected | None: its one such call is tested with a mock app | None | None | None |
| What peers do | HA's `async_mock_service` rejects a response request unless the test supplied one; pytest-httpx raises and fails at teardown | `AsyncMock` returns a mock | None found | respx only raises |

The call is recorded before it raises. Unanswered reads keep raising without the report, because reads are out of scope. A function or list entry that gives `None` leaves the response unanswered too, so it raises the same way.

**Recommendation:** A. hautomate's one such call (`src/hautomate/morning_routine.py`, `warn_fasting`) sits inside an `except` that includes `RuntimeError`, which covers `NotImplementedError`.
**Pick B instead if** the extra line for timer and to-do apps costs more than a hollow forecast test. **Pick C instead if** you want a hint without breaking tests. **Pick D instead if** an app recovering from any error, this one included, should count as handled.
**Reversibility:** A to B is easy later. B to A breaks users' tests.
**Ratified:** Chose A, raising `NotImplementedError` that names the service and the `set_outcome` line to add and also failing the block at exit, over an empty response with (C) or without (B) a warning or only raising (D), so no test passes on data nobody supplied, even when the app catches the error, accepting one extra line for apps that ignore the response.

### D5: What clears the calls, and what happens to `reset()`?

**Situation:** All 33 of hautomate's `reset()` calls, and the docs' example, want to forget calls between phases. `reset()` also wipes seeded helpers and notifier names, and never touched entity states, so it isn't a full reset either. A test gets a clean fake by opening a new `async with AppTestHarness(...)` block. The one documented reason for the wider reset is freeing a helper id the app already created at startup, which seeding before `start_app()` handles better.

**Deciding factor:** starting a new phase can't quietly change what the test arranged.

**Options:**
- **A:** Add `clear_calls()`, which forgets calls only. Remove `reset()`.
- **B:** Add `clear_calls()`. Keep `reset()`, which also clears configured outcomes.
- **C:** Keep the name `reset()` and make it forget calls only.
- **D:** Remove `reset()`, add nothing, and document `harness.api.calls = []`.

| | A | B | C | D |
|---|---|---|---|---|
| Name says what it does | Yes | Yes, but two to choose from | No | No method |
| Old habit of calling `reset()` between phases | Fails at once, easy to fix | Wipes helpers and outcomes | Works | Fails at once, easy to fix |
| Clear helpers or outcomes mid-test | Helpers: a new block. Outcomes: set `None` | `reset()` | As A | As A |
| Lists saved earlier keep their calls | Always | Always | Always | Not with the natural `.calls.clear()` |
| hautomate edits | 33, one search and replace | Same, if wanted | None | 33, one search and replace |
| What peers do | None found without a full reset | Moq: `Invocations.Clear()` and `Reset()` | respx `reset()`, `Mock.reset_mock()` | None found |

Under every option, clearing calls keeps helpers, notifier names, entity states and configured outcomes, including how much of a list is used up. A list saved from `harness.api.calls` earlier keeps its contents.

**Recommendation:** A. Peers that keep a full reset share one mock across tests. Here each test builds its own. A method also autocompletes next to `assert_called`, and avoids the trap of `.calls.clear()`, which empties a list the test saved.
**Pick B instead if** a test should be able to wipe helpers without a new block. **Pick C instead if** a familiar name matters more than a precise one. **Pick D instead if** the smallest surface matters more than that trap.
**Reversibility:** easy: a full reset can be added later.
**Ratified:** Chose A, adding `clear_calls()` and removing `reset()`, over keeping both (B), narrowing `reset()` (C) or relying on assignment (D), so a new phase can't change what the test arranged, accepting that wiping helpers mid-test needs a new harness block.

### D6: Does a configured outcome that no call used fail the test?

**Situation:** `set_outcome` checks names as the assertions do, but a misspelled value isn't caught, and neither is a misspelled keyword on a service call, which accepts any field. `set_outcome("call_service", err, service="turn_onn")` matches nothing, and the call succeeds normally.

**Deciding factor:** no false failures in ordinary tests.

**Options:**
- **A:** No. The outcome is never used, and the test's own assertions show that the failure path didn't run.
- **B:** Fail when the harness block exits if an outcome was never used, or a list has entries left.

| | A | B |
|---|---|---|
| Misspelled value | Usually the test's own assertion fails | Always caught, by name |
| "Any call would fail, and the app makes none" | Works | Needs an opt-out |
| Outcomes set in a shared fixture | Work | Need an opt-out |
| New surface | None | An exit check and an opt-out |
| What peers do | `Mock`, Moq, HA, WireMock | pytest-httpx and respx, both with opt-outs |

**Recommendation:** A.
**Pick B instead if** you expect outcomes to be misspelled often enough to be worth an opt-out flag.
**Reversibility:** easy to add later as an explicit check; hard to add as a default.
**Ratified:** Chose A, ignoring outcomes no call used, over failing at block exit (B), so blanket and fixture outcomes need no opt-out, accepting that a misspelled value is caught only by the test's own assertions.

### D7: What happens when an outcome function returns something else?

**Situation:** Under D1 a function raises, returns a mapping, or returns `None`. Two likely results are none of those: a bare `AsyncMock()`, passed to watch calls, returns a mock object, and `AsyncMock(return_value=ServiceResponse(...))`, which `docs/pages/testing/harness.md` teaches today, returns a model that isn't a mapping.

**Deciding factor:** one simple rule, with no unusable value passing for the normal answer.

**Options:**
- **A:** Raise `TypeError` naming the fix: `AsyncMock(return_value=None)` to watch calls, `.response` for a `ServiceResponse`. A mapping returned for a write other than `call_service` raises too. The error is also reported at block exit, as in D4.
- **B:** The same, except that a mock object counts as `None`.

| | A | B |
|---|---|---|
| `ServiceResponse` returned | Raises, names the fix | Raises, names the fix |
| Bare `AsyncMock()` | Raises, names the fix | Works |
| Function returns a mock by accident | Raises | Treated as the normal answer |
| Special cases in the fake | None | One check for mock objects |
| What peers do | respx raises `TypeError` and lists the valid values | None found |

**Recommendation:** A. `harness.api.calls` already records every call, so watching with a bare mock gains little.
**Pick B instead if** people pass a bare `AsyncMock()` often and expect it to work.
**Reversibility:** A to B is easy later.
**Ratified:** Chose A, raising `TypeError` for anything but `None` or a usable mapping, over treating a mock object as `None` (B), so a value the fake can't use never passes for the normal answer, accepting that a bare `AsyncMock()` needs `return_value=None`.

## Assumed

- Assigning an `AsyncMock` to a read on `harness.api` answers both `self.api` and `self.api.sync`, also when set before `start_app()`. Evidence: `docs/pages/testing/snippets/testing_prestart_stub.py`; `docs/pages/operating/upgrading.md` ("Behavior that now matches production"); `src/hassette/api/sync.py` calls `self._api.<method>`.
- Every named write reaches `FakeApi.send_write`, which records it before calling production's `send_write`, and `turn_on`, `turn_off`, `toggle` and `notify` reach it as `call_service`. Evidence: `src/hassette/testing/fake_api.py` (`send_write`); `src/hassette/api/service_calls.py`.
- Whether the app waits is known from the write: `WsRequest.wait`, also recorded as `wait_for_ack`. Only `call_service` sends without waiting. Evidence: `src/hassette/api/writes.py` (`WsRequest.wait`); `src/hassette/testing/api_call.py` (`call_from_write`).
- `set_state` and helper `update` read before they send, through the same transport methods the fake overrides, so an outcome meant for the write must not be applied to that read. Evidence: `src/hassette/api/api.py` (`send_write`, `prepare`); `src/hassette/api/helpers.py` (`merged_update`).
- Production rewraps a helper write's rejection to name the command and its fields, so a configured `CommandRejectedError` reaches the app rewrapped, with its `code` kept. Evidence: `src/hassette/api/helpers.py` (`helper_rejection`).
- In production, a rejected call nobody waits for is only logged as a WARNING. Evidence: `src/hassette/core/api_write_recorder.py` (`warn_rejected`). The fake has no write record (`src/hassette/app/app.py`; spec 186), so it logs its own.
- hautomate uses neither seeded helpers nor `notify_services` in its tests. Evidence: a search of its `tests/` on 2026-12-24.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- Response data must be something JSON can carry, and `set_outcome` raises `TypeError` for it otherwise: Home Assistant could never send an `Instant` or a model, so a test that supplies one would pass on data production never delivers. The app gets its own copy each time.
- A function set under `turn_on`, `turn_off`, `toggle` or `notify` isn't refused when it returns a mapping: those outcomes cover `call_service` calls, which may ask for a response. Only a mapping given directly is refused, as D1 says.
- An unhandled D4 or D7 error is listed twice in `harness.app_failures()`, once from the fake and once from the handler that failed. Merging every duplicate by identity would also merge two handlers that fail with one configured exception. Dropping only the fake's own entry would work, but isn't worth a special case (KI-001). The error raised at block exit reads cleanly either way.
- `WriteOutcome` isn't exported from `hassette.testing`: test authors don't need to name it, and exporting it later is easy.
- `set_outcome` refuses a function that can't take the call as its one argument, as it refuses an exception class that needs arguments. It extends D1's rule that a setup mistake fails at the line that made it.

## Addendum

**2026-12-24: seeding before the start replaces D5's wider reset only for an app that looks for the helper first.** An app that always calls `create` gets a second helper with a `_2` id, as from Home Assistant, so a test changes that app's own helper with `harness.api.helpers.update()`. The docs and the duplicate-id error say both. The PR's review also closed two holes in the checks for a test's own mistakes without changing their design. Prior art: `design/research/2026-12-24-swallowed-outcome-mistakes/prior-art.md`.
