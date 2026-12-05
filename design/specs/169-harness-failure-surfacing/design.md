# Design: AppTestHarness surfaces app failures as test failures

**Date:** 2026-12-04
**Status:** abandoned
**Mode:** sketch
**Issues:** #1328, #1329, #1340
**Prior art:** design/research/2026-12-04-harness-failure-surfacing/research.md

## Summary

`AppTestHarness` hides three kinds of app failure, and in each case the real error appears only in a log line:

- **Startup (#1328).** An `on_initialize` exception reads as a 5 s `TimeoutError`. `_setup()` in `src/hassette/testing/app_harness.py` discards the joiner that `start(app)` returns and polls for `RUNNING` instead.
- **Handlers (#1329).** A listener or scheduled job that raises directly leaves the test green. `harness_dispatch` in `src/hassette/testing/_harness_support.py` lets the exception crash a `bus:mode_invocation` or `scheduler:mode_invocation` task in a Bus or Scheduler task bucket, which the drain (`drain_task_bucket` in `src/hassette/testing/_simulation.py`) never watches. When an error handler is registered, the original exception is swallowed.
- **Shutdown (#1340).** An `on_shutdown` exception exits cleanly. `_safe_app_shutdown` discards the `ShutdownOutcome` and logs `store.close()` errors. `HassetteHarness.stop()` (`src/hassette/testing/_harness.py`) is unguarded, so its `ExceptionGroup` replaces a failing test body's exception during `AsyncExitStack` unwinding.

This change makes each of these fail the test with the original exception, using one rule for combining several failures. In scope:

- the three issues' acceptance criteria
- deleting `capturing_initialize_errors` (`tests/integration/test_examples_initialize.py`) and tightening its callers to assert on the harness's own startup exception
- tightening `tests/integration/test_app_test_harness.py` (around line 120, which accepts `RuntimeError | TimeoutError`)
- fixing the stale `CommandExecutor` comment in `tests/integration/test_drain_iterative.py`
- every `DrainError`/`DrainFailure` mention in the `simulate_*` docstrings (`_simulation.py`, `_integration_simulation.py`), `tests/unit/test_drain_exceptions.py` (pins the old hierarchy), and `concurrency.md`'s statement that startup timeouts raise `TimeoutError` "not a `DrainFailure` subclass"
- renaming the private `HarnessHassette` to `RecordingHassette` (D13), including `.claude/rules/resource-lifecycle.md`, whose sentence calling the harness's `report_service_failure` a no-op must be rewritten for D12's delegation, not just renamed
- deleting the harness's own `app.store.close()` call from `_safe_app_shutdown` (D7)
- `harness_dispatch` changing from re-raise to report, log at ERROR (as production's `CommandExecutor` does) and swallow, whether or not an error handler is registered (it re-raises today when none is), and the stub executors' `invoke_error_handler` really running the handler (D12)
- deleting `TaskBucket.install_exception_recorder`/`uninstall_exception_recorder`, their docs paragraph (`docs/pages/core-concepts/apps/task-bucket.md`) and tests (`tests/integration/test_task_bucket.py`, `tests/unit/test_framework_injection_points.py`)
- a `report_failure` no-op on the sealed test mocks (`tests/support/mock_hassette.py`, `tests/support/web_mocks.py`)
- raising the `test` extra's floor to `pytest>=8.4` in `pyproject.toml`, so the documented `pytest.RaisesGroup` exists on every supported install (challenge Finding 9)
- docs: `docs/pages/testing/harness.md` ("Testing Startup Failures", the drain table, and a new three-row table mapping each phase to the exception shape it raises: startup → original exception (D6), handlers → `HandlerError` (D1), clean-exit teardown → teardown `ExceptionGroup` (D8); challenge Finding 13), its snippets (`testing_startup_failure.py`, `testing_drain_exceptions.py`), `docs/pages/testing/concurrency.md` and `docs/pages/core-concepts/apps/task-bucket.md` where they describe `DrainError` or `DrainFailure`, plus the `hassette.testing` exports (`src/hassette/testing/__init__.py`) and `tests/unit/test_public_api_surface.py`.

Out of scope: production `CommandExecutor` behavior, an opt-out setting, a lingering-task check on exit (HA's `verify_cleanup`), and pytest fixture or plugin changes.

Homes for the new pieces:
- **Failure seam:** `Hassette.report_failure(source: Resource, exc: BaseException, kind)` (a `TaskBucket` is a `Resource` and reports itself; `AppTestHarness` takes every report of a kind, so `source` only supplies the default label) and its `kind` enum in `src/hassette/core/core.py`, called from the report sites D12 lists (D12).
- **Failure collector:** the `RecordingHassette.report_failure` override (D13; today's `HarnessHassette`) in `src/hassette/testing/_harness_resources.py` (D2).
- **Startup wait:** `AppTestHarness._setup`.
- **Teardown primacy guard:** `AppTestHarness` (`__aenter__` failure path, `__aexit__`, `_safe_app_shutdown`).
- **Aggregated failure type (`HandlerError`, replacing `DrainError`; `DrainFailure` deleted):** `src/hassette/testing/exceptions.py`.
- **Teardown reports (`TEARDOWN`):** a seam call at every teardown producer D12's read contract lists, in `resources/operations.py`, `resources/base.py` and `resources/lifecycle.py` (D10, D12).

## Posture

- **Failure handling:** fail loudly, which is the point of the change. No retries, no degraded mode, no opt-out setting. A test that wants to assert on a degraded result uses `pytest.raises(...)` and then makes ordinary assertions, because the drain reaches quiescence before raising.
- **Compatibility:** break freely (pre-v1). There is no `DrainError`/`DrainFailure`/`task_exceptions` usage in hautomate. The PR title gets a `!`, the body a single `BREAKING CHANGE:` footer, and the docs pages above are updated in the same PR.
- **Scope:** the three issues' acceptance criteria plus the cleanup listed in the Summary. A lingering-task check stays out.
- **Rollout:** one PR, shipped outright, with no flag or deprecation period.
- **Hardening:** project defaults. The only observability change is that failures which today are only logged now raise.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: What shape does the aggregated handler-failure exception take?

**Situation:** `DrainError` (`src/hassette/testing/exceptions.py`) holds a `task_exceptions: list[tuple[str, BaseException]]`. Its message shows the first exception and says "(N more — see .task_exceptions)". pytest prints only that message, so failures 2..N and their tracebacks never appear in the test output. It is raised even for a single failure. #1329 adds direct handler and job failures to the same aggregate.

**Deciding factor:** every failure's original traceback in pytest's output, with a type that doesn't depend on how many failures there were.

| | A: Strict `ExceptionGroup` subclass | B: Keep the list attribute | C: Raw exception for one failure, group for several |
|---|---|---|---|
| pytest output | Every sub-exception's traceback, rendered natively | The first exception's message only | One failure: native. Several: every traceback |
| `pytest.raises(ValueError)` on a single handler failure | No. Use `pytest.raises(HandlerError)` or `pytest.RaisesGroup(ValueError)` (pytest 8.4) | No | Yes |
| `except*` works | Yes, on leaf types (`except* ValueError`); `except* HandlerError` is a `TypeError` (Python forbids `except*` on group types) | No | Only when several failed |
| Type stable across failure counts | Yes | Yes | No |
| Breaking change | `.task_exceptions` becomes `.exceptions`. The task or listener name moves to a note on each sub-exception | None | The type changes with the count |
| Non-`Exception` failures (`pytest.fail()`/`pytest.skip()` in a handler or spawned task) | Can't be members (`TypeError` on construction). At the harness call (after its quiescence) or at exit, the first is re-raised directly with the others as notes; only `Exception`s are grouped (challenge Finding 2) | Held in the list | The bare exception when it's the only failure |
| Distinguishable from a user handler's own `ExceptionGroup` (e.g. from `asyncio.TaskGroup`) and from D8's teardown group | Yes, by type | Yes | No, when several failed (a plain group would be indistinguishable) |
| What peers do | trio 0.25 strict groups by default, `asyncio.TaskGroup`, pytest 8.4 `RaisesGroup` | No peer aggregates. Each surfaces only the first failure | No peer. Trio moved away from this ("loose" groups) |

**Recommendation:** A (the type's name and base are settled by D5 and D11), because it is the only option that shows every original traceback while keeping one type, and it matches where the stdlib and trio went.
**Subclass obligations (challenge Finding 8):** `HandlerError` keeps the stock `(message, exceptions)` constructor, overrides `derive()` to return `HandlerError` (so `split()`/`subgroup()` keep the type), and has a pickle round-trip test (pytest-xdist ships reports across processes).
**Name note (challenge Finding 10, chosen by the user):** each sub-exception carries exactly one note in a pinned, documented format naming the failing listener, job or task (e.g. `handler: <name>`). The PR's `BREAKING CHANGE:` footer gives the old-to-new mapping (`DrainError` → `HandlerError`, `.task_exceptions` → `.exceptions` plus the name note, `DrainFailure` removed), so no docs page carries the old names and the Build grep gate holds. No names attribute on the group.
**Pick B instead if** avoiding a breaking change to `DrainError` matters more than seeing failures 2..N.
**Pick C instead if** `pytest.raises(OriginalError)` on a single handler failure matters more than a stable type.
**Reversibility:** easy (test-only type, pre-v1).
**Ratified:** Chose a strict `ExceptionGroup` subclass (named `HandlerError` with no other base, per D5 and D11) over a plain group, the list attribute, or a count-dependent type, to show every original traceback with one stable type that tests can tell apart from user-raised groups and D8's teardown group, accepting the `.task_exceptions` → `.exceptions` break, that `pytest.raises(OriginalError)` no longer matches a single handler failure, and the subclass obligations (Finding 8). At the challenge, chose re-raising non-`Exception` failures directly with only `Exception`s grouped (Finding 2) and a pinned name-note format (Finding 10).

### D2: Where does the handler-failure collector live?

**Situation:** Handler and job failures are caught in `harness_dispatch`, which runs inside the stub executors that `HassetteHarness` builds (`_start_bus` and `_start_scheduler` in `_harness.py`). The calls that must raise them belong to `AppTestHarness`: `simulate_*`, `drain_task_bucket`, `trigger_due_jobs` and clean exit. `HassetteHarness` is also public and is used on its own, for example as a module-scoped fixture.

**Deciding factor:** the state lives with the code that writes it, and `HassetteHarness`'s standalone behavior doesn't change.

| | A: On `HassetteHarness`; `AppTestHarness` reads and clears it | B: `AppTestHarness` passes a sink into `HassetteHarness` | C: A ContextVar or module global | D: On the `RecordingHassette.report_failure` override (D12) |
|---|---|---|---|---|
| Writer and state together | Yes. The stubs and the list share an owner | The writer calls into a foreign object | No owner | Yes. Every report site (production and stub) writes through the seam its owner overrides |
| Standalone `HassetteHarness` | Collects but never raises. Its handler failures stay as silent as today, which is the behavior #1329 complains about, left unchanged there | Same, with no sink installed | Leaks between concurrent harnesses unless scoped | Same as A |
| New API surface | One attribute and a take-and-clear method on `HassetteHarness` | A constructor or builder parameter | None visible, but hidden state | The override plus a take-and-clear method on `RecordingHassette`; `AppTestHarness` takes every report of a kind (ship-time challenge Finding 3) |
| Fit with "one live `Hassette()` per process" | Fine | Fine | Fine, but it adds process-global state | Fine: the collector lives on the one `Hassette` |
| What peers do | Starlette and Dramatiq keep failure state on the test client or broker that runs the work | unknown | No peer found | HA keeps it on the hook its fixture installs (brief, #1329 table) |

**Recommendation:** D (since D12), because once every report goes through the seam, the override that receives them is the collector's natural home; A was the right home only while the stub executors were the sole writer.
**Pick B instead if** `HassetteHarness` should know nothing about failure surfacing.
**Pick C instead if** never; listed for completeness.
**Reversibility:** easy (internal).
**Ratified:** Chose the collector on the `RecordingHassette.report_failure` override (D12), which `AppTestHarness` takes and clears, keeping reports from its app or under it by kind, over `HassetteHarness`, a sink passed in, or a ContextVar, so the collector sits where every report lands, accepting (challenge Finding 15) that a standalone `HassetteHarness` retains collected failures for its lifetime and concurrent `simulate_*` calls on one `AppTestHarness` report every failure from whichever call finishes first. At the ship-time challenge (Finding 3), chose taking every report of the kind, as Home Assistant's `hass` fixture does, over the owner filter (reports from the app or under it, plus root-sourced ones) or a leftover check, since each `AppTestHarness` owns one harness and one app, so a wrong `source` at a report site can't make a test pass silently, accepting that a framework failure inside the test's own harness now fails the test.

### D3: When do handler failures raise?

**Situation:** Today only spawned-task failures raise, at the end of a drain. The `simulate_*` docstrings already promise `DrainError` "if any handler raised an exception" (`_simulation.py`, for example `simulate_event`). `trigger_due_jobs` (`_time_control.py`) awaits each due job inline (`scheduler_dispatch.py`, `trigger_due_jobs`) and returns a count. A job fired by the real scheduler serve loop, or a handler that runs between harness calls, isn't attached to any harness call.

**Deciding factor:** the failure surfaces at the line that caused it, and no failure the test's own work caused is dropped once that work has finished.

| | A: At the triggering call, with clean exit as a backstop | B: At the triggering call only | C: At clean exit only |
|---|---|---|---|
| `simulate_*` / `drain_task_bucket` | Raise from the drain once quiescent, combined with spawned-task failures | Same | Return normally |
| `trigger_due_jobs` | Raises after its dispatch loop | Same | Returns the count |
| Failures outside any harness call | Fail the test at clean exit (with the D7 primacy rule) | Stay in logs | Fail at clean exit |
| Coverage beyond `harness_dispatch` (challenge Finding 5, then D12) | Everything D12's seam reports: crashes in any task bucket under the app (they raise at the next harness call or the exit backstop if they have finished by then), scheduler and bus predicate failures, custom trigger failures, and app-owned `serve()` failures. The stub executor's `invoke_error_handler` really runs the handler, so predicate error handlers behave per D4 | Same gaps, unanswered | Same gaps |
| Attribution boundary (round-2 Finding 5) | Deterministic only for `app.task_bucket` and bus-dispatch failures, which the drain waits for. Failures in the app's Bus and Scheduler buckets (debounce, throttle and duration timers, their tasks) surface at whichever later read they finish before; a timer that hasn't fired by exit isn't covered. The lingering-work check that closes this is #4631 | n/a | n/a |
| Exit read point (challenge Finding 3; ship-time challenge Finding 1) | Read the collector without waiting, then app shutdown and the rest of D7. Work still running at exit is cancelled by the shutdown, so its failure is not seen; a failure recorded after the read, i.e. one teardown itself caused, stays in the logs | n/a | Same question, unanswered |
| Traceback points near the cause | Yes | Yes | Only through the original traceback |
| What peers do | Starlette and Dramatiq raise at the call. HA and Textual add the exit backstop | Starlette, Dramatiq, Celery | HA, Textual |

**Recommendation:** A, because it matches the strongest peers at the call and adds HA's and Textual's backstop, so no failure the test caused is dropped.
**Pick B instead if** a failure outside any harness call should not fail the test.
**Pick C instead if** raising mid-test is unwanted (it breaks the `simulate_*` docstrings' promise).
**Reversibility:** easy.
**Ratified:** Chose raising at the triggering call (`simulate_*`, `drain_task_bucket`, `trigger_due_jobs`) with clean exit as a backstop, over call-only or exit-only, to put the failure at the line that caused it and drop none the test caused, accepting that failures outside any harness call surface only at exit. At the challenge (Finding 3), chose the exit order quiesce, read, then shut down, accepting that a handler failure that starts during teardown stays in the logs. Coverage beyond `harness_dispatch` comes from D12's seam (superseding Finding 5's lifetime recorder and executor method), with the stub's `invoke_error_handler` running predicate error handlers per D4. At the round-2 challenge (Finding 5), chose stating the attribution boundary (deterministic for `app.task_bucket` and dispatch, best-effort for the app's Bus and Scheduler buckets, unfired timers not covered) over a bounded second exit wait, and filed #4631 for the Home Assistant `verify_cleanup`-style lingering task and timer check with an opt-out, which closes the gap and D9's `still_running` case. At the ship-time challenge (Finding 1), chose reading at exit without waiting, as HA's `hass` fixture and Textual do, over a 2 s exit drain or a dispatch-only wait, so a never-ending app task costs a test nothing, accepting that a failure from an app-spawned task still running when the test body ends is lost unless the test drains first.

### D4: When an error handler is registered, does the original failure still fail the test?

**Situation:** In production, `CommandExecutor` logs the failure at ERROR, records the execution as ERROR, and then spawns the error handler (`src/hassette/core/command_executor.py`, around lines 489–505). The handler is a notification, and nothing it does turns the failure into a success. Under the harness, `harness_dispatch` does the opposite: with a handler registered, the original exception is swallowed and a failing handler is only logged at WARNING.

**Deciding factor:** the harness reports what production records.

| | A: Run the handler; the original still fails the test; a failing handler is recorded after it | B: A registered handler counts as recovery (today) | C: Skip the handler under the harness |
|---|---|---|---|
| Matches production recording | Yes | No. Production records ERROR | No |
| Error-handler side effects testable | Yes. Assert inside `pytest.raises(HandlerError)` | Yes | No |
| Tests in `tests/integration/bus/test_bus_error_handler_combos.py` | Change: they now wrap the trigger in `pytest.raises` | Unchanged | Rewritten |
| What peers do | Starlette `ServerErrorMiddleware` ("We always continue to raise the exception") | Starlette's specific handlers that return a response | Celery eager-propagate (the counter-example) |

**Recommendation:** A, because hassette's error handlers can't recover a failure in production, so the harness shouldn't let them recover one in tests.
**Pick B instead if** error handlers are meant as recovery hooks (that would be a production semantics change, out of scope).
**Pick C instead if** never; it makes handlers untestable.
**Reversibility:** easy.
**Ratified:** Chose running the error handler and still failing the test with the original (a failing handler recorded after it) over handler-as-recovery or skipping the handler, to report what production records, accepting that tests exercising error handlers now wrap the trigger in `pytest.raises`.

### D5: Does `trigger_due_jobs` raise `DrainError`, or a new type?

**Situation:** Under D3, `trigger_due_jobs` raises direct job failures, but it doesn't drain anything. If clean exit (D3's backstop) also raises handler failures, the name `DrainError` covers three surfaces, only one of which drains.

**Deciding factor:** one type for "handlers failed", so a test catches it the same way wherever it surfaces.

**Recommendation:** keep the name `DrainError` for every handler-failure surface, and redefine it in its docstring and the docs as "handler or job failures surfaced by a harness call". Renaming would churn every docs snippet and test for no change in behavior.
**Pick a rename (for example `HandlerError`, with `DrainTimeout` left alone) instead if** the drain-only name will mislead readers of a `trigger_due_jobs` failure.
**Reversibility:** easy.
**Ratified:** Chose renaming the handler-failure type (to `HandlerError`, naming and hierarchy per D11) over keeping `DrainError`, so the name fits all three surfaces (drain, `trigger_due_jobs`, clean exit), accepting churn across docs snippets and tests.

### D6: How does startup wait for the app?

**Situation:** `_setup()` calls `start(app)`, discards the returned task, and polls `app.status == RUNNING` for `Timeouts.WAIT_FOR_READY`. `start()` (`src/hassette/resources/lifecycle.py`) returns the attempt's joiner, which "raises the attempt's exception when it fails".

**Deciding factor:** success, failure and hang each produce a distinct result, with no polling race.

**Recommendation:** await the joiner under `Timeouts.WAIT_FOR_READY`:
- A failure raises the original exception, with `add_note()` naming the app key and the phase (`AppTestHarness: <app_key> failed during on_initialize`), and no wrapping, so `pytest.raises(OriginalError)` matches.
- A hang raises `TimeoutError` naming the app and its last status.
- Two behaviors must be pinned by tests: the joiner resolves once an app with children reaches `RUNNING`, and the timeout path. This is asgi-lifespan's pattern.

**Pick polling plus a race against the joiner instead if** the build finds the joiner doesn't resolve at `RUNNING` for some app shape. Record that as a build-time call.
**Reversibility:** easy.
**Ratified:** Chose awaiting the `start(app)` joiner under `Timeouts.WAIT_FOR_READY` (original exception plus an `add_note()` naming the app key on failure, `TimeoutError` naming the app on a hang) over polling plus a joiner race, so each outcome is distinct without a race, accepting that the build must pin the joiner resolving at `RUNNING` for an app with children. Accepted at the challenge (Finding 14): if the harness's `shutdown_event` is set mid-startup, the joiner returns without the app reaching `RUNNING` (`base.py` `_initialize_body`), and the harness proceeds as if it were up, so the test fails later rather than at startup. The challenge also confirmed the joiner resolves only after `RUNNING` for an app with children.

### D7: Which teardown steps follow the primacy rule?

**Situation:** Python's `AsyncExitStack` lets a callback that raises during unwinding replace the propagating exception, leaving the original only in `__context__`. `_safe_app_shutdown` hides this by logging. `harness.stop()` isn't guarded. The failed-`__aenter__` path (`await exit_stack.aclose(); raise`) has the same masking problem for startup failures. The rule from the brief: if an exception is already propagating (body or startup), run every cleanup step and attach each cleanup failure to it with `add_note()`; if the body exited cleanly, raise the cleanup failures.

**Deciding factor:** the user's own exception is never replaced, and every teardown failure is visible.

| | A: One rule for every teardown step | B: Only app shutdown and store close |
|---|---|---|
| Steps covered | D3's unraised handler failures (read first, without waiting, per D3), then the app shutdown outcome (D9) and its `TEARDOWN` reports, then `harness.stop()`, on both the `__aexit__` and failed-`__aenter__` paths | App shutdown and `store.close()` |
| A body failure plus a failing `harness.stop()` | The body exception stays primary, with a note | `harness.stop()`'s group replaces the body exception (today's bug) |
| Restoring process-global state (ContextVar, time patchers, task factory) | Still always runs: every step runs regardless of earlier failures | Same |
| What peers do | Starlette's per-request `exc_type is None` guard | No peer leaves part of teardown unguarded on purpose |

**Recommendation:** A, because a rule that guards some steps still lets the unguarded ones mask the body.
**Pick B instead if** `harness.stop()` failures should stay loud even over a failing body.
**Reversibility:** easy.
**Ratified:** Chose one primacy rule for every teardown step (the exit backstop, the app shutdown outcome and its `TEARDOWN` reports, `harness.stop()`) on both the `__aexit__` and failed-`__aenter__` paths, over guarding only app shutdown and store close, so a propagating exception is never replaced, accepting that `harness.stop()` failures become notes when the body already failed. At the challenge (Finding 7), kept this one rule on the failed-startup path too, over filtering teardown failures there, accepting that a failing `on_initialize` often arrives with teardown notes attached. At the comb, chose deleting the harness's own `app.store.close()` call from `_safe_app_shutdown` over keeping it as a backstop, because `App.cleanup()` already closes the store on the shutdown path and reports a close failure as `TEARDOWN`, so the harness exercises production's close path and each cause shows once; a path where `cleanup()` is skipped with the store open becomes a build-time call. Each note on a propagating exception is the failure's formatted traceback (`traceback.format_exception`) prefixed with its step name, so the original tracebacks stay visible.

### D8: What type is raised for cleanup failures on a clean exit?

**Situation:** Under D7, a clean body exit raises when teardown fails. The failures can be a non-`DONE` app shutdown outcome (D9) with its `TEARDOWN` reports (an app's store-close failure arrives this way, through `App.cleanup()`), a `harness.stop()` error (already an `ExceptionGroup("errors during harness teardown", ...)`), or handler failures recorded outside any harness call (D3).

**Deciding factor:** a test can tell "my app's teardown failed" apart from "my handlers failed", without adding public types.

| | A: Plain `ExceptionGroup("errors during AppTestHarness teardown", ...)` | B: `HandlerError` for everything | C: New public `HarnessTeardownError(ExceptionGroup)` |
|---|---|---|---|
| Matches existing teardown | Yes, like `HassetteHarness.stop()` | No | Close, with a new name |
| Handler failures at exit | Nested as one `HandlerError` inside the group | Flattened in | Nested as `HandlerError` |
| Catchable specifically | `except*` on leaf types; nested `pytest.RaisesGroup(pytest.RaisesGroup(...))` or `.subgroup(lambda e: isinstance(e, HandlerError))` for the handler group | `except HandlerError`, which also catches every handler failure | `except HarnessTeardownError` |
| New public API | None | None | One exported type |
| What peers do | pytest reports teardown errors separately from call failures ("1 failed, 1 error") | No peer | No peer has a dedicated type |

**Recommendation:** A, because it keeps teardown distinct from handler failures with no new public type, and it matches what `HassetteHarness.stop()` already raises.
**Pick B instead if** one catchable type for every harness failure matters more than telling them apart.
**Pick C instead if** users will catch teardown failures often enough to want a named type.
**Reversibility:** easy.
**Ratified:** Chose a plain `ExceptionGroup("errors during AppTestHarness teardown", ...)` with handler failures nested as one `HandlerError`, over a new public `HarnessTeardownError` or `HandlerError` for everything, to keep teardown distinct from handler failures with no new API and match `HassetteHarness.stop()`, accepting that singling out the nested group needs nested `pytest.RaisesGroup` or `.subgroup()` (`except*` on a group type is a `TypeError`, Finding 8).

### D9: Which app shutdown outcomes fail a clean exit?

**Situation:** `app.shutdown()` returns a `ShutdownOutcome` (`src/hassette/resources/shutdown_outcome.py`) whose `result` is `DONE` < `FAILED` < `TIMED_OUT` < `INCOMPLETE`. A `DONE` outcome can still name tasks in `still_running`, which makes it restart-unsafe. The brief warns that failing on `still_running` may turn green tests flaky.

**Deciding factor:** fail on teardowns that went wrong without introducing flakiness from timing.

| | A: Any non-`DONE` result | B: Non-`DONE`, or `DONE` with `still_running` | C: Only `FAILED` and `TIMED_OUT` |
|---|---|---|---|
| `on_shutdown` raised / timed out | Fails | Fails | Fails |
| Shutdown body raised or was cancelled (`INCOMPLETE`) | Fails | Fails | Passes silently |
| Owned task outlived teardown, everything else fine | Passes | Fails; flakiness unmeasured, needs a run against the suite | Passes |
| What peers do | Starlette re-raises a lifespan failure | HA fails lingering tasks, with an `expected_lingering_*` opt-out | unknown |

**Recommendation:** A, because every non-`DONE` result means the app's own teardown went wrong, and the lingering-task case is out of scope under the posture (it needs an opt-out list peers carry).
**Pick B instead if** lingering tasks should fail tests now and an opt-out comes with it (scope change).
**Pick C instead if** `INCOMPLETE` turns out to fire on healthy apps in the suite.
**Reversibility:** easy.
**Ratified:** Chose failing a clean exit on any non-`DONE` result (`FAILED`, `TIMED_OUT`, `INCOMPLETE`) over also failing on `still_running` or only `FAILED`/`TIMED_OUT`, to fail every teardown that went wrong without timing flakiness, accepting that a `DONE` outcome with lingering tasks still passes.

### D10: How does a shutdown failure carry the original exception?

**Situation:** `run_hooks()` (`src/hassette/resources/operations.py`) returns the hook exceptions, but `shutdown_hook_outcome()` keeps only `type(hook_errors[0]).__name__` in `reason`. Spec 141 D2 (`design/specs/141-shutdown-outcome/design.md`, status built) chose a single `reason` string for the outcome's readers, which branch on it ("lesser problems are in the logs only"). Without a production change, the harness can raise only a summary. When the test fails, pytest's captured-log section shows the traceback logged by `handle_failed`.

**Deciding factor:** `on_shutdown` failures surface like the startup and handler ones, as the original exception, with the smallest production change.

| | A: `ShutdownOutcome` gains `errors: tuple[BaseException, ...]` (`field(default=(), compare=False, repr=False)`, normalized to a tuple in `__post_init__`, merged by `merge_outcomes` in argument order deduplicated by identity, like `still_running`) | B: Summary only: a harness exception built from `result` and `reason`; traceback in captured logs | C: A separate production attribute (the resource's last shutdown-hook errors) | D: Reported through D12's seam from `run_hooks()`; `ShutdownOutcome` untouched |
|---|---|---|---|---|
| `pytest.raises(KeyError)` / `RaisesGroup(KeyError)` on an `on_shutdown` failure | Yes | No | Yes | Yes (a `ShutdownHookTimedOutError` arrives as a real exception too) |
| Production change | One field plus its merge. Readers that branch are unaffected | None | A new resource attribute with its own lifetime and reset rules | One seam call at each teardown producer holding an exception (D12's read contract lists them) |
| Fit with spec 141 D2 | Adds data that no reader branches on. D2's reason field is untouched | Untouched | Untouched, but it duplicates the outcome's job | Untouched |
| Producers that fill it (challenge Finding 4) | Every producer holding an exception: `shutdown_hook_outcome` (`operations.py`), `cleanup()` raised and `_on_children_stopped()` raised (`base.py` `_run_post_hook_shutdown_stage`), shutdown body raised and coordinator raised (`lifecycle.py` `coordinate_shutdown`), child `shutdown()` raised (`operations.py` `shutdown_batch`). Causes with no exception (timeouts, cancellation, forced terminal state) carry none, and the harness raises a summary from `result` and `reason` for them | n/a | Same producer question | Every teardown producer holding an exception reports as `TEARDOWN`; D12's read contract lists them. Exceptionless causes appear through its outcome rule |
| Merge with a stored outcome (challenge Finding 12) | Identity dedup, so re-merging a stored outcome with later evidence (`lifecycle.py` `coordinate_shutdown`) never reports one exception twice; a test pins it. `repr=False` keeps exception args (which can hold tokens) out of formatted outcomes | n/a | Same questions | Not applicable: nothing is stored or merged; the collector dedupes by identity (D12) |
| Memory | The stored outcome keeps traceback frames alive until the next attempt replaces it (bounded: one per resource) | None | Same as A | Only the harness collector holds exceptions; production's no-op keeps nothing |
| What peers do | Starlette, asgi-lifespan and Textual re-raise the original | No peer raises a summary | No peer | Same as A: tests see the original |

**Recommendation:** D (since D12), because the seam already carries every swallowed user failure, so shutdown hooks need only one report call and the outcome keeps spec 141's shape. A was the recommendation before D12 existed.
**Pick B instead if** production `ShutdownOutcome` should stay exactly as spec 141 shaped it, and a traceback in captured logs is enough.
**Pick C instead if** never; it adds a second home for shutdown evidence.
**Reversibility:** easy (pre-v1, no external readers of the field).
**Ratified:** Chose reporting shutdown-hook exceptions through D12's seam from every teardown producer that holds an exception (D12's read contract) over an `errors` field on `ShutdownOutcome`, a summary only, or a separate resource attribute, so tests get the original exception from the producers that already hold it and spec 141's outcome stays untouched, accepting that causes with no exception (a whole shutdown cut off at its deadline, cancellation, forced terminal state; a hook timeout is reported as `ShutdownHookTimedOutError`) raise a summary from `result` and `reason` (D9). This supersedes the earlier ratification of the `errors` field and its challenge Finding 4/12 edits.

### D11: What is the renamed type called, and what happens to the `DrainFailure` hierarchy?

**Situation:** D5 renames `DrainError`. Today `DrainFailure` is the root of `DrainError` and `DrainTimeout`, so that `except DrainFailure:` around a `simulate_*` call catches either outcome (`src/hassette/testing/exceptions.py`; `docs/pages/testing/concurrency.md`, "DrainFailure Exception Hierarchy"). The renamed type is also raised by `trigger_due_jobs` and at clean exit, where no drain is involved. `DrainTimeout` stays a drain concept. A `simulate_*` call that times out while handlers have failed raises the handler-failure type chained from `DrainTimeout` (`_simulation.py`, `drain_task_bucket` docstring).

**Deciding factor:** each name says what happened, without a hierarchy that exists for one subclass.

| | A: `HandlerError(ExceptionGroup)` stands alone; `DrainFailure` deleted; `DrainTimeout` stands alone | B: `HandlerError(DrainFailure, ExceptionGroup)`; hierarchy kept | C: Rename the root too: `HarnessFailure` over `HandlerError` and `DrainTimeout` |
|---|---|---|---|
| Names fit every surface | Yes | No. A `trigger_due_jobs` failure is a "drain failure" | Yes |
| One clause catches both `simulate_*` outcomes | `except (HandlerError, DrainTimeout)` | `except DrainFailure` | `except HarnessFailure` |
| Public types after the change | `HandlerError`, `DrainTimeout` | `HandlerError`, `DrainTimeout`, `DrainFailure` | `HandlerError`, `DrainTimeout`, `HarnessFailure` |
| Startup and teardown failures | Not in any hierarchy (D6: original exception; D8: teardown group) | Same | `HarnessFailure` suggests it covers them, but it doesn't |
| What peers do | Dramatiq and Starlette raise the original or plain types, with no harness root | No peer | No peer |

**Recommendation:** A, because the root existed so one clause could catch both drain outcomes. Once one of them is no longer a drain outcome, the root names nothing true, and a tuple in `except` covers the rare test that wants both.
**Pick B instead if** `except DrainFailure` around `simulate_*` is worth keeping despite the misfit for `trigger_due_jobs`.
**Pick C instead if** a single catch-all for harness-raised failures is wanted, accepting that it won't cover startup or teardown.
**Reversibility:** easy (pre-v1).
**Ratified:** Chose a standalone `HandlerError(ExceptionGroup)`, deleting `DrainFailure` and leaving `DrainTimeout` standalone, over keeping the `DrainFailure` root or adding a `HarnessFailure` root, so every name says what happened, accepting that catching both `simulate_*` outcomes needs `except (HandlerError, DrainTimeout)`.

### D12: Is failure capture one production seam, or a mechanism per surface?

**Situation:** The ledger as first ratified captures failures five separate ways: a collector in `harness_dispatch` (D2), the drain's `app.task_bucket` recorder kept for the harness's lifetime and an executor method for raising predicates (D3, challenge Finding 5), an `errors` field on `ShutdownOutcome` threaded through about six producers (D10, Findings 4 and 12), and the startup joiner (D6). Each challenge gap was a source one mechanism missed. A feasibility check (`design/specs/169-harness-failure-surfacing/seam-feasibility.md`) found more of them: bus predicates (`core/bus_service.py`, `_record_predicate_failure` and duration-hold predicates) and custom trigger failures (`core/scheduler_dispatch.py`) are only logged; `Service.serve()` failures in an app's own services are dropped because `RecordingHassette.report_service_failure` is a no-op (`testing/_harness_resources.py`); and predicate error handlers never run under the harness, because the stub executor's `invoke_error_handler` is an `AsyncMock`. Production already has one never-raising synchronous seam that harnesses replace: `Hassette.report_service_failure` ("the seam harnesses replace", `core/core.py`).

**Deciding factor:** one place that every swallowed user failure passes through, so coverage doesn't depend on remembering each surface, with the least production change.

| | A: One seam: `Hassette.report_failure(source, exc, kind)` | B: Per-surface mechanisms (as first ratified) |
|---|---|---|
| Production shape | A no-op, never-raising sync method on `Hassette` plus a `kind` enum; each site keeps its own log line (resource loggers tag the owning app). An observation hook whose production default is a no-op, overridden only by `RecordingHassette` (D13) to collect; it sits beside `report_service_failure`, which routes failures in production and which the harness already overrides (round-2 Finding 9) | `ShutdownOutcome.errors` field threaded through about six producers; predicate recording moved into a new executor method |
| Report sites | Where production swallows a user exception, never where it re-raises: `TaskBucket._done` (every bucket, so Bus and Scheduler buckets too), both `_record_predicate_failure`s, duration-hold predicates, custom trigger failures, every teardown producer holding an exception (listed in the read contract's `TEARDOWN` row), and `RecordingHassette.report_service_failure`, which delegates to `report_failure` so the collector has one entry point (round-2 Finding 9). The harness stub executors report handler and job failures into the same collector, naming as `source` the listener invoker's `task_bucket` for a bus handler and the bucket or scheduler that owns the job for a scheduled job (round-2 Finding 7) | Each surface patched separately; bus predicates, trigger failures and app `serve()` failures still uncovered |
| `ShutdownOutcome` / spec 141 | Untouched. Shutdown causes with no exception (a whole shutdown cut off at its deadline, cancellation, forced terminal state) raise a summary from `result` and `reason` (D9) | New field, merge and repr rules |
| Double reports | Report only where swallowed; the collector dedupes by exception identity (the `_last_error_logged` idiom), for a task that awaits another | Recorder `seen_tasks` guard per drain |
| Which failures count | `AppTestHarness` takes every report of a kind from its own `RecordingHassette` (ship-time challenge Finding 3), read in the windows the read contract below assigns to `RUNTIME` and `TEARDOWN` | Implicit in where each mechanism is installed |
| Deletes | `TaskBucket.install_exception_recorder`/`uninstall_exception_recorder` and the drain's per-drain recorder | Nothing |
| Startup | Unchanged (D6): init failures re-raise to the joiner, so the seam doesn't report them | Same |
| Risk | "Report only where swallowed" is a convention; a test per kind asserts exactly one report. Sealed test mocks (`tests/support/mock_hassette.py`, `web_mocks.py`) need a `report_failure` no-op | Each new surface needs its own mechanism |
| What peers do | HA's pytest plugin hooks the one place production reports unhandled errors (the loop exception handler) and fails at teardown (brief, #1329 table). Hassette's loop handler sees almost nothing because `TaskBucket._done` retrieves every exception, so the seam sits one level up | Starlette, Dramatiq: capture at the call they run |

**Recommendation:** A, because every gap found so far was a surface a separate mechanism missed, and one observation seam beside the existing `report_service_failure` closes them all while leaving spec 141's outcome alone. The stub executor stays (the real `CommandExecutor` needs a database service the harness doesn't wire, spawns error handlers outside the drain's view, and enforces timeouts), so handler and job failures still come from the stub, into the same collector. Predicate error handlers get a real `invoke_error_handler` on the stub so D4 holds for them.

**Logging-handler capture, rejected (round-2 Finding 6, checked against the code):** a `logging.Handler` on the app's logger subtree needs no production method, but it can't replace the seam. (1) Not every site logs the exception object: the shutdown-hook line in `run_hooks()` (`resources/operations.py`) has no `exc_info`, and the stub executors' no-handler path logs nothing today. (2) A log line carries no marker separating a swallowed user failure from a framework error logged the same way (`core/bus_service.py` "Could not apply state change", "Error processing event"), so the handler would guess from message text or level. (3) One failure is often logged twice (`run_hooks()`'s line and `handle_failed`'s traceback; `handle_failed` skips a resource already `FAILED`), so dedup would rest on log shape. Tagging each site's log call with `extra=` to fix (2) is a production change at every site, the same size as the seam but routed through formatting config.

**Read contract (challenge round 2, Finding 1, chosen by the user):** the enum has two values, defined in `core/core.py` beside the seam.

| Kind | Report sites | Read | Raised as | A report after its read |
|---|---|---|---|---|
| `RUNTIME` | Handlers and jobs (from the stub executors), error handlers, task-bucket crashes, scheduler and bus predicates, duration holds, custom triggers, app-owned `serve()` failures | At the triggering harness call, and at the exit read, without waiting (D3) | `HandlerError` (D1) | Stays in the logs (D3's teardown rule) |
| `TEARDOWN` | Shutdown hooks, `cleanup()` raised (an app's `store.close()`), `_on_children_stopped()` raised, a child's `shutdown()` raised, the shutdown body or coordinator raised | After `app.shutdown()` (D7) | Members of D8's teardown group, or notes on a propagating exception (D7) | n/a: read last |
| (service failure after shutdown began) | `RecordingHassette.report_service_failure` | Not reported | n/a | Mirrors `route_service_failure` (`core/service_failure.py`), which treats it as not a failure |

- **Outcome rule:** when the app's shutdown result isn't `DONE`, its `result` and `reason` are appended to D8's group message as `: <result> (<reason>)` (or form a note on the propagating exception, D7). The members are the reported original exceptions; a summary exception built from `result` and `reason` is a member only when no `TEARDOWN` report exists, since a group needs one member. Every cause shows once, and nothing matches a reason string to a report.
- **Extension rule:** a new swallow site reports with the kind its timing implies; no new kind without a new read window.
**Pick B instead if** adding a test-motivated method to `Hassette` is worse than the per-surface patches and the coverage gaps they leave.
**Reversibility:** easy (internal seam, pre-v1).
**Ratified:** Chose one production seam, `Hassette.report_failure(source, exc, kind)` (a never-raising no-op that `RecordingHassette` (D13) overrides to collect; production's `report_service_failure` routes rather than no-ops, so it is a neighbor, not the pattern), over a mechanism per surface, so every swallowed user failure passes through one place and `ShutdownOutcome` stays as spec 141 shaped it, accepting a test-motivated production method and a report-only-where-swallowed convention pinned by one test per kind. This supersedes D10's `errors` field and the challenge Finding 4/12 edits to it, D3's predicate executor method and lifetime recorder (challenge Finding 5), and moves D2's collector. At the round-2 challenge (Finding 1), chose settling the read side as one table (two kinds, `RUNTIME` and `TEARDOWN`; every teardown producer holding an exception reports; the outcome's `result` and `reason` in the teardown group's message, with a summary member only when no `TEARDOWN` report exists; service failures after shutdown began not reported) over answering the three gaps separately, so the read rules fit together without matching reports to the outcome. Re-ratified after the round-2 challenge with its auto-applied edits: each stub report names its `source` (Finding 7), the seam is described as an observation hook beside `report_service_failure`, which delegates to it (Finding 9), and logging-handler capture is recorded as rejected (Finding 6). Accepted at round 2: a framework failure inside the app's subtree fails the user's test (Finding 10); one exception instance reported more than once counts as one failure (Finding 11); a `report_failure` override that raises inside `TaskBucket._done` loses that report to the loop's exception handler, with the seam call placed after the crash log line (Finding 12).

### D13: What is the harness's `Hassette` subclass called?

**Situation:** Two testing classes differ only in word order. `HassetteHarness` (`src/hassette/testing/_harness.py`) is the public builder that tests use (exported from `hassette.testing`, referenced in about 72 files). `HarnessHassette` (`src/hassette/testing/_harness_resources.py`) is the private `Hassette` subclass that the builder instantiates. It overrides readiness and failure reporting and is referenced in a handful of files (the Build grep gate finds every one) D2 and D12 make the private class the failure collector, so every reader of this change has to keep the two apart.

**Deciding factor:** the two names can't be confused, with the rename landing on the cheaper, non-public side.

| | A: Rename the private class to `RecordingHassette` | B: Rename the private class to `StubbedHassette` | C: Rename the public `HassetteHarness` instead | D: Leave both |
|---|---|---|---|---|
| Confusable with `HassetteHarness` | No | No | No | Yes |
| Describes the class | Its new main job, collecting failures, in the style of `RecordingApi` (which records calls). Says nothing about the readiness overrides | Its readiness and `report_service_failure` overrides. Says nothing about collecting | Depends on the new name | No |
| Blast radius | Every reference the Build grep gate finds, all private | Same | About 72 files plus docs, a public break | None |
| What peers do | unknown (naming) | unknown | unknown | n/a |

**Recommendation:** A, because collecting failures becomes the class's defining behavior in this change and the name echoes `RecordingApi`, the harness's other recording stand-in. The rename touches only private code.
**Pick B instead if** the readiness overrides, not the collector, are what a reader needs from the name.
**Pick C instead if** the public builder's name is the one that misleads.
**Reversibility:** easy (private).
**Ratified:** Chose renaming the private `HarnessHassette` to `RecordingHassette` over `StubbedHassette`, renaming the public `HassetteHarness`, or leaving both, so the two names can't be confused and the new name states the class's collecting role as `RecordingApi` does, accepting that the name doesn't mention its readiness overrides.

## Assumed

- The harness never runs the real `CommandExecutor`. Bus and scheduler commands go through `harness_dispatch` from stub executors. Evidence: `src/hassette/testing/_harness.py` `_start_bus` / `_start_scheduler` (around lines 537–575); brief, "#1329".
- Today the stub executors' no-handler path re-raises the handler's exception into its `mode_invocation` task, while production's `CommandExecutor` logs and records a handler failure and never propagates it. Evidence: `src/hassette/testing/_harness_support.py` `harness_dispatch` (re-raises when `error_handler is None`); `src/hassette/core/command_executor.py`.
- The `simulate_*` docstrings already document `DrainError` for handler failures, so #1329 brings behavior in line with documentation. Evidence: `_simulation.py` `simulate_event`, `simulate_state_change`, etc.; `_integration_simulation.py` `simulate_button_press`.
- `trigger_due_jobs` awaits each due job's dispatch inline before returning. Evidence: `src/hassette/core/scheduler_dispatch.py` `trigger_due_jobs`. Its docstring warns that `queued` jobs can block on the completion bridge under a frozen clock.
- `start(resource)` returns a task that raises the initialization attempt's exception when it fails. Evidence: `src/hassette/resources/lifecycle.py` `start()` docstring.
- `app.shutdown()` returns a `FAILED` outcome, rather than raising, when `on_shutdown` raises. Evidence: brief probe table.
- An exception raised by an `AsyncExitStack` callback during unwinding replaces the propagating one. Evidence: brief, "#1340" (checked locally).
- `_cleanup_tmpdir` cannot raise (`shutil.rmtree(..., ignore_errors=True)`), so #1340's tmpdir criterion is dropped. Evidence: `app_harness.py` `_cleanup_tmpdir`; milestone review `design/research/2026-12-04-testing-milestone-review/review.md`.
- No user code in the known corpus catches `DrainError`/`DrainFailure` or reads `task_exceptions`. Evidence: grep of `~/source/hautomate`, 2026-12-04.
- The ContextVar and tmpdir cleanup criterion of #1328 already shipped in #4264. Evidence: #1328 re-review section.

## Build

- [x] Implementation and tests committed
- [x] Full-suite run (`uv run nox -s dev`, `-n 4`, a few pytest-randomly seeds) with D9's rule on; any `INCOMPLETE` on a healthy app recorded under Calls made during the build, and D9 revisited per its Pick-C condition
- [x] Docs
- [x] Grep gate: `DrainError|DrainFailure|task_exceptions|install_exception_recorder|uninstall_exception_recorder|HarnessHassette` returns no hits outside `design/` and `CHANGELOG.md`
- [x] Ship-time challenge

**Calls made during the build:**

- `FailureKind` lives in `types/enums.py`, not `core/core.py`: `resources/` and `task_bucket/` import it, and `core.py` imports them, so a home in `core.py` is an import cycle.
- `report_failure` takes a keyword `label: str = ""` (`<what>: <name>`): D1's pinned note must name the task, listener or job, which `source` (a bucket or resource) can't give. Empty falls back to `source.unique_name`.
- The stub executor's `invoke_error_handler(handler, ctx)` gets no listener or job, so its report source is the root `RecordingHassette`; the label names the handler. Since ship-time challenge Finding 3, `take_failures` takes every report of a kind, so the source only supplies the default label.
- Exit backstop: every exit path reads without waiting (D3, ship-time challenge Finding 1).
- A non-DONE shutdown outcome with no TEARDOWN report becomes a plain `RuntimeError("app shutdown <RESULT>: <reason>")` member; the group is built with `BaseExceptionGroup` so a non-`Exception` member can't raise `TypeError`.
- `shutdown_batch` reports only `Exception` results (a `CancelledError` child result isn't a failure); a coordinator-raised exception is reported too, and the collector dedupes by identity against the harness catching `app.shutdown()` raising.
- Note formats: teardown `during teardown, <label>:\n<traceback>`; outcome `AppTestHarness: app shutdown <RESULT> (<reason>)`; startup `AppTestHarness: <app_key> failed during on_initialize` (for any init hook, per D6's pinned text).
- `harness_dispatch` lets non-`Exception` `BaseException`s (e.g. `pytest.fail`) propagate; `TaskBucket._done` reports them as `task: <mode_invocation name>`, and they are raised directly per D1.
- D7's `store.close` backstop: no path was found where `cleanup()` is skipped with the store open under the harness, except `_force_terminal`, which closes store connections synchronously itself. No extra backstop added.
- A non-`Exception` failure (`pytest.fail()`) read at a clean exit is treated like a failing body: the exit stack still unwinds, teardown failures become notes on it, and it propagates as is (D1, D7). `Exception` failures read at exit become one `HandlerError` member of the teardown group.
- Full-suite runs (`-n 4`): one in file order on the implementation commit (11867 passed), one with `--randomly-seed=4242` after the review fixes (11869 passed). No `INCOMPLETE` outcome on a healthy app, so D9's strict rule stands.
- A third full-suite run (`--randomly-seed=777`) after the ship-time challenge's attribution change (every report of a kind is taken) passed, 11877 tests: no framework-sourced report fails a healthy test.

## Addendum

- 2026-12-04: the clean-code gate made `report_failure`'s `label` required, since every site passes one; the empty-label fallback in the Build calls is gone.
- 2026-12-05: abandoned. PR #4636 closed unmerged; the branch `1328-1329-1340` holds the built code. Review rounds kept landing on two production designs that the harness can't fix from outside. Task ownership is inferred from `CURRENT_BUCKET` when a task is created, so a test body's own tasks (Python 3.11's `asyncio.wait_for`) land in the global bucket and get counted as app failures. Failures leave production through about ten separate swallow sites, so the harness's per-kind read windows kept missing late reports: a service's `serve()` failure during app shutdown, and framework children's TEARDOWN reports in `HassetteHarness.stop()`. Superseded by #4648, with prior art in `design/research/2026-12-05-task-failure-surfacing-in-test-harnesses/prior-art.md`. Still sound and carried into the issues: D7's primacy rule (#1328 and #1340, independent of the rework), the startup approach (#1328), `HandlerError` as an `ExceptionGroup` with label notes, `pytest.fail()` raised as is, error handlers running while the original still fails, and reading at exit without waiting (#1329). The `report_failure` seam, `RecordingHassette` collection and `FailureKind` read windows are what #4648 replaces.
