# Design: An Already-Reported Failure Type at Lifecycle Boundaries

**Date:** 2026-12-06
**Status:** built
**Mode:** sketch
**Issues:** #4660
**Prior art:** design/research/2026-12-05-lifecycle-failure-single-reporter/prior-art.md

## Summary

Spec 171 (`design/specs/171-lifecycle-single-failure-reporter/`, built on this branch) removed the per-exception "already reported" mark and gave each lifecycle failure path one reporter, chosen by where its catch sits. That works only along routes the design foresaw. A lifecycle failure is reported where it happens and then the same exception object is raised onward, so every catch further along can't tell "already reported" from "my own failure". PR #4674's review ledger found 16 findings over 5 rounds on that one mechanism. The two newest: a hook that awaits another resource's `initialize()` reports that resource's failure a second time (P's `fail_attempt()` in `src/hassette/resources/lifecycle.py`), and an `initialize()` spawned into a TaskBucket is reported again by `make_exception_handler()` (`src/hassette/task_bucket/task_bucket.py`). Generic report sites that run user code (bus handlers, scheduler jobs, bucket tasks) have the same gap for any front door they await.

This change puts the "already reported" fact in the exception's type. A lifecycle failure that has been reported and keeps travelling is a `ResourceFailedError` with the original as its cause. The channel never reports that type as a new failure. This replaces spec 171's positional rule for exceptions that cross from one lifecycle operation to another. Catch placement still decides who reports a resource's *own* work.

Where each piece lives:

- **The type:** `src/hassette/exceptions/apps.py`, beside `RestartRefusedError` and `LifecycleReentryError`, exported from `hassette.exceptions`.
- **Conversion** (report, then raise the type): `fail_attempt()` for init attempts, and the shutdown coordinator's outer `except` in `_run_shutdown_coordinator()`, both in `src/hassette/resources/lifecycle.py` (D2). The front doors' refusal path per D5: `refuse_restart()` reports the plain `RestartRefusedError` and returns `ResourceFailedError(..., operation="initialize")` `from` it, for both raise sites (`start()` and `coordinate_initialize()`) to raise. This also changes `redispatch_to_loop_thread()`'s `except RestartRefusedError` (`lifecycle.py`) to catch the wrapper, so a cross-thread `start()` refusal is still dropped there rather than reaching asyncio's handler. Inside `fail_attempt()` the order is: report, pass the exception it caught to `handle_failed()` (D4's unwrap governs what the status event shows), then raise `ResourceFailedError(...) from` it. The shutdown coordinator task's `report_when_done()` in `coordinate_shutdown()` is replaced by `mark_exception_retrieved()`, since its `except` now reports. The bare `raise` after each `fail_attempt()` call in `Resource._initialize_body()` and `Service._initialize_body()` becomes dead and is removed.
- **What the channel does with the type:** `deliver_failure()` and the module docstring's rule in `src/hassette/core/failure_report.py` (D3).
- **Unwrapping for records:** one helper in `src/hassette/utils/exception_utils.py`, next to `exception_message()`, called inside the helpers that turn an exception into a record or a string (D4). It imports the type from `hassette.exceptions`, which imports nothing from `hassette.utils` at runtime, so there is no cycle; `failure_report.py` already imports from `exception_utils`.
- **`initialize_children()`'s special catch** (`src/hassette/resources/operations.py`) goes away under D3. Its call sits outside the init body's `fail_attempt()` try (`Resource._initialize_body()`, `src/hassette/resources/base.py:583-590`, and `Service._initialize_body()`), so the build merges the body's two catches into one spanning the hooks, the child step and `handle_running()`: `fail_attempt()` then reports (D3's WARNING for a child's wrapper), transitions the parent to FAILED, and converts.
- **`start_children_and_wait()`** in `src/hassette/resources/operations.py` (D6).

Docs and tests the change touches:

- Pinned tests: `tests/unit/resources/test_start_children_and_wait.py` (expects `RuntimeError`, replaced by D6), the startup-reason strings in `tests/integration/test_core.py` and `tests/unit/utils/test_wait_for_wave.py` (D4), and `tests/unit/resources/lifecycle/test_single_reporter.py` (pins spec 171's positional rule).
- `docs/pages/core-concepts/internals/lifecycle.md`: the raise contract (`resource_name`, `operation`, `.original`), the refusal reached through `.original` (D5), and the dependent's one WARNING (D3).
- `docs/pages/troubleshooting.md`: add `ResourceFailedError` to the exception tree.
- `docs/pages/core-concepts/apps/task-bucket.md`: what `report_failure()` does with a `ResourceFailedError` (D3).
- `start_children_and_wait()`'s `Raises:` docstring (exported from `hassette.resources`, called by `HassetteHarness.start()`), and `docs/pages/testing/harness.md`'s startup-failure section.
- In-code and internal statements of the rule, which spec 171 rewrote around catch placement: `.claude/rules/resource-lifecycle.md` ("One failure channel, one reporter per failure"), `src/hassette/resources/REVIEW.md`, the `failure_report.py` module docstring, the `fail_attempt()`, `refuse_restart()`, `redispatch_to_loop_thread()` and `report_when_done()` docstrings, and the coordinator comment in `_run_shutdown_coordinator()` that names the coordinator task's `report_when_done()`.
- `ResourceFailedError`'s docstring says it is framework-raised (D3's accepted limitation).
- `start()`'s docstring `Raises:` (names `RestartRefusedError`) and the "raised from `start()`" text on `lifecycle.md`.
- The PR's `BREAKING CHANGE:` footer naming `initialize()`, `shutdown()`, `start()`'s task and synchronous refusal, and `start_children_and_wait()`.

Out of scope: non-lifecycle failures. Report sites keep reporting the exceptions they absorb; only `ResourceFailedError` gets new handling.

## Posture

- **Failure handling:** loud failure. The "already reported" fact lives in the exception type, never in an identity marker or a channel that remembers what it reported.
- **Compatibility:** break freely. `await resource.initialize()`, `shutdown()`, the task `start()` returns, and `start()`'s synchronous refusal raise the new type, with a `BREAKING CHANGE:` footer and no shim. Pre-V1. The harness surface users test through raises the sink's originals and is unaffected (Assumed).
- **Scope:** complete. Every lifecycle front door (init, `start()`'s task, shutdown), every site that receives what a front door raises (the init body's catch, `start_children_and_wait()`, the bucket exception handler, wave and app-status records), and deleting the machinery the type makes redundant.
- **Rollout:** ships outright in PR #4674.
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it on this branch.

## Decisions

### D1: What shape does the already-reported type take?

**Situation:** Callers of `await resource.initialize()` today receive the original exception (`ValueError`, etc.). After this change they receive the new type and need to find out which resource failed, during which operation, and what the original error was. A failure can also nest: P's hook awaits C, C's hook raised `ValueError`, so P's awaiter gets P's wrapper, whose cause is C's wrapper, whose cause is the `ValueError`.

**Deciding factor:** one public name whose `original` has one defined answer through nesting and copying.

**Options:**
- **A:** one class, `ResourceFailedError(HassetteError)`, with `resource_name`, `operation` (`"initialize"` or `"shutdown"`), and `original`: the root exception, passed to the constructor at conversion. When the exception being converted is itself a `ResourceFailedError`, the new wrapper takes its `.original` and is still raised `from` it, so the traceback chain shows every hop while `.original` names the root. Because it is a constructor argument, `original` survives pickling and deep copies (`ReconstructibleError` rebuilds from constructor arguments; `__cause__` isn't among them). Message: `"<resource> failed to <operation>: <Type>: <message of original>"`.
- **B:** a base class plus one subclass per operation (`ResourceInitializeError`, `ResourceShutdownError`), with the same attributes.
- **C:** one class with `resource_name` only; callers read `__cause__` themselves.

| | A | B | C |
|---|---|---|---|
| Public names added | 1 | 3 | 1 |
| Catch by operation | Attribute | `except` | No |
| Reach the original through nesting | `.original` | `.original` | Walk `__cause__` by hand |
| `.original` survives pickle and deepcopy | Yes (constructor argument) | Yes (constructor argument) | n/a |
| What peers do | Textual: one `WorkerFailed` | AppDaemon: `InitializationFail`, `AppStartFailure` | — |

**Recommendation:** A, because one name covers both operations, and `.original` saves every caller (and D4's records) from walking the chain.
**Pick B instead if** callers will commonly want `except` clauses that treat init and shutdown failures differently. **Pick C instead if** nested failures are rare enough that `.original` isn't worth a property.
**Reversibility:** easy before release (pre-V1); a published exception name is harder to change later.
**Ratified:** Chose A (one `ResourceFailedError` with `resource_name`, `operation`, and a root `original` passed to the constructor, carried forward when re-wrapping a wrapper) over per-operation subclasses or a bare class, to keep one public name whose `.original` has one defined answer through nesting and copying, accepting that callers distinguish init from shutdown by attribute rather than `except`.

### D2: Where does a reported failure become the type?

**Situation:** Today `fail_attempt()` reports the init attempt's failure and the body re-raises the original, so `_init_task`, `start()`'s joiner, and every `initialize()` caller end with that same original. The type has to appear somewhere between the report and the caller. On the shutdown side, the coordinator's outer `except` in `_run_shutdown_coordinator()` only records the INCOMPLETE outcome and re-raises; `report_when_done()` on the coordinator task is its reporter (spec 171 D6). Option A moves that report into the `except` itself, superseding that part of 171 D6.

**Deciding factor:** "reported" and "converted" happen in the same place, so no site has to trust from its position that what it received was already reported.

**Options:**
- **A:** the reporting site converts. `fail_attempt()` reports, then raises `ResourceFailedError(...) from exc`, so `_init_task` itself ends with the type, and every awaiter shares that one instance. The shutdown coordinator's outer `except` does the same.
- **B:** each front door converts. `coordinate_initialize()` catches what `asyncio.shield(init_task)` raised and raises a new `ResourceFailedError` for each awaiter. Internal tasks keep the original.

| | A | B |
|---|---|---|
| Places that convert | Each reporter (2, +D5) | Each front door (2) |
| Front door trusts its position | No | Yes: assumes all of `init_task`'s exceptions were reported |
| Lifecycle tasks end with | The type | The original |
| Notes and traceback across awaiters | Shared, as today | Fresh per awaiter |
| What peers do | AppDaemon: the layer that catches raises `InitializationFail from e` | Textual: `wait()` raises `WorkerFailed` per awaiter |

**Recommendation:** A, because B brings back exactly the positional trust this change removes: a front door converting anything `init_task` raises is only correct if every path in the body reported first.
**Pick B instead if** per-awaiter tracebacks matter, e.g. several joiners adding different notes to one failure.
**Reversibility:** easy (internal).
**Ratified:** Chose A (the reporting site reports, then raises `ResourceFailedError` from the original, so lifecycle tasks end with the type) over per-awaiter conversion at the front door, to keep reporting and converting in one place with no positional trust, accepting that awaiters share one exception instance as they do today.

### D3: What does the failure channel do when handed a `ResourceFailedError`?

**Situation:** Many report sites take whatever exception they caught and call `report_failure()`: P's `fail_attempt()` when P's hook awaited C, the bucket exception handler for a spawned `initialize()`, the bus and scheduler for a handler or job that awaited a front door, and shutdown hooks under `run_hooks(continue_on_error=True)`. Spec 171 D1 already settled one case by hand: when a registered child fails, the parent logs one WARNING naming the child, with no traceback and no sink entry (`initialize_children()` in `src/hassette/resources/operations.py`).

**Deciding factor:** one home for the rule, so a new report site gets it without knowing about it.

**Options:**
- **A:** `deliver_failure()` checks the type. For a `ResourceFailedError` it logs one WARNING on the owner's lifecycle logger, naming the failed resource and the original's type, plus the reporting site's `note` when one is given (an escalation's "shutting down Hassette", an optional service's "stays down"), with no traceback and no sink call. That branch never calls `add_note()`, so it doesn't mutate the instance other awaiters share. Every report site gets 171 D1's behavior for free, and `initialize_children()`'s special catch goes away.
- **B:** same as A, but at DEBUG.
- **C:** each receiving site checks the type itself (`fail_attempt()`, the bucket handler, bus and scheduler error paths, `run_hooks`).
- **D:** the channel reports it like any other exception (loud duplicate).

| | A | B | C | D |
|---|---|---|---|---|
| Fixes hook and spawned paths | Yes | Yes | Yes | No |
| Covers future report sites | Yes | Yes | Only if they check | No |
| Owner's failure visible in logs | WARNING | Hidden by default | Per site | ERROR, duplicate traceback |
| Sites to change | 1 | 1 | 4+ | 0 |
| Reporting site's `note` kept | In the WARNING text | In the DEBUG text | Per site | Added to the shared instance |
| What peers do | HA, AppDaemon: one non-traceback line naming the dependency | — | — | — |

**Recommendation:** A, because it puts the rule in one place and matches HA and AppDaemon: the root failure gets the traceback once, and each resource that failed because of it gets one line naming it.
**Pick B instead if** a WARNING per dependent (e.g. several apps awaiting one failed resource) is noise. **Pick C instead if** some site needs to treat the type differently from the rest.
**Reversibility:** easy.
**Ratified:** Chose A (`deliver_failure()` logs one WARNING for a `ResourceFailedError`, naming the failed resource, the original's type and the site's `note`, no traceback, no sink, no `add_note()`) over DEBUG, per-site checks, or reporting it again, to keep the rule in one home that every current and future report site follows while keeping each site's own context visible, accepting one WARNING per dependent resource, and that a `ResourceFailedError` raised by user code itself is logged the same way, with no traceback or sink entry (the type's docstring says it is framework-raised).

### D4: What do records show for a failure that arrives as the type?

**Situation:** Many places turn an exception into a record or a string, and under D2 each receives `ResourceFailedError` where it received the original before:
- `AppLifecycleInstances.initialize_instance()` passes what `initialize()` raised to `shutdown_instance(cause=exc)`, which records it with `set_app_status(error=cause)` (shown in the UI) and `failure_reason(cause)` (the outcome reason; `failure_reason()` in `src/hassette/core/app_lifecycle_common.py` has many other callers across the app lifecycle modules).
- `describe_wave_causes()` builds the fatal startup reason through `describe_error()` (`src/hassette/utils/service_utils.py`), which uses `type(error).__name__` directly.
- `handle_failed()` builds the FAILED status event through `extract_exception_fields()` (`src/hassette/events/hassette.py`), which carries `exception_type` onto the wire.
- `shutdown_batch()`'s INCOMPLETE reason and `shutdown_hook_outcome()`'s FAILED reason (`src/hassette/resources/operations.py`) name `type(exc).__name__`.
- `escalate_service_failure()`'s fatal reason (`src/hassette/core/service_failure.py`).
- App-tier bus and scheduler execution rows: `track_execution()` (`src/hassette/utils/execution.py`) records `error_type`, and drops `error_traceback` for `HassetteError`s (app-tier `known_errors`), which the type is.

**Deciding factor:** records stay as they are today at every site, including future ones, from one home (D3's deciding factor applied to records).

**Options:**
- **A:** the three callers named first (`shutdown_instance`'s `cause`, `failure_reason`, `describe_wave_causes`) unwrap through one helper.
- **B:** records show the type: `ResourceFailedError: garage_door failed to initialize: RuntimeError: ...`.
- **C:** unwrap where exceptions become records or strings. One helper, used inside `extract_exception_fields()`, `exception_message()`/`describe_exception()`, `track_execution()` (before its `known_errors` check and its `is_di_failure` `isinstance`), `track_execution()`'s traceback (formatted from the unwrapped exception, not `traceback.format_exc()` of the wrapper), and the `type(...).__name__` reason sites: `failure_reason()`'s type-name fallback (an original with an empty message, such as `TimeoutError()`, still records its own type name), `describe_error()`, `shutdown_batch()`'s and the shutdown hook outcome's reasons in `operations.py`, and `escalate_service_failure()`'s fatal reason. Error handlers' `ctx.exception` stays the wrapper, documented with `.original`. The predicate-error rows that `bus_service.py` and `scheduler_dispatch.py` build directly from `type(exc).__name__` stay as they are: a predicate is synchronous and can't await a front door.

| | A | B | C |
|---|---|---|---|
| Records unchanged at every listed site | No: misses the status event, reasons, execution rows | No: new `error_type`, longer reasons | Yes |
| Future record sites covered | Only if they unwrap | n/a | Yes, when they go through the listed helpers |
| App-tier execution rows keep the traceback | No | No | Yes |
| Sites to change | 3 callers | 0 | About 4 helpers plus the reason sites |
| What peers do | HA: entry state carries the original's reason | — | HA (same as A) |

**Recommendation:** C, because it is the only option that keeps records as they are today without listing every site by hand, and it keeps the app-tier traceback.
**Pick A instead if** only those three records matter. **Pick B instead if** knowing which resource the failure started in matters more in records than a short reason.
**Reversibility:** easy.
**Ratified:** Chose C (one unwrap helper inside the exception-to-record and exception-to-string helpers) over per-caller unwrapping or showing the type, to keep every record (UI, outcome and startup reasons, status events, execution rows) as it is today from one home, accepting that a record doesn't name the resource the failure started in and that error handlers still receive the wrapper.

### D5: How does `RestartRefusedError` fit the rule?

**Situation:** `refuse_restart()` reports the refusal, then the front door raises `RestartRefusedError`, a `FatalError` subclass carrying `resource_name` and the stored `outcome`. It is already reported when raised, so under D3 it has to be recognized as the type, or a hook that awaits a refused resource reports it a second time. `redispatch_to_loop_thread()` (`lifecycle.py`) catches it by name.

**Deciding factor:** the refusal's one report stays at ERROR, and every front-door failure has one shape.

**Options:**
- **A:** `RestartRefusedError(ResourceFailedError, FatalError)`. It is the type, `.original` returns itself, and `except RestartRefusedError` keeps working.
- **B:** the front door raises `ResourceFailedError(...) from RestartRefusedError(...)`, the same as any other failure. Callers catch the type and check the cause.
- **C:** leave it out of the rule and accept the duplicate on the hook path.

| | A | B | C |
|---|---|---|---|
| `except RestartRefusedError` still works | Yes | No | Yes |
| One shape for every front-door failure | No | Yes | No |
| Duplicate on the hook path | No | No | Yes |
| Refusal's own report stays at ERROR under D3 | No: demoted to a WARNING | Yes | Yes |
| What peers do | n/a: no peer refuses restarts | n/a | n/a |

**Recommendation:** B, because under A the refusal is itself a `ResourceFailedError`, so D3 demotes its one root report to a WARNING with no traceback and no sink call. B gives the refusal D2's shape: report the plain refusal, raise the wrapper from it. Callers reach the outcome through `exc.original.outcome`.
**Pick A instead if** `except RestartRefusedError` around a front door must keep working and the channel gains a separate entry point for root reports that skips D3's check.
**Reversibility:** easy.
**Ratified:** Chose B (`refuse_restart()` reports a plain `RestartRefusedError` at ERROR, and the front door raises `ResourceFailedError(...)` from it) over subclassing the type or leaving it out, to keep the refusal's one report at ERROR with no channel bypass and give every front-door failure D2's shape, accepting that `except RestartRefusedError` around a front door becomes a check on `.original` (one in-src site, `redispatch_to_loop_thread()`).

### D6: What does `start_children_and_wait()` raise when a child fails?

**Situation:** `start_children_and_wait()` starts every child, waits for the wave, and on failure raises `RuntimeError("Children of X failed to initialize: <causes>") from result.errors[0]`. It is called from hooks. Each child already reported itself, so the parent's `fail_attempt()` then reports the `RuntimeError` with the child's traceback chained: a hidden duplicate today. Under D2, `result.errors` hold `ResourceFailedError`s. Its own `TimeoutError` (not ready in time) is its own failure and stays as it is.

**Deciding factor:** the parent logs one line per failed child and never repeats a traceback.

**Options:**
- **A:** raise a new `ResourceFailedError` for the first failed child (same `resource_name`, `operation`, and `original`) `from` that child's exception, naming the other failed children in its message. The child's own instance, shared with its other awaiters, is never mutated. The "first failed child" is the first entry in `result.errors` that is a `ResourceFailedError`; a cancelled attempt's entry is `None` (`wait_for_wave()` in `src/hassette/utils/service_utils.py`) and is skipped. When no entry is a `ResourceFailedError` (every failed entry was cancelled), it raises today's `RuntimeError` text naming the children.
- **B:** raise a new `ResourceFailedError` naming the parent and listing every failed child, chained from the first.
- **C:** keep the `RuntimeError` (the parent reports it with the chained traceback).

| | A | B | C |
|---|---|---|---|
| Parent repeats a traceback | No | No | Yes |
| Every failed child named in the WARNING | First only (the rest in the message) | Yes | Yes |
| Mutates the child's shared instance | No | No | No |
| A cancelled child (`None` entry) handled | Yes: skipped; all-cancelled falls back to the `RuntimeError` | Needs the same rule | Yes |
| `resource_name` means the failed resource | Yes | No: names the parent | n/a |
| What peers do | HA: one line naming the failed dependencies | HA (same) | — |

**Recommendation:** A, because it keeps D1's meaning of `resource_name`, and the other children each already logged their own traceback.
**Pick B instead if** the parent's one line must list every failed child.
**Reversibility:** easy.
**Ratified:** Chose A (a new `ResourceFailedError` for the first non-cancelled failed child, chained from its exception and naming the other failed children in its message; all-cancelled falls back to today's `RuntimeError`) over a parent-named error or keeping the `RuntimeError`, to keep `resource_name` meaning the failed resource, never repeat a traceback, and never mutate the child's shared instance, accepting that the parent's WARNING names only the first failed child.

### D7: Does a `FatalError` raised inside an attempt get converted too?

**Situation:** Under D2, `fail_attempt()` converts any `Exception`. `FatalError` subclasses (config errors and the like) raised from a hook would then reach callers as the type's cause instead of as themselves. The `except FatalError` sites are `Service._serve_wrapper()` (serve failures, not front doors) and the CLI's `run_forever()` path (FatalError comes from `Hassette._fail_startup()`, raised fresh), so no direct caller of a front door reads a `FatalError` coming out of it. One indirect path does: a service whose `serve()` awaits another resource's front door hands that front door's exception to `_serve_wrapper()`, which today sends a `FatalError` to `handle_crash()` (CRASHED). Converted, it takes the `except Exception` branch and ends FAILED.

**Deciding factor:** one rule with no special cases.

**Recommendation:** convert it like any other `Exception`; only `BaseException`s that aren't `Exception` (`CancelledError`, `KeyboardInterrupt`) pass through unchanged.
**Pick passing `FatalError` through instead if** some caller of `initialize()` needs `except FatalError` to see a hook's fatal error directly.
**Reversibility:** easy.
**Ratified:** Chose converting a `FatalError` like any other `Exception` over passing it through, to keep one rule with no special cases, accepting that a hook's `FatalError` reaches callers as the type's cause, and that a service whose `serve()` awaited a front door that failed with a `FatalError` ends FAILED instead of CRASHED.

## Assumed

- The test harness raises the exceptions delivered to the sink at exit, not what `initialize()` raised, so `pytest.raises(ValueError)` around an `AppTestHarness` block for an app failure is unaffected. Harness setup failures that come from `start_children_and_wait()` (`HassetteHarness.start()`, `src/hassette/testing/_harness.py:350`) follow D6. Evidence: `AppTestHarness.__aexit__` raises from `self.app_failures()` (`src/hassette/testing/app_harness.py:409-428`); `__aenter__` re-raises its setup exception with failure notes attached (`:280-288`). Docs snippets `docs/pages/testing/snippets/testing_expected_failure.py` and `testing_failures_at_exit.py` rely on this.
- The startup-timeout report in `initialize_instance()` is that site's own `TimeoutError` from `anyio.fail_after` and is absorbed there, never raised onward, so its note stays where it is. Evidence: `src/hassette/core/app_lifecycle_instances.py:127-139`.
- `shutdown()` raises only when the coordinator fails outside the body. A raising body becomes an `INCOMPLETE` outcome, reported by the body task's `report_when_done()`. Evidence: `_run_shutdown_coordinator()` in `src/hassette/resources/lifecycle.py` (body `except Exception` and outer `except Exception`).
- `shutdown_batch()` already treats a child's raised `shutdown()` as `INCOMPLETE` without reporting it. Evidence: `src/hassette/resources/operations.py` (`results = await asyncio.gather(..., return_exceptions=True)` loop).
- `make_exception_handler()` passes every unretrieved task exception to `report_failure()`, so D3 covers the spawned-`initialize()` path with no change to the handler. Evidence: `src/hassette/task_bucket/task_bucket.py:520-527`.
- `LifecycleReentryError` is raised only inside the resource's own lifecycle task, so the body's catch reports and converts it as that resource's own failure. Evidence: `reject_lifecycle_reentry()` in `lifecycle.py`; `failure_report.py` module docstring.
- Spec 171 D1 (a parent logs one WARNING naming a failed child, no traceback, no sink entry) still holds; D3 moves it from `initialize_children()` into the channel. Evidence: 171 `design.md` D1; `initialize_children()` in `operations.py`.
- `mark_exception_retrieved()` is needed on every lifecycle task the framework holds (`_init_task`, `start()`'s joiner, and the shutdown coordinator task once D2 moves its report into the `except`): without it, under D3 every unretrieved lifecycle task would log an extra WARNING through the bucket handler. Evidence: `coordinate_initialize()`, `start()`, `coordinate_shutdown()` in `lifecycle.py`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `ResourceFailedError.__init__` takes the exception it is converting as `cause` (the parameter is named for the `__cause__` it sets, so it isn't confused with the root `.original` attribute; renamed at the ship-time challenge), sets `__cause__` to it, and stores its `.original` when that is itself a `ResourceFailedError` (D1's "carried forward"). Every conversion site passes the exception it caught, unchanged, so one place holds both the nesting and the chaining rule. This also serves the sites that return the wrapper for a front door to raise (`refuse_restart()`, D6's helper), and `fail_attempt()` returns its wrapper the same way, raised by the init body as `raise await fail_attempt(self, exc)`.
- The type builds its message with its own `str()` fallback rather than `safe_str()`: `hassette.exceptions` imports nothing from `hassette.utils`, whose package `__init__` imports modules that import `hassette.exceptions`.
- D3's WARNING reads `"<owner> failed: <failed resource> failed to <operation> (<original type>)"`, plus `"; <note>"` when the site gave one, so 171 D1's parent-names-child line keeps its shape.
- D6's "other failed children" go in the new instance's message through a keyword `detail=` on the constructor (`children_failed_error()` in `operations.py`), not as an `add_note()`, matching the ledger's "in its message".
- Type-name record and reason sites call one helper, `failure_type_name()` (`exception_utils.py`), and message sites rely on `exception_message()` unwrapping itself. That covers D4's listed sites plus three it didn't name: the `cleanup()` and `_on_children_stopped()` reasons in `Resource._shutdown_body()`, the coordinator's shutdown-body reason, and the app lifecycle telemetry row's `exception_type` (`core/telemetry/lifecycle_rows.py`).
- The app registry's FAILED entry unwraps for its stored traceback (`error_traceback`), alongside its message, which `exception_message()` already unwraps. `get_traceback_string()` itself doesn't unwrap: it also formats log records, where the wrapper's chain shows the hops.
- `docs/pages/testing/harness.md` is unchanged: its startup-failure section reads the sink's originals (Assumed), and `HassetteHarness` setup failures aren't documented there.
