# Design: Task ownership and one failure channel

**Date:** 2026-12-05
**Status:** built
**Mode:** sketch
**Issues:** #4648, #1947
**Prior art:** design/research/2026-12-05-task-ownership-failure-map/prior-art.md

## Summary

PR #4636 (closed) tried to make `AppTestHarness` fail tests on app failures by adding a report call at about ten production sites. Every review round ran into two production flaws, documented in the structural map at `design/research/2026-12-05-task-ownership-failure-map/research.md`:

1. **Ownership is inherited from whichever code started the work.** Only `TaskBucket.spawn()` sets `CURRENT_BUCKET` (`src/hassette/task_bucket/task_bucket.py`); every other task joins the bucket of the task that created it. Handlers and jobs land correctly in the app's Bus or Scheduler bucket. Lifecycle hooks, error handlers and predicate error handlers don't: in production an app's raw `create_task()` in `on_initialize` lands in `AppHandler`'s bucket and leaks past a runtime app stop, and shutdown hooks at exit run in the already-sealed global bucket, so their `create_task()` raises `TaskBucketSealedError` (#1947).
2. **Failures leave through many sites, each logging and recording by hand** (the map's swallow-site table, scoped by D6). `TaskBucket._done` logs ERROR "task crashed" even when an awaiter handled the exception (probe-confirmed false ERROR in production), and calling `.exception()` silences asyncio's own never-retrieved report. A raising `on_shutdown` is reported as a successful stop (map row 23).

This change fixes both in production, then has the harness listen to the result:

- **Ownership:** every place user code starts (lifecycle hooks, error handlers, predicate error handlers) runs under the bucket of the resource that owns it. Home: `src/hassette/resources/operations.py` (`run_hooks`), `src/hassette/resources/lifecycle.py`, `src/hassette/core/command_executor.py`, `src/hassette/core/bus_service.py`, `src/hassette/core/scheduler_dispatch.py`.
- **Failure criterion:** a bucket task's failure is reported by a loop exception handler that fires only for exceptions nobody retrieved. Home: next to `make_task_factory` in `src/hassette/task_bucket/task_bucket.py`, installed and restored wherever the factory is (`Hassette.run_forever` in `src/hassette/core/core.py`, `HassetteHarness.start/stop` in `src/hassette/testing/_harness.py`). With the 3.12 floor (PR #4651), the handler finds the owning bucket from `task.get_context()`. The handler handles only contexts whose `future` is a bucket task with an `exception`; every other context goes to the handler it replaced, or to `loop.default_exception_handler` when there was none. In the harness, `gc.collect()` runs after every child has stopped and before the loop handler and task factory are restored; the read follows. A harness test has an app task raise during the app's stop and checks that it's raised on exit. `ListenerMissRecorder.flush_task` (`src/hassette/core/listener_miss_recorder.py`) observes its own task (D4).
- **One failure channel:** production owns it, absorb sites report into it instead of logging by hand, and the harness sets itself as the sink. Home: `Hassette.report_failure` and `Hassette.failure_sink` in `src/hassette/core/core.py` (D5). It reports each exception object once: a second report of the same object is dropped and logged at DEBUG.
- **Teardown:** `TaskBucket` no longer seals (D10; mechanics in its table's column D). Homes: the looping cancel stage in `_run_task_bucket_shutdown_stage` and `_force_terminal` (`src/hassette/resources/base.py`); the stage-finished flag and its WARNING in `TaskBucket` (`src/hassette/task_bucket/task_bucket.py`); the leftover cancel on the restart path in `src/hassette/resources/lifecycle.py`, where `reopen()` is called today; the stage-finished check at the bus and scheduler sites named in D10; `SchedulerStoppedError` beside `TaskBucketSealedError` in `src/hassette/exceptions/apps.py`, exported from `src/hassette/exceptions/__init__.py`, replacing it in the `Job.submit`/`submit_job` docstrings. Map row 23's raising-hook-as-success is decided in D9.

"Finding N" references in this ledger point to the `sketch-challenge` record in `review-log.jsonl` beside it.

**Deleted** (sketch challenge, Finding 10; the build greps for remaining `seal`, `is_sealed`, `reopen`, `TaskBucketSealedError` and `PROTECT_TASK` references, including the `LifecycleMixin` protocol in `src/hassette/resources/mixins.py`, comments in `src/hassette/core/core.py`, `src/hassette/task_bucket/REVIEW.md` and docstrings in `src/hassette/execution_mode.py`): `TaskBucket._done`'s exception path, `_exception_recorders`, `ExceptionRecorderT` and the recorder API (D4, D11); `PROTECT_TASK` and `DrainError` (D11); `seal()`, `is_sealed`, `reopen()`, `TaskBucketSealedError` and the rejected-task path in `add()` (D10); the sealed-bucket rationale in `create_lifecycle_task`'s docstring and its call-site comments (the helper and its call sites stay, D10); the `seal()` call in `_force_terminal` (`src/hassette/resources/base.py`), which still takes its pending-name snapshot (D10); and `_last_error_logged` with the exception observer's DEBUG-vs-ERROR switch (`src/hassette/resources/lifecycle.py`, `src/hassette/resources/mixins.py`), replaced by `report_failure` reporting each exception object once through a marker attribute on the exception (exceptions can't be weakly referenced).

**Docs and frontend:** the docs site changes in the same PR: `docs/pages/core-concepts/apps/task-bucket.md` (ownership rule, failure criterion, recorder removal, `Hassette.report_failure` and `failure_sink`), the app lifecycle and error-handler pages for D1–D3 and D9, the testing pages that document `DrainError` and the drain (`docs/pages/testing/harness.md`, `docs/pages/testing/concurrency.md` and their snippet; D8, D11, D12), plus migration notes. No new persisted fields; a stopped app that failed its hook shows the existing FAILED status in the UI, so no frontend change.

**Harness:** `AppTestHarness` is the channel's sink for its whole life and, on a clean exit, raises the app's collected failures (D8, D12). Homes: the exit read, the owner-ancestry filter and the raise go in `AppTestHarness.__aexit__` (`src/hassette/testing/app_harness.py`); the drain's recorder and `DrainError` path come out of `src/hassette/testing/_simulation.py`. That is the clean-exit half of #1340, pulled in so the read rule ships with the channel. The harness's dispatch stub (`harness_dispatch` in `src/hassette/testing/_harness_support.py`) reports a handler failure and any error-handler failure through `report_failure` with the app as owner, as production's `CommandExecutor` does under D6, so exit raises them; raising at the `simulate` call stays in #1329 (sketch challenge, Finding 9).

**Out of scope:** #1329 (handler failures surfacing at the simulate call) and the primacy half of #1340 beyond D12's rule. Each is rebuilt on this as its own small PR. #3114 (TaskBucket stops subclassing Resource) stays a separate refactor; the prior art found nothing tying it to this.

## Posture

- **Failure handling:** happy path with loud failure; no retries or degraded modes. The reporting path itself must never crash the code that reports.
- **Compatibility:** break freely. `TaskBucket`'s public API (`install_exception_recorder`, `TaskBucketSealedError`, `is_sealed`) and log output may change, with a changelog entry and migration notes; no compat shims.
- **Scope:** #4648's acceptance criteria 1–4 (owner known, one channel, read rule, framework-teardown policy) plus map row 23 (raising `on_shutdown` reported as success), with the harness as the channel's sink and raising collected app failures on a clean exit (the clean-exit half of #1340, added during ratification of D8: it ships here because D11 removes `DrainError`, so without it app failures would stop failing tests in this PR). #1329 is a follow-up PR.
- **Rollout:** ships outright as `feat!:`.
- **Hardening:** project defaults. A failure from a task nobody awaited is reported when the task is garbage-collected (0–2 loop turns normally, later through a reference cycle, and only when the reference goes for a task something still holds), as HA and AppDaemon accept.
- **Altitude:** `build`; one session builds it from file-level references.

## Decisions

### D1: Which bucket do lifecycle hooks run under?

**Situation:** `run_hooks` (`src/hassette/resources/operations.py`) runs `before_/on_/after_initialize` and the shutdown hooks inside lifecycle tasks made by `create_lifecycle_task` (`src/hassette/resources/lifecycle.py`), which copies the creator's context. So an app's hooks inherit whatever bucket the starter held: `AppHandler`'s at bootstrap, a Bus bucket on reload, the sealed global bucket at process exit. Any `create_task`, `gather` or library call in a hook lands there.

**Deciding factor:** work a hook starts belongs to the resource whose hook it is, by construction, with one rule for every resource.

| | A: Each resource's hooks run under its own bucket | B: Only App hooks run under the app's bucket | C: Leave inheritance; rely on D10 to stop the sealed-bucket raise |
|---|---|---|---|
| Fixes #1947 (shutdown hook `create_task` at exit) | Yes: the resource's bucket is cancelled only after its hooks (`base.py` stage order) | Yes for apps; framework services' hooks still inherit | Masks it: tasks land in the root bucket after its seal |
| `on_initialize` raw tasks owned by the app | Yes | Yes | No: stay in `AppHandler`'s bucket and leak past a runtime stop |
| Rules to remember | One: hooks run under their resource's bucket | Two: apps differ from everything else | None new |
| Shutdown hook can use tasks it creates | Yes: they're cancelled at the bucket stage right after the hooks (AppDaemon order) | Same for apps | Unchanged |
| What peers do | HA, AppDaemon, NetDaemon tie hook-created work to the owner object and cancel it at unload (prior art Q3) | Same, apps only | No peer leaves hook work with whoever started the app |

**Recommendation:** A, because it states ownership once in `run_hooks` for every resource, and fixes #1947 and the `AppHandler` leak together.
**Pick B instead if** a framework service relies on its hooks' tasks outliving its own bucket. **Pick C instead if** hooks should keep today's ownership and only the raise should go.
**Reversibility:** easy (one context manager at one call site)
**Ratified:** Chose running every resource's hooks under its own bucket over app-only or leaving inheritance, to state ownership once in `run_hooks` and fix #1947 and the AppHandler leak, accepting that framework services' hook-created tasks are now cancelled at their own bucket stage.

### D2: Where do error handlers and predicate error handlers run?

**Situation:** when a handler or job fails, `CommandExecutor` spawns the user's error handler in its own bucket (`src/hassette/core/command_executor.py`, the two `spawn` calls in the error paths). Predicate error handlers are spawned in `BusService`'s or `SchedulerService`'s bucket (`bus_service.py`, `scheduler_dispatch.py`). So user code runs in a framework bucket: its tasks outlive the app, and its failures can't be attributed to the app.

**Deciding factor:** user code runs in the app that owns it, so stopping the app stops it and its failures name the app.

| | A: The owning app's Bus or Scheduler bucket (the failed callback's owner's bucket) | B: The app's own `task_bucket` | C: Keep framework buckets |
|---|---|---|---|
| Cancelled when the app stops | Yes | Yes | No (outlives the app) |
| Failure attributed to the app | Yes | Yes | No |
| Matches where the failed callback ran | Yes: same bucket as the handler or job | No: a different bucket in the same app | No |
| Harness sees it | Reported with the app as owner, so exit raises it (D8, D12) | Same | No: owner is a framework service |
| What peers do | NetDaemon runs `onError` inline with the callback; AppDaemon and Textual attribute by the dispatcher (prior art Q2) | Same attribution, different bucket | No peer runs it in a framework service |

**Recommendation:** A, because the error handler is the failed callback's continuation and belongs in its owner's bucket. For a predicate error handler, the owner is the app that registered the listener.
**Pick B instead if** you want every app-run piece of user code in one bucket. **Pick C instead if** an error handler should be able to report a failure after its app has stopped.
**Reversibility:** easy
**Ratified:** Chose running error handlers and predicate error handlers in the owning app's Bus or Scheduler bucket (the failed callback's owner's bucket) over the app's task_bucket or framework buckets, so app stop cancels them and their failures name the app, accepting that an error handler still running when its app stops is cancelled.

### D3: Do raw tasks started in `on_initialize` survive a runtime app stop?

**Situation:** follows from D1-A; recorded separately because it changes user-visible behaviour. Today they live in `AppHandler`'s bucket (production) and keep running after the app stops or reloads, which leaks a task per reload. Under D1-A they live in the app's bucket and are cancelled when it stops. A user app could rely on the old behaviour; that can't be measured in this repo.

**Deciding factor:** a stopped app leaves nothing running.

| | A: Cancelled with the app | B: Keep them running (move to a framework bucket) |
|---|---|---|
| Reload leaks a task per cycle | No | Yes, as today |
| Behaviour change for users | Yes: changelog and migration note; the task now stops with the app | None |
| What peers do | HA, NetDaemon cancel owner-tracked work at unload; peers leave untracked implicit tasks alone (prior art Q1) | Peers that don't track implicit tasks behave like this |

**Recommendation:** A, because hassette already tracks these tasks through inheritance, and a tracked task outliving its app is the leak the map found.
**Pick B instead if** you know of apps that start long-lived work in `on_initialize` expecting it to survive a reload.
**Reversibility:** easy
**Ratified:** Chose cancelling on_initialize's raw tasks with the app over keeping them running, to end the per-reload leak, accepting a behaviour change that needs a changelog entry and migration note.

### D4: Which task failures count?

**Situation:** `TaskBucket._done` logs ERROR for every task that ended with an exception, including ones an awaiter retrieved (`gather(..., return_exceptions=True)`, `await` + `except`). The probe (`design/research/2026-12-05-task-ownership-failure-map/probe-unhandled-exceptions.md`, 13 scenarios on 3.11 and 3.14) showed a loop exception handler that receives asyncio's never-retrieved report is correct in every scenario, provided `_done` stops calling `.exception()` and the bucket drops its reference when the task ends.

**Deciding factor:** no false failures, with the fewest mechanisms.

| | A: Unretrieved-only for every bucket task (loop handler) | B: Split: `spawn()` tasks count every exception at completion; inherited tasks unretrieved-only | C: Keep counting every exception |
|---|---|---|---|
| False ERROR for a handled exception | None | For a `spawn()` task whose caller awaits and handles it | Yes, today's bug |
| Report timing | At GC: 0–2 loop turns normally | Immediate for `spawn()` tasks, GC for the rest | Immediate |
| Mechanisms | One (loop handler) | Two, plus marking which tasks were spawned | One |
| asyncio's own never-retrieved report | Replaced by ours, never silenced | Silenced for `spawn()` tasks | Silenced |
| What peers do | HA, AppDaemon, anyio runner: unretrieved-only via loop handler (Q4) | TaskGroup, anyio, NetDaemon count every exception, because the owner awaits its tasks | Sentry's task factory; users file complaints about it |

**Recommendation:** A, because a `TaskBucket` never awaits its tasks, so the reason TaskGroup counts everything (the owner awaits) doesn't apply; this departs from the prior-art brief's split recommendation for that reason.
**Pick B instead if** a `spawn()` task's failure must be reported before garbage collection, e.g. because some spawned tasks are kept referenced after they finish.
**Reversibility:** easy
**Ratified:** Chose unretrieved-only for every bucket task via one loop exception handler over a spawn()/inherited split or counting every exception, to end false ERRORs with one mechanism, accepting that failures are reported at garbage collection rather than at task completion. At the sketch challenge (Finding 4), accepted as a known limitation, as HA's `hass` test fixture and production handler do (`pytest_homeassistant/plugins.py`: loop handler only, no sweep, no collection before the read): a failed task that something still references is reported only when the reference goes, so a harness test can pass over it; `docs/pages/core-concepts/apps/task-bucket.md` says to await or observe tasks you keep, and `ListenerMissRecorder.flush_task` (`src/hassette/core/listener_miss_recorder.py`) is changed to observe its own task.

### D5: What shape is the failure channel, and where does it live?

**Situation:** there's no single place failures go. `report_service_failure` (`src/hassette/core/core.py`, routed in `src/hassette/core/service_failure.py`) is a synchronous, never-awaiting, harness-replaceable seam for one kind. Everything else logs at its own site. Per-resource loggers already carry the owning app's identity (`src/hassette/resources/base.py`). This is the structural gap: the channel has no existing home.

**Deciding factor:** sites stop ordering and guarding their own reports (#4648 AC2), and the harness gets the exception object and its owner without parsing logs.

| | A: `FailureChannel` object owned by `Hassette`; `report(owner, exc, kind)` logs through the owner's logger and fans out to subscribers | B: Logging is the channel: sites log with `exc_info`; a logging handler collects records (HA `system_log`) | C: A `report_failure` method on `Hassette` (PR #4636's shape) | D: `Hassette.report_failure(owner, exc)` that logs, guards and never raises, plus one `failure_sink` slot; no `kind` |
|---|---|---|---|---|
| Sites stop logging and guarding by hand | Yes: the channel logs, guards `str(exc)`, and never raises | No: each site still logs, orders and guards | Only if per-site logs are removed; #4636 didn't | Yes: the method logs, guards `str(exc)`, and never raises |
| Harness gets exception object + owner | Yes, typed | From `record.exc_info` and the logger name; the logging pipeline's `prepare()` resolves `exc_info` before the queue, so a handler must sit before it | Yes | Yes, typed |
| Classifies kind (task, handler, hook, teardown) | Yes, a `kind` argument | Only via `extra=` conventions | Yes | No: D7 and D12 filter by whether the owner has an `App` ancestor, the only reader `kind` had |
| User's own `logger.exception` counts as a failure | No | Yes (HA's `fail_on_log_exception` model) | No | No |
| Grows the `Hassette` coordinator | One attribute | No | One method plus subscriber state | One method and one attribute, beside `report_service_failure` |
| What peers do | Textual: sites call `_handle_exception`, the channel renders (Q7) | HA: logging plus a passive handler (Q6, Q7) | No peer keeps per-site logs plus a separate API | Textual: a method sites call (`_handle_exception`) |

**Recommendation:** D (revised at the sketch challenge, Finding 7), because `kind` had no reader beyond D7's filter, which owner ancestry answers, and the method sits beside its precedent `report_service_failure`; one harness per `Hassette` needs only one sink.
**Pick A instead if** more than one consumer needs the failures or a `kind` classification has a real reader. **Pick B instead if** you'd rather have zero new API and accept that every site keeps its own logging discipline. **Pick C instead if** a separate class is more structure than a method warrants.
**Reversibility:** hard (every absorb site and the harness bind to it)
**Ratified:** Chose `Hassette.report_failure(owner, exc)` with one `failure_sink` slot and no `kind` (D) over the `FailureChannel` object, logging-as-channel, or #4636's method beside per-site logs, so sites stop ordering and guarding their own reports, the harness gets the typed exception and owner, and every part of the signature has a reader, accepting one sink at a time (widening the slot to a list later is additive). First ratified as A; re-ratified at the sketch challenge (Finding 7). At the sketch challenge, accepted as known limitations: `report_failure` can run inside a garbage-collection finalizer and log through a `queue.Queue`-backed handler, so a collection landing inside that queue's lock on the same thread can hang the process, as asyncio's own report already can (Finding 13); and a fault inside `report_failure` or the sink is logged through a plain stdlib logger rather than raised, so a buggy sink can let a test pass while the log shows the error (Finding 14).

### D6: Which sites report through the channel?

**Situation:** the map lists about 25 absorb sites in about 13 modules: task failures, handler and job failures (`CommandExecutor._execute`), error-handler failures, predicate and trigger failures, init and shutdown hook failures, `cleanup()`, `_on_children_stopped`, `handle_stop`, child shutdown in `shutdown_batch`, the shutdown coordinator, the exception observer, service `serve()` failures, exit-stage deadlines, and cross-thread redispatch. Several log twice or three times for one failure (map: double reporting).

**Deciding factor:** one channel means every failure goes through it once.

| | A: Every absorb site reports through the channel; per-site failure logging is removed | B: Only user-code sites (handlers, jobs, error handlers, predicates, triggers, hooks) and task failures |
|---|---|---|
| Duplicate ERROR lines for one failure | Gone (the extra lines at map rows 2, 3, 4 and 21 are deleted, which needs no channel) | Gone the same way |
| #4648 AC2 for the teardown steps it names | Met: no site guards or orders its own report | Not met: framework teardown sites keep guarding their own log line |
| `str(exc)` guarded and one log format | Everywhere, in the channel | Only at routed sites |
| Size | about 25 sites, about 13 modules | about 12 sites |
| What peers do | Textual routes every pump failure through `_handle_exception`; HA routes every `log_exception` through one helper | No peer splits by who wrote the code |

Things that are records rather than reports stay at their sites: `ExecutionRecord` telemetry rows, `ShutdownOutcome` fields, status transitions and events, the `AppRegistry` FAILED entry, and the fatal-reason latch with its escalation (`route_service_failure` keeps escalating; its log lines go through the channel).

**Recommendation:** A, because B leaves the double-logging and keeps a second path the harness can't see.
**Pick B instead if** the build must stay small and framework teardown logging can be cleaned up later.
**Reversibility:** easy per site
**Ratified:** Chose routing every absorb site through the channel (table corrected at the sketch challenge, Finding 6: the gain is AC2 and one guarded format, while the double-log fix is deletion) and removing per-site failure logging over user-code sites only, so each failure is reported once and the harness sees every failure, accepting the larger build; records (telemetry rows, outcomes, statuses, registry, fatal latch) stay at their sites.

### D7: Do framework services' teardown failures fail a test?

**Situation:** when `HassetteHarness.stop()` tears down framework children (BusService, SchedulerService, the database, and so on), their failures are framework bugs, not the app under test. #4636 kept finding these TEARDOWN reports arriving after its read window.

**Deciding factor:** a test fails for its app's failures, not for the framework's.

| | A: Logged, never fail the test | B: Fail the test like app failures |
|---|---|---|
| A framework teardown bug breaks unrelated user tests | No | Yes |
| Framework bug visibility | ERROR log in the test output; hassette's own suite can assert on it | Loud everywhere |
| What peers do | HA logs failing framework shutdown jobs instead of failing the test (task-failure brief) | No peer found |

**Recommendation:** A, because a user's test suite isn't where a framework teardown bug should surface.
**Pick B instead if** you want hassette's own system tests to catch teardown bugs through user-facing failures rather than log assertions.
**Reversibility:** easy (an owner-ancestry filter in the harness sink)
**Ratified:** Chose logging framework services' teardown failures without failing the test over failing it, so a user's test fails only for its own app, accepting that framework teardown bugs surface only as ERROR lines and hassette's own log assertions. At the sketch challenge (Finding 12), accepted as a known limitation: a task scheduled from a thread that doesn't carry hassette's context is owned by `Hassette`, so its failure is logged but doesn't fail the test.

### D8: When does the harness read failures?

**Situation:** the drain (`src/hassette/testing/_simulation.py`) installs an exception recorder on `app.task_bucket` only, so handler-body tasks in `app.bus.task_bucket` are missed (#1346's gap), and `DrainError` rarely fires for the failures that matter. #4636 read reports in per-kind windows and kept finding reports after its windows. With D4, a failure arrives when its task is collected, so any read must first collect garbage.

**Deciding factor:** no failure falls outside a read window, with no per-kind windows.

| | A: Sink live from harness start to after the final stop; read at drain points and once after the final stop | B: Sink live for the whole harness; read once, after the final stop, after `gc.collect()` | C: Per-kind windows (#4636) |
|---|---|---|---|
| Failures arriving during teardown | Caught by the final read | Caught | Missed outside their window |
| Drain surfaces failures | Yes, `DrainError` from the channel | No: the drain only waits; `DrainError` is removed (D11) | Yes |
| Machinery | One sink, two read points | One sink, one read | One window per kind |
| What peers do | No peer reads mid-run | HA and Textual: collector live for the whole run, read once at the end (task-failure brief P2) | No peer |

**Recommendation:** B (chosen at ratification over the original recommendation, A, which kept the drain's `DrainError`), because `DrainError` was compensating for the missing model and HA and Textual read once at the end.
**Pick A instead if** `DrainError` is a feature worth keeping. **Pick C instead if** failures must be attributed to the operation running when they arrived.
**Reversibility:** easy
**Ratified:** Chose one sink live for the whole harness, read once after the final stop (B; the stop collects garbage before restoring the loop handler, Summary's Failure criterion bullet), over drain-point reads or per-kind windows, because DrainError was compensating for the missing model and HA and Textual read once at the end, accepting DrainError's removal (D11) and pulling the clean-exit raise (D12) into this PR so app failures keep failing tests.

### D9: Is a raising `on_shutdown` a successful stop?

**Situation:** when a shutdown hook raises, `run_hooks` records a FAILED outcome, but `AppLifecycleService.shutdown_instance` (`src/hassette/core/app_lifecycle_instances.py`) treats a FAILED-but-restart-safe outcome as success: INFO "Stopped app", status STOPPED, counted in `outcomes.succeeded`. Spec 141 justified that only for a slow `cleanup()`, never for a raising hook. The same FAILED outcome also covers a `cleanup()` that raised or timed out (`.claude/rules/resource-lifecycle.md`, Shutdown outcomes); under every option below those are treated the same as a raising hook.

**Deciding factor:** report what happened, without blocking a restart that's safe.

| | A: Report failure (ERROR, status FAILED, `outcomes.failed`); restart still allowed when restart-safe | B: Report failure and refuse restart until the process restarts | C: Keep reporting success |
|---|---|---|---|
| User sees their hook failed | Yes | Yes | Only in the log |
| App can be restarted after fixing config | Yes | No | Yes |
| What peers do | Textual exits 1 but nothing is left to restart | HA: `FAILED_UNLOAD`, unrecoverable until restart (Q8) | AppDaemon, NetDaemon: stopped, logged |

**Recommendation:** A, because HA, the closest peer, says a raising unload isn't success, and hassette's restart-safety check already proves nothing is left running.
**Pick B instead if** a hook failure should force the user to restart hassette before the app runs again. **Pick C instead if** a hook failure should stay a log-only event.
**Reversibility:** easy
**Ratified:** Chose reporting a raising shutdown hook as a failure (ERROR, status FAILED, outcomes.failed) while still allowing a restart-safe restart, over refusing restart or keeping success, so users see their hook failed, accepting a divergence from AppDaemon and NetDaemon.

### D10: What happens to work created while or after a bucket shuts down?

**Situation:** a sealed `TaskBucket` does two jobs today. (1) `TaskBucket.add` cancels a task that lands in a sealed bucket by inheritance and raises `TaskBucketSealedError` into whoever called `create_task()` (`src/hassette/task_bucket/task_bucket.py`). The root bucket is the loop's fallback and is sealed before the root's children stop, which causes #1947 and is why `create_lifecycle_task` (`src/hassette/resources/lifecycle.py`) bypasses the factory for exit gathers. (2) `spawn()` refuses work on a sealed bucket, and the scheduler and bus catch that error to mean "owner is shutting down, skip this invocation" (`src/hassette/bus/invoker.py`, `src/hassette/bus/listeners.py`, `src/hassette/core/scheduler_dispatch.py`, `src/hassette/core/scheduler_service.py`, `src/hassette/scheduler/classes.py`), which infers the owner's state from a bucket exception. No app-framework peer seals: HA swaps in a fresh tracking set per shutdown stage and waits on it, NetDaemon's tracker never checks disposal and its dispose loops while new tasks arrive, AppDaemon snapshots and waits (prior art Q5). Only trio, anyio and `TaskGroup` refuse, for scopes the caller entered on purpose.

**Deciding factor:** teardown code never fails for creating a task, with the fewest mechanisms, matching app-framework peers.

| | A: Accept and track in sealed buckets; owner gives late work one bounded wait | B: Accept, cancel immediately, log a WARNING | C: Keep raising | D: Remove sealing (peer model) |
|---|---|---|---|---|
| Teardown code that awaits a task it created | Completes within the bound | Gets `CancelledError` | Gets `TaskBucketSealedError` | Completes or is cancelled by the stage's loop, within the bound |
| Where the wait runs | Unnamed: no stage follows the root's children (challenge Finding 3) | n/a | n/a | The existing cancel stage, looping cancel-and-wait until the bucket is empty or the existing timeout ends, so work created during teardown is swept instead of raising into its caller |
| `create_lifecycle_task` sealed-bucket workaround | Removable | Still needed (immediate cancel would cancel child shutdowns) | Needed | Rationale removed; `shutdown_batch` and `gather_all` keep the helper, because child shutdown tasks are created after the parent's bucket stage and must not land in its finished bucket (that would log the WARNING below once per child) |
| Scheduler/bus "owner is stopping" skip | Unchanged if `spawn()` keeps refusing | Same | Same | Every site that catches `TaskBucketSealedError` today checks the bucket's stage-finished flag, which is set at the same point the seal is today (after the owner's shutdown hooks, or in `_force_terminal`), so every site keeps today's timing; `shutdown_event` is not used, because it is set before the hooks and the Bus's own `on_shutdown` cancels listeners, whose guard release must still run. Invocation skips (`bus/invoker.py`, `scheduler_dispatch.py`) and cleanup tails (`Listener.cancel`'s guard release, `SchedulerService.dequeue_job` and `remove_jobs`) skip silently when it is set, without the WARNING. `SchedulerService.submit_job`, and so `Job.submit()`, raises a new `SchedulerStoppedError` when it is set, keeping today's rule that a rejected submission never looks accepted (chosen at the comb over skipping with a WARNING). `spawn()` stops refusing |
| A callback that outlived its stopped app | Silently accepted | Cancelled with a WARNING | Raises | The bucket keeps a non-raising stage-finished flag, set when `_run_task_bucket_shutdown_stage` returns or `_force_terminal` runs. `add()` logs a WARNING for a task arriving while it's set (not during shutdown hooks, so D1's hook tasks don't warn). The restart path cancels those leftovers and clears the flag where `reopen()` is called today. Not chosen: cancelling at once, or never |
| Mechanisms | Seal plus a new wait phase | Seal | Seal | One flag replaces the seal; `seal()`, `is_sealed`, `reopen()`, `TaskBucketSealedError` and the rejected-task path deleted; one new public exception, `SchedulerStoppedError` |
| What peers do | HA, AppDaemon, NetDaemon accept and bound, without sealing | No peer | trio, anyio, `TaskGroup` (caller-entered scopes) | HA, AppDaemon, NetDaemon |

**Recommendation:** D, because sealing is the part no app-framework peer has, and removing it deletes the #1947 cause, the `create_lifecycle_task` workaround and the inferred "owner is stopping" signal together.
**Pick A instead if** sealed-bucket refusal is worth keeping for app buckets. **Pick C instead if** a task created during teardown is a bug worth crashing on.
**Reversibility:** hard (deletes public API: `TaskBucketSealedError`, `is_sealed`)
**Ratified:** Chose removing sealing (D) over accept-and-bound, immediate cancel or raising, to match HA, AppDaemon and NetDaemon and delete the #1947 cause, the `create_lifecycle_task` sealed-bucket workaround and the inferred owner-state signal, accepting a documented break of `TaskBucketSealedError`/`is_sealed`, a looping cancel stage bounded by the existing timeout, an explicit owner-state check at every former sealed-catch site (with `Job.submit()` raising a new `SchedulerStoppedError`), and a WARNING (not a raise) when a stopped owner's bucket receives a task, once its shutdown stage has finished, with such leftovers cancelled when the owner next starts (where `reopen()` runs today; chosen at the comb over cancelling immediately or never). Re-ratified at the sketch challenge (Finding 1, converging Findings 2 and 3). Refined at the ship-time challenge: queued invocations re-check the owner before each start, and leftovers are also cancelled once the owner's children stop (see Build, "Ship-time challenge resolutions").

### D11: What happens to `PROTECT_TASK` and the exception-recorder API?

**Situation:** `PROTECT_TASK` (`src/hassette/context.py`) was meant to keep a test body's own tasks out of bucket accounting; no fixture sets it. `install_exception_recorder`/`uninstall_exception_recorder` are documented (`docs/pages/core-concepts/apps/task-bucket.md`) and used only by the drain to raise `DrainError` (`src/hassette/testing/exceptions.py`, documented in `docs/pages/testing/harness.md`, `docs/pages/testing/concurrency.md` and a snippet). Under D4, `_done` no longer sees exceptions, and under D8 the drain no longer surfaces failures.

**Deciding factor:** no dead or misleading API.

**Recommendation:** delete `PROTECT_TASK`, the recorder API, and `DrainError` (keeping `DrainTimeout`); the migration note points to harness exit (D12) and `Hassette.failure_sink`. Under D4 a test body's own task is never counted unless nobody retrieved its exception, so it needs no marking (no peer marks test tasks, Q10).
**Pick "keep the recorders, fed from the loop handler" instead if** custom harnesses outside this repo depend on them and a single `failure_sink` slot is judged too different.
**Reversibility:** easy
**Ratified:** Chose deleting PROTECT_TASK, the exception-recorder API and DrainError (keeping DrainTimeout) over keeping the recorders, so no dead or misleading API remains, accepting a documented break with a migration note pointing to harness exit and Hassette.failure_sink.

### D12: What does a clean harness exit raise for collected app failures?

**Situation:** with D8-B, `AppTestHarness.__aexit__` stops the harness (whose stop collects garbage before restoring the loop handler; see the Summary's Failure criterion bullet) and reads the app's failures from its sink (failures whose owner has no `App` ancestor excluded, D7). Something has to be raised. Spec 169 ratified `HandlerError(ExceptionGroup)`; its addendum keeps "`pytest.fail()` raised as is" as still sound. When the body itself raised, raising again from `__aexit__` would replace the body's exception.

**Deciding factor:** match the peer harnesses' shape, without hiding the other failures.

| | A: Always a strict `ExceptionGroup` subclass, one member per failure | B: The bare exception when there's one failure, a group when several | C: The first failure only | D: The first failure (a non-`Exception` failure preferred, else first to reach the sink), with each other failure attached as a note |
|---|---|---|---|---|
| `pytest.raises(OriginalError)` matches | No: needs `pytest.RaisesGroup` | For one failure only (type depends on count) | Yes | Yes |
| Other failures visible in the traceback | Yes | Yes | No: only in captured logs (the channel logs every failure, D5) | Yes, as notes; also in captured logs |
| Stable type for tests | Yes | No | Yes | Yes |
| Reported problems | None found | None found | pytest #8355 ("only one exception is seen" in fixture teardown), fixed by moving to groups (#10226); no complaints found for HA's `hass` fixture or Textual's `run_test` | Addresses #8355's complaint without a group |
| What peers do | stdlib `TaskGroup`, trio (not app-harness peers) | No peer found | HA (`hass` fixture, #33312), Textual, Dramatiq, AppDaemon test libs | First-failure peers plus the primacy rule's note format |

Under every option: when the body raised, its exception propagates with each collected failure attached as a note (spec 169's primacy rule), so nothing is replaced. A failure that isn't an `Exception` (e.g. `pytest.fail()`'s `Failed`) is raised as is, in preference to any `Exception` failure; otherwise "first" means first to reach the sink.

**Recommendation:** D, because it keeps the peer harnesses' shape and plain `pytest.raises`, and the notes answer the one reported problem with first-only.
**Pick A instead if** tests need to assert on every failure programmatically. **Pick C instead if** notes add noise and the captured log is enough.
**Reversibility:** easy
**Ratified:** Chose raising the first collected app failure as is, with each other failure attached as a note, over a group, a count-dependent type or first-only, to keep the HA/Textual shape and plain pytest.raises while answering pytest #8355's hidden-failure complaint, accepting that later failures are notes rather than catchable exceptions. Which failure is raised (chosen at the comb over plain arrival order): a non-`Exception` failure such as `pytest.fail()`'s `Failed` when there is one, otherwise the first to reach the sink; all others become notes.

## Assumed

- Python 3.12 is the floor, so `asyncio.Task.get_context()` exists and `asyncio.wait_for` with a positive timeout creates no inner task. Evidence: PR #4651; probe in that PR's description.
- A loop exception handler receives the task as `context["future"]` and the original exception as `context["exception"]`, and fires 0–2 loop turns after the task ends when nothing else references it. Evidence: `design/research/2026-12-05-task-ownership-failure-map/probe-unhandled-exceptions.md`.
- Each resource's bucket is cancelled (today also sealed; D10 removes the seal) in `_run_task_bucket_shutdown_stage`, after the resource's shutdown hooks and before `cleanup()` and its children. Evidence: `src/hassette/resources/base.py`.
- Handlers and jobs already run in the app's Bus and Scheduler buckets. Evidence: `src/hassette/bus/invoker.py` (`bus:mode_invocation` spawn), `src/hassette/core/scheduler_dispatch.py` (`scheduler:mode_invocation` spawn).
- In production `App.parent` is `None` (the App is the root of its own tree); in the harness it's the harness's `Hassette`. Attributing a bucket to its app walks owners up to the first `App`, never past it. Evidence: `src/hassette/core/app_factory.py`, `src/hassette/testing/app_harness.py`.
- `report_service_failure` must stay synchronous and never await, and route escalation (fatal latch, `request_shutdown`) before any logging. Evidence: spec 134 D8, `src/hassette/core/service_failure.py`.
- The logging pipeline's queue handler resolves `exc_info` in `prepare()` before records cross the queue. Evidence: `src/hassette/logging_.py` (`prepare`).
- Spec 169's `HandlerError(ExceptionGroup)` is superseded by D12. Its "error handlers still run while the original fails the test" holds for #1329 and is not built here. `pytest.fail()` raised as is and the primacy rule are built here (D12). Evidence: `design/specs/169-harness-failure-surfacing/design.md` addendum.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**

- The channel lives in `src/hassette/core/failure_report.py`, with `Hassette.report_failure` delegating to it, the same shape as `report_service_failure`: it keeps the core coordinator thin.
- A `CancelledError` reaching `handle_failed` is logged at WARNING and not reported: whoever cancelled owns that outcome.
- A handler or job that times out stays on the rate-limited timeout WARNING and is not reported, but an error handler that times out is reported: a callback timeout is an expected runtime condition, while an error handler that hangs is a bug in user code.
- DI and `HassetteError` failures now log with their full traceback, one format for every reported failure. The app-tier traceback trimming in `ExecutionResult.error_traceback` telemetry is unchanged.
- The routing decisions `service_failure` used to log separately are now notes on its one ERROR.
- The harness reads failures after two loop turns plus `gc.collect()`, which covers the probe's 0–2 turn window for unreferenced tasks.
- The invoker skips every execution mode once its owner has stopped, not only the modes that spawn.
- `DrainFailure` stays as `DrainTimeout`'s base: the base still names the category drain callers catch.
- `app_lifecycle_start_stop.py`'s app_key-level error logs stay: they aren't in the map's swallow-site table, and they report on the app as a whole, not a single failure.
- D9's stop summary is a separate ERROR without a traceback; each hook's failure carries its own traceback through the channel.
- Routing notes are added after telemetry is recorded, so the stored `error_message` is the callback's own message.
- `ExecutionModeGuard.drain_next` keeps its `LOGGER.exception`: `execution_mode.py` is hassette-agnostic, and the failure there is a framework spawn failure, not app code.
- `job_owner_bucket` (command executor) and `SchedulerDispatchMixin.job_bucket` stay separate: their fallback chains differ.
- `make_bus_service` test fixtures set the bucket's `shutdown_stage_finished=False`, so a mock bucket doesn't read as stopped.
- A shutdown hook that times out (`ShutdownHookTimedOutError`) is reported as the owner's failure, so a harness test whose app hook times out fails at exit (`tests/integration/test_parallel_mode_shutdown.py`). Under D6 a hook timeout is a hook failure.
- Ship-time challenge resolutions (each chosen by the user at the challenge):
  - **Error handlers after the owner stops (Finding 2):** an error handler for a failure whose owner's shutdown stage has finished is not spawned (DEBUG line); the failure itself is still reported. One helper, `spawn_error_handler` in `src/hassette/core/command_executor.py`, serves the executor's handler/job paths and the bus and scheduler predicate-failure paths.
  - **Queued invocations after the owner stops (Finding 3):** `run_through_guard` takes an `owner_running` callable and checks it each time the guard is about to start the invocation, not only when the trigger arrives. A queued invocation still waiting when its owner stops never starts and its dispatch returns; an invocation skipped before its first start returns the new `Outcome.OWNER_STOPPED`. The check sits in the factory `run_through_guard` builds (raising `InvocationSkipped`, which `drain_next` drops quietly) rather than in the guard's constructor, so each dropped factory resolves its own completion bridge and no dispatch task parks. This supersedes D10's "keeps today's timing" for queued invocations.
  - **Late tasks in a stopped bucket (Finding 4):** `_run_post_hook_shutdown_stage` cancels whatever is left in the resource's bucket once its children have stopped. Apps are recreated rather than restarted, so D10's "cancelled when the owner next starts" never applied to them; a task arriving after this sweep still waits for the next start.
  - **De-duplication scope (Finding 6):** the reported-mark on an exception is a weak reference to the reporting `Hassette`, so a reused exception object is reported once per instance (once per test harness) instead of once per process. Restructuring lifecycle reporting so each path has one reporter (dropping the mark) is a follow-up issue.
  - **Held framework tasks (Finding 7):** `report_when_done(task, owner)` in `failure_report.py` reports a held task's failure when it ends. Used for `AppBootstrapCoordinator`'s and `StateProxy`'s bootstrap tasks and the listener-miss flush loop. Not used where an awaiter re-raises the exception to a reporter (`StateProxy`'s sync task) or the task drops its own reference before it can fail (the sync retry task, duration timers, debounce), since reporting from the callback would pre-empt the awaiter's report and drop its note.
  - **Loop handler note (Finding 8):** the unretrieved-task report carries a note naming the task and that nobody retrieved its exception.
  - **Overlapping harnesses (Finding 11):** a harness restores the loop's task factory and exception handler only if they are still the ones it installed.
  - **Docs (Findings 5, 13, 14):** expected-failure testing (wrap in `pytest.raises`, check `harness.app_failures()`), "Writing a sink", and migration tables in `task-bucket.md` and `harness.md`.

## Addendum

### 2026-12-05: late arrivals are cancelled at admission

D10's late arrivals no longer run. `TaskBucket.add()` keeps its WARNING and now calls `task.cancel()` on a task arriving after `shutdown_stage_finished`, so the body never starts (the task factory isn't eager). This is the option D10 marked "Not chosen: cancelling at once".

Why: PR review found a restart-safety regression. A late task spawned during child shutdown was cancelled without being awaited and left out of the merged `ShutdownOutcome`, so a stop could be restart-safe while the task still ran; one arriving after that could run cleanup alongside the next initializer, since cancellation is cooperative. D10's reason against immediate cancel no longer held, because `create_lifecycle_task` keeps child shutdowns out of the parent's bucket.

Narrowed (2026-12-05, later): only a task admitted by its own context (`spawn()` or `CURRENT_BUCKET` naming the bucket) is cancelled. A task the task factory admits to the root bucket as the no-context fallback (`add(fallback=True)`) still warns and runs. Restart safety matters only for buckets that restart, and the root never restarts in-process (one Hassette per process), while library tasks created at exit (uvicorn, anyio, aiohttp, or a `create_task` inside `wait_for_ready` during a late app init) would otherwise get an unasked-for `CancelledError`.

Deleted: the post-children leftover sweep in `_run_post_hook_shutdown_stage` and the `cancel_all_sync()` in `TaskBucket.reset_for_restart`, which now only clears the flag. The "Late tasks in a stopped bucket (Finding 4)" resolution above is superseded accordingly.

### 2026-12-05: a task's owner is recorded at admission

The loop exception handler no longer reconstructs a task's owner from `task.get_context()` alone. `TaskBucket.add()` records the admitting bucket on the task as a plain attribute, and `owning_bucket` reads it first, falling back to the context only for a task no bucket admitted. A plain attribute, because a weak entry is already gone when the handler runs for a task collected through a reference cycle (the harness's `gc.collect()` path).

Why: PR review found that `asyncio.create_task(coro, context=contextvars.Context())` from an app was tracked in the app's bucket but its unretrieved failure was attributed to the root, so `AppTestHarness` dropped it. KI-005 (lifecycle tasks) and tasks started from foreign threads are unchanged.

### 2026-12-05: the harness no longer runs `gc.collect()` at exit

The failure-criterion bullet's "In the harness, `gc.collect()` runs after every child has stopped" is withdrawn. So is the same claim in D8 (Situation and Ratified), D12's Situation and the Verification line "two loop turns plus `gc.collect()`". Harness exit keeps the two `sleep(0)` turns that let finished tasks' done-callbacks release them, then reads the failures. A failed task held in a reference cycle is not raised at exit, the same known limitation as a task something still references.

Why: CI on 3.12 timed out two `test_app_harness_concurrency.py` tests. A full collection blocks the event loop for time proportional to the whole process heap; late in a large suite that is long enough that one harness's collection starves another harness sharing the loop, whose 0.5s `cleanup()` timeout fires and is raised as an app failure. With ~3M objects of heap ballast the branch failed 4/5 of those tests every run; main passed. It also charged every harness exit in a user's suite a full collection. Peers don't collect per test: Home Assistant's `hass` fixture and anyio's test runner rely on refcounting, HA collects per module with `gc.freeze()` after finding per-test collection too slow (home-assistant/core#84681, #143944), and pytest's unraisable plugin collects once per session (pytest-dev/pytest#14441). All of them accept that cycle-held failures are reported late or only logged.

The "a task's owner is recorded at admission" addendum above still holds; its parenthetical about the harness's `gc.collect()` path now describes production's automatic collections only.
