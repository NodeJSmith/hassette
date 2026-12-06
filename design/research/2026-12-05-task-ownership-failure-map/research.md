---
proposal: "Map hassette's current task-ownership and failure-reporting structure on main as groundwork for #4648: who owns each task, where user and child failures are swallowed, and how shutdown outcomes relate to failures that are only logged."
date: 2026-12-05
status: Draft
flexibility: Exploring
motivation: "PR #4636 bolted a Hassette.report_failure seam onto ~10 swallow sites so AppTestHarness could fail tests on app failures; every review round converged on two production flaws (ownership inferred from a ContextVar at creation time; failures leaving through scattered side channels). Decide whether the core needs reworking first, and how big that is."
constraints: "Pre-v1: clean breaks, no compat shims. Framework whose real callers live in other repos; in-repo usage measures blast radius, not demand."
non-goals: "Designing the fix. Changing the AppTestHarness API."
depth: normal
---

# Research Brief: Task Ownership and Failure Reporting on main (groundwork for #4648)

**Initiated by**: a structural map of task ownership and failure swallowing on main, to feed a prior-art comparison and then a build- vs milestone-altitude sketch for #4648.

## Bottom line

- **Ownership is decided in one place and inherited everywhere else.** Only three production lines ever set `CURRENT_BUCKET`, all in `task_bucket.py` (`spawn()`'s two `create_task` paths and the dead `create_task_on_loop`). Every other task gets its bucket by copying the creating task's context. So "which bucket" means "which `spawn()` started the chain this code runs in". For user code that answer is right for handlers and jobs (the app's own `Bus`/`Scheduler` bucket) and wrong for lifecycle hooks, error handlers and predicate error handlers.
- **#4648's diagnosis is accurate for the harness, but production is worse and different.** Under `AppTestHarness`, a raw `asyncio.create_task()` in `on_initialize` lands in the global bucket. A probe confirmed this, and confirmed that the test body's own tasks land there too. In production the same task lands in **`AppHandler`'s bucket** at startup, because apps are initialized from `AppHandler.serve()`. That bucket is cancelled *before* the app's `on_shutdown` runs at process exit, and never cancelled on a runtime app stop or reload. Hooks at process exit land in the sealed global bucket (#1947).
- **The task-failure criterion is "finished with an exception", not "nobody handled it".** `TaskBucket._done` calls `.exception()` and logs ERROR "task X crashed" for every such task. That includes inner tasks whose exception an awaiter retrieved and handled. A probe confirmed it: `await asyncio.gather(boom(), return_exceptions=True)` in a handler logs `[g.Bus.TaskBucket] task boom crashed` at ERROR while the handler receives the exception normally. The 3.11 `wait_for` CI failure in #4636 is the same defect. It is a production false-positive ERROR today, independent of the harness. Calling `.exception()` also marks every exception retrieved, which silences asyncio's own never-retrieved report. No loop exception handler is installed anywhere in `src/`.
- **Failures leave through about 25 sites with 5 kinds of record**: log lines, `ExecutionRecord` rows, `ShutdownOutcome` fields, status transitions and events, and the fatal-reason latch. The exception object survives somewhere retrievable at only four kinds of site: error-handler contexts, the `AppRegistry` FAILED entry for init failures, the propagated init exception, and the `Task` object itself. `ShutdownOutcome` is a restart-safety record, not a failure record. It keeps one type name, and its main reader, `AppLifecycleService.shutdown_instance`, reports a FAILED-but-restart-safe stop as a **success** (STOPPED, `outcomes.succeeded`).
- **The 2026-05-01 "no fundamental redesign" conclusion holds for tracking, cancellation and shutdown staging. It never examined attribution or the failure criterion, and the map undercuts it on both.** Half its premise (ServiceWatcher supervision) no longer exists: #3524 removed it. Its two recommendations (a set instead of a WeakSet, `max_tasks`) are done.
- **Size signal.** Fixing ownership *at the user-code entry points*, while keeping the factory, touches about 8 entry sites in about 6 modules. Replacing inference with stated owner scopes touches about 8 core modules, 29 `spawn()` sites in 20 files, about 50 implicit task-creating calls in 26 framework files, the harness (5 modules), about 90 test files and 22 docs pages. A single failure channel that replaces per-site logging touches about 25 sites in about 13 production modules (PR #4636 added calls at 10 sites in 7 files without removing anything).

## Context

### What prompted this

PR #4636 (closed unmerged; branch `1328-1329-1340`) made `AppTestHarness` fail tests on app failures through a production `Hassette.report_failure(source, exc, kind)` seam called at 10 production sites (verified with `git grep` on the branch: `task_bucket.py`, `bus_service.py`, `scheduler_dispatch.py` ×2, `base.py` ×2, `lifecycle.py` ×2, `operations.py` ×2). The harness read the reports in windows by kind. Each review round landed on the same two flaws (#4648):

1. The harness's owner filter guessed wrong and was removed, so a test's own 3.11 `wait_for` task counted as an app failure.
2. Reports kept arriving after a read window closed.

The user wants to know whether the core needs reworking first.

### Current state: task ownership

**Mechanism** (`src/hassette/task_bucket/task_bucket.py`, `src/hassette/context.py`):

- `make_task_factory(global_bucket)` (`task_bucket.py:515-570`) is installed on the loop by `Hassette.run_forever()` (`core/core.py:334-337`) and by `HassetteHarness.start()` (`testing/_harness.py:376-382`, which swaps in a fresh `TaskBucket` as `hassette.task_bucket` first). Both restore the previous factory on exit (`core.py:711-715`, `_harness.py:524-525`).
- For each new task, the factory adds it to `ctx.CURRENT_BUCKET.get()` if that is set. Otherwise it skips tracking if `PROTECT_TASK` is set, and otherwise adds the task to the global bucket (`:550-568`).
- `TaskBucket.add()` on a sealed bucket cancels the task and **raises `TaskBucketSealedError` into whoever called `create_task()`** (`:155-163`). That is the #1947 symptom.
- `asyncio.Task(...)` copies the creating context. So a task created under `use_task_bucket(X)` carries `CURRENT_BUCKET=X` for its whole life, and every task it creates (raw `create_task`, `gather` on coroutines, `wait_for` on 3.11, anyio `start_soon`, httpx's happy-eyeballs connect) joins X.

**Every place that sets or resets `CURRENT_BUCKET`** (Direct: grep of `src/` and `tests/`):

| Site | Sets to | Resets |
|---|---|---|
| `task_bucket.py:288` `_create_spawned_task` (unbounded) | `self` | on `with` exit, right after `create_task` returns |
| `task_bucket.py:292` `_create_spawned_task` (`max_tasks` set) | `self` | same |
| `task_bucket.py:419` `create_task_on_loop` | `self` | same. No callers (#4238) |
| `tests/integration/test_task_bucket.py:129` | `PROTECT_TASK` only | test-local |

Ownership also moves through four channels that never touch the variable: inheritance by child tasks; `create_lifecycle_task` (`resources/lifecycle.py:445-462`), which bypasses the factory but still copies the creator's context, so its children inherit the creator's bucket; `SyncExecutor` context propagation into worker threads (`run_in_thread`, then `run_sync` → `run_coroutine_threadsafe` from that thread); and `call_soon_threadsafe` callbacks.

**`PROTECT_TASK` is dead in production.** Its docstring (`context.py:17-35`) says the intended caller is "a pytest fixture" that protects the test body's task. No fixture in `src/` or `tests/` sets it; only its own regression test does. It came in with fb54e4858 (#1723). It is the existing hook for "the test body's own tasks", and nothing uses it.

**Bucket hierarchy and lifecycle.** Every `Resource` gets its own `TaskBucket` from `_create_task_bucket(hassette, owner)` (`task_bucket.py:573-577`, `resources/base.py:150-164`), parented to its owner but not listed in `children`. `TaskBucket` is itself a `Resource` whose own lifecycle never runs (#3114). Every bucket is sealed and cancelled in its owner's `_run_task_bucket_shutdown_stage` (`base.py:456-484`), and **that stage runs after the owner's shutdown hooks and before `cleanup()` and the owner's children**. A bucket is reopened only by an accepted re-init (`lifecycle.py:538-546`).

Who owns what, on main (Supported by code trace; the harness rows are Direct, from a probe):

```mermaid
graph TD
  H["Hassette root<br/>task_bucket = GLOBAL fallback<br/>sealed+cancelled in root post-hook stage,<br/>BEFORE stop/foundation stages (#1947)<br/>harness: fresh bucket, never sealed or cancelled"]
  H --> G1["GLOBAL holds: tasks created with no bucket in context:<br/>run_forever context (wait_for_wave helpers, service_utils.py:231-343),<br/>crashed-event sends (service_failure.py:76),<br/>app on_shutdown raw tasks at process exit (rejected: sealed),<br/>HARNESS: test body tasks + app on_initialize/on_shutdown raw tasks"]
  H --> S["Each Service: own bucket<br/>holds service:serve:X (service.py:139)<br/>+ everything serve() creates by inheritance"]
  S --> BS["BusService bucket: bus:dispatch_listener, immediate_fire,<br/>duration timers, bus:predicate_error_handler (USER code),<br/>mark_listener_cancelled, listener_miss_flush"]
  S --> SS["SchedulerService bucket: dispatch_scheduled_job (job predicates run here),<br/>manual_trigger, scheduler:predicate_error_handler (USER code)"]
  S --> CE["CommandExecutor bucket: executor:bus_error_handler /<br/>scheduler_error_handler (USER error handlers)<br/>+ any task they create"]
  S --> AH["AppHandler bucket: serve() runs bootstrap_apps<br/>PROD: app on_initialize raw tasks at startup land HERE<br/>cancelled before apps' on_shutdown at exit<br/>(app_handler.py:134-143)"]
  AH --> ALS["AppLifecycleService → App instances<br/>(production: App.parent is None; harness: App.parent = harness root)"]
  ALS --> A["App bucket: only self.task_bucket.spawn(...)<br/>and what those tasks create"]
  A --> AB["App.Bus bucket: bus:mode_invocation / parallel_invocation<br/>(handler body runs here), debounce, release_guard,<br/>handler's raw create_task/gather/wait_for/httpx"]
  A --> AS["App.Scheduler bucket: scheduler:mode_invocation (job body)<br/>+ job's raw tasks"]
  A --> AO["Api, StateManager, Integration: own buckets, mostly idle"]
```

**Where user code runs, and which bucket its implicit tasks join:**

| User code | Runs in | Production bucket | Under `AppTestHarness` |
|---|---|---|---|
| `before_/on_/after_initialize` (and `*_sync` via `run_in_thread`, `app/app.py:346-380`) | `resource:initialize` lifecycle task | **AppHandler's** at bootstrap (inherited from `AppHandler.serve`); the change-event listener's Bus bucket on reload (Inferred) | global (probe) |
| `before_/on_/after_shutdown` | `resource:shutdown_body` lifecycle task | **global, already sealed** at process exit (#1947); the reload listener's Bus bucket on a runtime stop (Inferred) | global (probe), never sealed |
| Bus handler | `bus:mode_invocation` spawned in the app's `Bus` bucket (`bus/invoker.py:229-244`) | app.Bus | app.Bus (probe) |
| Scheduled job | `scheduler:mode_invocation` in the app's `Scheduler` bucket (`scheduler_dispatch.py:402-411`) | app.Scheduler (SchedulerService when `job._scheduler is None`) | same |
| Error handler for a handler or job | spawned in **CommandExecutor's** bucket (`command_executor.py:502, 546`) | CommandExecutor | inline in the stub, so app.Bus or app.Scheduler |
| Predicate error handler | spawned in **BusService/SchedulerService's** bucket (`bus_service.py:623`, `scheduler_dispatch.py:367`) | framework service | never runs: the stub's `invoke_error_handler` is an `AsyncMock` |
| Bus predicate or condition | inline in BusService dispatch, a duration timer, or immediate fire | BusService | same |
| Job predicate, custom `TriggerProtocol` | inline in `scheduler:dispatch_scheduled_job` | SchedulerService | same |
| `self.task_bucket.spawn(...)` | the app bucket | app | app |
| App-owned optional `Service.serve()` | `service:serve:X` in that service's bucket | app subtree | same |

Consequences that bear on #4648 and its related issues:

- `drain_task_bucket` watches only `app.task_bucket` (`testing/_simulation.py:704-760`), but handler bodies and their raw tasks live in `app.bus.task_bucket`. A probe showed a pending raw handler task in app.Bus after the drain returned. That is #1346's gap and one reason #1329's failures were never seen.
- Real user apps create implicit tasks constantly. The hautomate corpus has raw `asyncio.create_task`, `gather` and `wait_for` in handlers (for example `front_door_ai_notify.py:206-208`, `office_button_app.py:70`, `notify.py:266`), and 27 files import httpx or aiohttp, both of which spawn through anyio. Any ownership model has to attribute tasks the user never names. Explicit-only ownership (every task through `spawn()`) can't cover them.
- An owner-chain filter (walk `parent` to the App) works differently in production, where `App.parent` is `None` (`core/app_factory.py:157-162`) and the App is the root of its own tree, and in the harness, where it is `harness.hassette` (`app_harness.py:341-342`).

### Current state: failure swallow sites

Each row is verified on main. "Exc survives" asks whether the exception object is retrievable afterwards by anything other than a log handler. "Guard/order" notes whether the site orders or protects its own reporting.

| # | Site (file:line) | What is caught | What is recorded | Exc survives? | Guard / order |
|---|---|---|---|---|---|
| 1 | `task_bucket.py:167-182` `TaskBucket._done` | any non-cancel exception of a tracked task, **including one an awaiter retrieves and handles** (probe) | ERROR "task X crashed" on the bucket's logger (author framework, owner app identity inherited); then each `_exception_recorders` entry (only the drain installs one, on `app.task_bucket`) | only on the `Task` object (dropped from the bucket's set) and in recorders | each recorder guarded; `.exception()` marks it retrieved, which suppresses asyncio's own report |
| 2 | `task_bucket.py:481-486` `cancel_all` | the exception of a task that ended during the cancel wait | WARNING "errored during shutdown"; the same exception already went through #1 (**double**) | no | – |
| 3 | `task_bucket.py:343-350` `make_async_adapter._sync_fn` | sync handler or job exception | ERROR, then re-raise. #5 logs again (**double ERROR** in production) | propagates | – |
| 4 | `task_bucket.py:391-396` `run_sync` | exception or timeout of a coroutine run from sync code | ERROR, then re-raise | propagates | – |
| 5 | `core/command_executor.py:347-380` `_execute` (log at `:473`/`:521`; error handler spawned at `:502`/`:546`) | handler or job exception, timeout, DI failure (`utils/execution.py:122-137`) | ERROR; `ExecutionRecord` row (type, message, traceback as strings); error handler spawned in CommandExecutor's bucket | `result.exc` → `BusErrorContext`/`SchedulerErrorContext.exception` only | `exception_message(exc)` (`str()`) runs inside `track_execution`'s except branch, unguarded, under an outer `except Exception: pass` (`:354`). **Never runs under the harness** (`_harness.py:532-584` stubs it) |
| 6 | `command_executor.py:553-578` `invoke_error_handler` | user error handler raising or timing out | ERROR or WARNING; `_error_handler_failures += 1` (exposed by `web/routes/telemetry.py:109`) | no | – |
| 7 | `core/scheduler_dispatch.py:268-276` + `_record_predicate_failure` `:319-370` | job predicate raised | ERROR (`logger.exception`); ERROR `ExecutionRecord`; error handler spawned in SchedulerService's bucket | via the error-handler context | log first, then record. **Record step unguarded**: `exception_message(exc)` at `:347` calls `str(exc)`, plus `traceback.format_exception`. If it raises, the dispatch task crashes into #1 and the error handler never runs. The bus side guards the same step |
| 8 | `scheduler_dispatch.py:178-194` | custom `TriggerProtocol.next_run_time` raised | ERROR (exception not bound); job → `COMPLETED`/`TRIGGER_ERROR`, persisted (`persist_schedule_status`, itself guarded `:129-139`) | no | – |
| 9 | `core/bus_service.py:432-440` → `record_predicate_failure_safely` `:544-562` → `_record_predicate_failure` `:564-626` | bus predicate or condition raised | ERROR; ERROR `ExecutionRecord`; error handler spawned in BusService's bucket | via the error-handler context | guarded wrapper |
| 10 | `bus/duration_hold.py:105-115` (wired at `bus_service.py:123`) | hold-time predicate recheck raised | same as #9 | same | guarded |
| 11 | `duration_hold.py:164-172` `immediate_fire_task` | any other immediate-fire failure | WARNING | no | – |
| 12 | `bus_service.py:720-722` `serve` loop | dispatch catch-all | ERROR | no | – |
| 13 | `resources/operations.py:125-131` `run_hooks` init branch | init hook raised | `handle_failed` (DEBUG for apps, ERROR otherwise) under `suppress`, then **re-raise** → joiner observer, then `AppLifecycleService.initialize_instance` ERROR (`app_lifecycle_instances.py:128-142`) → `AppRegistry` FAILED entry + `lifecycle_events` row (`exception_type` only) | `AppRegistry` entry keeps `error` (`app_registry.py:182-188`); the propagated exception | `handle_failed` computes `str(exception)` eagerly (`lifecycle.py:352`) inside `suppress`, so a raising `__str__` silently skips the FAILED transition |
| 14 | `operations.py:119-124` `run_hooks` shutdown branch (+ `run_bounded_hook` `:135-161`) | every shutdown hook raise or timeout | ERROR "Error during shutdown" **plus** `handle_failed` ERROR traceback (first failure only; later ones hit "already failed", `lifecycle.py:326-328`); FAILED status event; returned tuple → `shutdown_hook_outcome` (`:164-177`) keeps the first exception's type name | the tuple dies in `_shutdown_body`; `_last_error_logged` holds the first | same `suppress` |
| 15 | `base.py:497-515` `cleanup()` | raised or timed out | ERROR or WARNING; FAILED outcome (type name) | no | – |
| 16 | `base.py:531-536` `_on_children_stopped` | raised | ERROR; FAILED outcome | no | – |
| 17 | `base.py:540-543` `handle_stop` | raised | ERROR only, **no outcome** | no | – |
| 18 | `operations.py:212-221` `shutdown_batch` | a child's `shutdown()` raised | ERROR; INCOMPLETE + the child's stored outcome | no | – |
| 19 | `lifecycle.py:668-673`, `:687-698` shutdown coordinator | body raised / coordinator raised | ERROR; INCOMPLETE; the coordinator re-raises | re-raised (coordinator case) | – |
| 20 | `lifecycle.py:469-510` `_install_exception_observer` | any lifecycle task (joiner, init coordinator, shutdown coordinator, body) ending in an exception | ERROR, or DEBUG when `exc is _last_error_logged` | `_last_error_logged` | identity dedup that depends on the order observers run |
| 21 | `resources/service.py:176-222` `_serve_wrapper` → `core/service_failure.py:19-80` | `serve()` raised, returned or was cancelled unasked | `report_service_failure` **first**. Required: fatal reason string, `request_shutdown`, CRASHED event. Optional: ERROR, left dead. After shutdown began: ERROR, not escalated. Then ERROR, then `handle_failed` ERROR traceback + FAILED event (**up to three ERROR lines**) | fatal reason string → exit code; events flatten the exception to strings | ordered on purpose (spec 134 D8). `await handle_failed` is unguarded in the `Exception` branch, so a raising `__str__` crashes the serve task into #1 |
| 22 | `core/app_lifecycle_instances.py:128-158` | init failure or timeout; integration commit failure | ERROR; `shutdown_instance(cause)` → registry FAILED | registry `error` | – |
| 23 | `app_lifecycle_instances.py:336-341` `shutdown_instance` | a FAILED (hook or cleanup raised), restart-safe outcome | **reported as success**: INFO "Stopped app", STOPPED, `outcomes.succeeded` | dropped | – |
| 24 | `core/core.py:625-640` `_run_stage` | exit stage past its deadline | ERROR naming unfinished children; INCOMPLETE | no | – |
| 25 | `lifecycle.py:263-272` cross-thread redispatch | `start()`/`stop()` failing after redispatch | ERROR | no | – |
| 26 | `post_to_loop` callbacks, `PROTECT_TASK` tasks, tasks created with no factory installed | anything | asyncio's default handler only (no `set_exception_handler` in `src/`) | no | – |
| H | `testing/_harness_support.py:88-113` `harness_dispatch` (harness only) | handler or job with an error handler | runs the handler inline and swallows the original; handler failure WARNING. Without one it re-raises into the `mode_invocation` task → #1 | no | – |

The seam-feasibility table on the branch (`design/specs/169-harness-failure-surfacing/seam-feasibility.md`, §1) still matches main row for row: its line numbers are within a few lines, and the "Harness?" column holds. It is missing #17, #23 and #24, and it predates the gather probe. That probe shows #1 over-counts, so the branch's "report only where production absorbs" rule would have reported exceptions nobody absorbed.

### Current state: shutdown reporting (question 3)

- **`ShutdownOutcome` is a restart-safety record.** Its fields are a ranked `result`, `still_running` names and one `reason` string (`resources/shutdown_outcome.py:46-76`). It never carries an exception; hook and cleanup reasons hold `type(exc).__name__`. Its readers branch on `result` and `is_restart_safe`:
  - `AppLifecycleService.shutdown_instance`: STOPPED vs FAILED/needs-restart
  - `shutdown_batch`'s merge
  - `coordinate_initialize`: `RestartRefusedError`
  - per-request `ActionOutcomes`
- **The other readers discard it:**
  - `run_forever` drops the root's outcome; the exit code comes from the fatal reason only (`core.py:501-503`).
  - `shutdown_all` at exit: "each stop gets its own, which nothing reads" (`app_lifecycle_instances.py:589`).
  - `HassetteHarness.stop()` (`_harness.py:480-483`) and `AppTestHarness._safe_app_shutdown` (`app_harness.py:362-373`) both drop it (#1340).
- **Reaching neither a returned outcome nor any queryable record (logs only):**
  - #1 for every task that isn't a handler or job (user-spawned and raw tasks)
  - #2, #6 (only a counter), #11, #12, #17, #25, #26
  - shutdown hook and cleanup failures of an app at runtime or exit stop: they reach the outcome, but #23 turns a FAILED, restart-safe stop into STOPPED. The `lifecycle_events` row then has no `exception_type`.
  - the second and later hook failures in one `run_hooks` call (only the first type name is kept)
  - optional-service `serve()` failures, apart from an in-memory FAILED status event
- **Spec 141 chose this on purpose for `cleanup()`.** Its ratified note keeps "main's behavior that a slow `cleanup()` alone leaves an app stop STOPPED" (`design/specs/141-shutdown-outcome/design.md:130`). No text addresses a *raising hook* reaching STOPPED (Unknown: searched spec 141 for FAILED/STOPPED wording; found only the cleanup rationale).
- **Double reporting:**
  - #14 logs two ERRORs per hook failure (run_hooks + `handle_failed`) and emits a FAILED event the resource then leaves for STOPPED.
  - #2 repeats #1.
  - #3 repeats #5.
  - #21 logs up to three ERRORs.
  - #20 dedups lifecycle logs by identity, but only across lifecycle observers.
- **Ordering is local to each site.** #21 orders its report first; #9 guards its record; #7 doesn't; #13/#14 suppress the transition. Of the five sites that compute `str(exc)`, only #9 and #10 sit behind a guard that keeps a raising `__str__` from crashing or silently skipping the step (#5, #7, #13/#14, #21; `AppRegistry.set_status` at `app_registry.py:187` is a sixth).

### Key constraints

- Python 3.11 floor: no `Task.get_context()` (3.12), which is why `PROTECT_TASK` reads ambient context at creation (`context.py:20-24`). `wait_for` creates an inner task on 3.11 only.
- Library-created tasks (gather, wait_for, anyio, httpx) can't be routed through `spawn()`, so some form of context-based attribution stays.
- The public surface on `TaskBucket` is documented (`docs/pages/core-concepts/apps/task-bucket.md`): `spawn`, `run_in_thread`, `run_sync`, `make_async_adapter`, `post_to_loop`, `install_exception_recorder`, `run_on_loop_thread`, `create_task_on_loop`. Pre-v1 breaks are allowed, but each needs a changelog and migration note.
- Per-resource loggers carry the owning app's identity and author (`base.py:166-248`). A central sink that logs on behalf of a site would lose that unless it logs through the owner's logger.

## Feasibility Analysis

### What would need to change

| Area | Files affected | Effort | Risk |
|---|---|---|---|
| Owner context at user-code entry points (hooks, error handlers, predicate error handlers, lifecycle-task creation) | `operations.py`, `lifecycle.py`, `command_executor.py`, `bus_service.py`, `scheduler_dispatch.py`, `app/app.py`: about 8 sites | Low–Med | Moves on_initialize raw tasks from AppHandler or global into the app's bucket, so they are now cancelled at app stop. Behavior change, but it fixes a leak |
| Task-failure criterion in `_done` (handled vs unhandled) | `task_bucket.py` (+ a loop exception handler or deferred check) | Med | Unknown whether a deferred "was it retrieved" check can be done without private asyncio state (`_log_traceback`); needs a probe |
| Stated owner scopes replacing inference (TaskBucket → non-Resource scope, #3114) | `task_bucket.py`, `context.py`, `base.py`, `lifecycle.py`, `operations.py`, `service.py`, `core.py`, `app/app.py`; 29 `spawn()` sites in 20 files; about 50 implicit task calls in 26 files to re-check | High | Global fallback semantics change for every framework helper task; #1947-class ordering bugs move rather than vanish |
| One production failure channel replacing per-site log/record | about 25 rows above across about 13 modules; plus `service_failure.py`, `app_lifecycle_instances.py` | Med–High | Log attribution, `ExecutionRecord` shapes and error-handler routing differ per site; consolidating them is a reshape, not a call insertion |
| Harness | `_harness.py`, `app_harness.py`, `_simulation.py`, `_harness_resources.py`, `_harness_support.py` | Med | Stub executor stays either way (see seam-feasibility §2) |
| Tests and docs | up to 90 test files reference task buckets or the factory; 22 docs pages | Med | Mostly mechanical, but `test_framework_injection_points.py` pins the recorder API |

### What already supports this

- Handlers and jobs already run in the app's own Bus and Scheduler buckets (spec 141-era change, `scheduler_dispatch.py:377-378` docstring), so the hardest entry points are already correctly owned.
- `report_service_failure` is a synchronous, never-awaiting, harness-replaceable seam (`core.py:517-519`, `_harness_resources.py:51-52`): a production precedent for a channel shape.
- `_last_error_logged` (`lifecycle.py:469-504`) is an identity-dedup precedent.
- `use_task_bucket` exists and is the obvious one-line fix for `run_hooks` (#1947's own suggestion).
- `PROTECT_TASK` exists as a hook for the test-body-task question, unused.

### What works against this

- `create_lifecycle_task` copies the creator's context, so lifecycle tasks inherit whichever bucket the code that started the app happened to hold. Fixing ownership needs every lifecycle entry to set or clear it.
- The root seals the global bucket before its children stop (`base.py:486-495` ordering, shared by all resources). Any fallback-to-global design reproduces #1947 at exit.
- `_done`'s `.exception()` call is load-bearing for "no unretrieved warnings". Changing the criterion changes what asyncio prints.
- Failure records are heterogeneous: `ExecutionRecord` fields per kind, outcome reasons, registry entries, status events, the fatal latch. A single channel either feeds all of these or becomes another one.

## Options Evaluated

### Option A: Correct the inherited owner at each user-code entry point, plus one production-owned failure sink

**How it works**: Keep `make_task_factory` and context inheritance. Make every place user code starts run under the owning app's bucket context:

- `run_hooks` (fixes #1947; init and shutdown)
- error-handler spawns, into the app's Bus or Scheduler bucket instead of CommandExecutor's
- predicate error-handler spawns
- `create_lifecycle_task`, which sets the target resource's bucket (or clears the variable) instead of inheriting the creator's

With user code always under an app owner, "landed in the global bucket" stops meaning "maybe the app". The global bucket then holds only framework and test-body work, and the harness can ignore it or set `PROTECT_TASK` for the test body as the docstring intended.

Add one synchronous sink owned by `Hassette`, generalizing `report_service_failure`, that absorb sites call with `(owner, exc, kind)`. Production consumes it for logging through the owner's logger, records and counters; the harness subscribes. Fix `_done` to report only unhandled task exceptions.

**Pros**:
- Smallest change that answers #4648's first criterion: the owner is known by construction for user code, with no filter guessing.
- Fixes #1947 and the AppHandler-bucket leak as side effects.
- Moves the harness from reconstructing failures to listening.
- Matches what the codebase already does for handlers and jobs.

**Cons**:
- Ownership is still implicit. A new entry point that forgets to set the context regresses silently, and only a test per entry point catches it.
- Library tasks created *outside* user entry points still need the global fallback.
- The sink only helps if sites stop logging by hand. A sink added beside per-site logs repeats #4636's shape.

**Effort estimate**: Medium. About 8 entry sites in about 6 modules, about 25 absorb sites to route, a `_done` criterion change that needs a probe first, and harness rewiring. Plausibly build altitude if the criterion probe is clean.

**Dependencies**: none new.

### Option B: Stated owner scopes (TaskBucket becomes a scope, not a Resource) with failure reporting owned by the scope

**How it works**: Replace "bucket inferred at creation" with an owner scope object that each Resource holds. This absorbs #3114: the scope is not a Resource but keeps owner identity for logging. `spawn()` states the owner. The ambient context still exists for library tasks, but is only ever set by a scope entering user code, never inherited from lifecycle machinery. Tasks with no scope in context go to an explicit "unowned" sink with a defined policy: warn, track for cleanup, or refuse. Every scope reports failures and lingering tasks to one channel. Absorb sites stop logging themselves; the scope's owner logger writes the line, the channel feeds records and the harness. Shutdown reads lingering tasks from scopes instead of `still_running` strings.

**Pros**:
- Ownership and failure reporting share one structure, so "whose failure is this" and "whose task is this" can't disagree.
- A natural home for #4038's `supervise()` and #1346's "owned work".
- Removes `PROTECT_TASK`, `install_exception_recorder`, `create_task_on_loop` and `run_on_loop_thread` as special cases.

**Cons**:
- Large public-API break on `TaskBucket`.
- Touches every resource's construction and shutdown staging, the root's seal ordering, and every `spawn()` site.
- Risk of moving #1947-class ordering bugs rather than removing them.
- Library-created tasks still rely on ambient context, so "stated" stays partial.
- Several decisions interact (unowned policy, sink shape, seal ordering, outcome shape), which is milestone territory.

**Effort estimate**: Large. About 8 core modules, 29 spawn sites in 20 files, about 50 implicit task calls to re-check, about 25 absorb sites, harness, about 90 test files, 22 docs pages. Milestone altitude.

**Dependencies**: none new. Possibly a loop exception handler for unowned tasks.

### Option C: Do less: fix #1947 and the `_done` criterion only, then rebuild #1329/#1340 harness-side

**How it works**:
- Apply #1947's one-line `use_task_bucket` in `run_hooks`.
- Change `_done` to stop counting handled exceptions.
- Have `AppTestHarness` set `PROTECT_TASK` (or its own bucket) for the test body.
- Leave the failure sites alone. The harness reads the app's buckets (app, Bus, Scheduler) through recorders and reads `ShutdownOutcome` from `app.shutdown()` for #1340, as the 2026-12-04 brief proposed.

**Pros**:
- Smallest diff.
- Fixes two real production defects (#1947 and the false-positive ERROR) on its own merits.
- Unblocks #1329/#1340 quickly.

**Cons**:
- This is close to the shape #4636's reviews rejected. Predicate, trigger and teardown failures still leave only through logs, and the harness still needs per-window reads for teardown-time reports (KI-004).
- Error handlers still run in framework buckets.
- Doesn't meet #4648's acceptance criteria 2 or 3.

**Effort estimate**: Small.

**Dependencies**: none.

## Concerns

- **The false-positive ERROR in #1 is a production bug today.** Any user `gather(..., return_exceptions=True)`, or a 3.11 `wait_for` whose exception the caller handles, logs "task crashed" at ERROR (probe). Any channel that reports from `_done` as written inherits it. Settle the criterion before building a channel on top of it.
- **#23 hides teardown failures from users in production, not just in tests.** A raising `on_shutdown` yields an INFO "Stopped app" and a STOPPED row. Whether that is intended for hooks (rather than only for slow `cleanup()`) is unrecorded.
- **Production and harness disagree on the app's place in the tree** (`App.parent` is `None` vs the harness root). Any owner resolution by parent chain needs to handle both, or the harness should build the tree as production does.
- **`create_lifecycle_task` inheritance is subtle and undocumented as an ownership channel.** Its docstring explains bypassing the factory but not that children inherit the creator's bucket. This is how on_initialize ended up in AppHandler's bucket.
- **Maintenance cost.** Every option that keeps context inheritance needs a per-entry-point test ("a raw task created here lands in the app's bucket"). Without it, the next new entry point regresses silently.

## Open Questions

Prior-art answers to the question-5 list are in `prior-art.md` alongside this brief.

- [ ] Was it intended that a raising shutdown hook leaves an app STOPPED with `outcomes.succeeded` (#23)? Spec 141 records the rationale only for slow `cleanup()`.
- [x] Can "unhandled" be decided for a bucket task without private asyncio state? **Yes** (probe, 3.11.15 and 3.14.5, identical): drop `.exception()` from `_done`, keep the discard callback, and install a loop exception handler; asyncio's "never retrieved" report is correct in all 13 scenarios and arrives 0-2 loop turns after the task ends (later only through a reference cycle, until cyclic GC). The deferred `_log_traceback` check is unreliable. A weak task-to-owner table still resolves the owner at handler time. See `probe-unhandled-exceptions.md`.
- [ ] Should error handlers run in the app's subtree (cancelled by app stop) or stay framework-owned (outlive the app)? Today they are framework-owned, with FIXME #573 on their unbounded spawning.
- [ ] Does any user rely on on_initialize raw tasks surviving a runtime app stop (they do today, in AppHandler's bucket)? This can't be measured in-repo.
- [ ] Reload-path context is Inferred: I traced `handle_change_event` to an `AppHandler` listener but didn't confirm by probe which Bus bucket its `mode_invocation` uses, or that `start_stop` does no spawning in between (grep found only `gather`).
- [ ] #2709 looks already satisfied on main for all four classes it lists: no `hasattr` guards in `mixins.py` or `websocket_service.py`, `TaskBucket.sync_executor` required, `current_execution` set in `CommandExecutor.__init__`. Confirm and close it.

## Related issues (question 4)

| Issue | What it says | Intersection with the map |
|---|---|---|
| #1947 | App `on_shutdown` doing network I/O fails at exit: anyio's connect task falls to the global bucket, which the root sealed before its children stopped | Direct product of inherited ownership (hooks run with no bucket in context at exit) plus seal-before-children ordering. **Fixed** by any option that sets the owner in `run_hooks`. It **constrains** Option B: an "unowned" fallback must not be sealed before children stop |
| #3114 | Stop `TaskBucket` subclassing `Resource` | **Absorbed** by Option B. **Constrained** by the map: the Resource base currently supplies `parent` and the owner-identity logger that attribution depends on, so a replacement must keep owner identity |
| #1346 | Define drain semantics: what work a simulation owns, what "settled" means | The map shows the gap: handler bodies and raw tasks live in `app.bus`/`app.scheduler` buckets and dispatch tasks in BusService's, while drain watches `app.task_bucket`. **Made answerable** by correct ownership ("the app's scope subtree"); the failure channel removes the per-bucket recorder it uses |
| #2709 | Remove `__new__`-bypass guards in lifecycle, WebSocket, TaskBucket, CommandExecutor | Appears **already done** on main (see Open Questions). Orthogonal to ownership; any TaskBucket reshape makes it moot anyway |
| #4038 | Supervised task with restart backoff, testable through the harness | **Constrained** by both: a supervisor needs an owner (cancelled with the app) and a failure channel (each crash and restart reported to the harness). Build it on the reworked owner, not before |
| #4238 | Delete unused `run_on_loop_thread` and `create_task_on_loop` | `create_task_on_loop` is one of the three production `CURRENT_BUCKET` set sites and bypasses admission rules. **Made trivial** by any rework (delete it as part of narrowing where ownership is set) |
| #1329 / #1340 | Blocked by #4648 | #1329 needs the handler path (stub, row H) and predicate error handlers (rows 7/9, the AsyncMock problem). #1340 needs #23's decision and an outcome-or-channel read at exit |

## Recommendation

The map supports a rework, but a narrower one than "redesign TaskBucket". Two production defects sit underneath both #4648 flaws, and both are visible without the harness: user-code entry points that don't set their owner (Supported: code trace plus two probes), and `_done`'s "finished with an exception" criterion (Direct: probe). Fixing those two is what lets a single channel work. Building the channel first would reproduce #4636 with better plumbing.

My read (Inferred) is that Option A is the right altitude unless prior art shows peers attributing implicit tasks in a way that only a scope object supports. Option A's open decisions (entry-point list, `_done` criterion, sink shape, whether sites stop self-logging, #23) look independent enough for one sketch, except the criterion, which needs a probe before anyone ratifies it. Option B is a milestone. Choose it only if the prior-art comparison says owner scopes are what make the unowned-task policy and supervision (#4038) coherent. Option C fixes two real bugs cheaply and is worth doing regardless, but it doesn't meet #4648.

### Suggested next steps

1. Run the prior-art comparison with the questions below (`/mine-prior-art`).
2. Probe the `_done` criterion on 3.11 and 3.14: can "unhandled" be detected without private state, and what does a loop exception handler see once `_done` stops calling `.exception()`?
3. Decide #23 with the user (raising hook → STOPPED/success?), since it shapes what the channel must carry for #1340.
4. Then sketch (`/mine-sketch`) at build altitude for Option A, or at milestone altitude if step 1 points to scopes.
5. Independently, close #2709 if confirmed, and consider landing #1947's one-liner as a bug fix now: it is in every option.

## Questions for the prior-art comparison (question 5)

1. **Implicit tasks in user callbacks.** When user code inside a callback calls raw `asyncio.create_task()`, `gather()` or a library that spawns (httpx/anyio), do peers attribute the task to the user's app or integration, and how?
   - HA: does `config_entries.current_entry`, the ContextVar HA sets during entry setup, attribute tasks, or only `hass.async_create_task`/`entry.async_create_background_task`?
   - AppDaemon and pyscript: anything beyond logging?
2. **Owner context for framework-run user callbacks.** For user code the framework invokes on its own task (error handlers, predicates, conditions, triggers), do peers run it in the user's scope, so the user's teardown cancels it, or the framework's?
3. **Lifecycle hooks.** Do peers set an owner context around setup/teardown hooks? HA's `async_setup_entry`/`async_unload_entry` and Textual's `on_mount`/`on_unmount`: which task and scope do tasks created there belong to, and are they cancelled at unload?
4. **Failure criterion.** Does any peer count a task whose exception an awaiter retrieved as a failure? HA and anyio count only unretrieved ones via the loop handler. How do they handle the 3.11 `wait_for` inner task and `gather(return_exceptions=True)`? Does a peer with a tracking task factory or registry still rely on the loop handler, and how does it avoid retrieving the exception itself?
5. **Work created during teardown.** What happens to work created after the framework stopped accepting it (#1947's shape)? HA: does `hass.state == stopping` reject new tasks, track them, or let them run? Trio: a closed nursery raises. Which do peers choose for user shutdown hooks that do network I/O?
6. **Production failure records.** Do peers keep failures as a queryable record rather than logs (HA's `system_log` keeps recent exceptions with counts and first/last occurrence)? Does the record carry the exception object or strings, and is it the same sink tests read?
7. **Single channel vs per-site logging.** Where a peer has one failure channel (Textual `_handle_exception`, HA `system_log`), do call sites still log on their own, or does the channel log on their behalf through the owner's logger?
8. **Hook failure vs stop success.** Does any peer report an unload or stop as successful when a teardown hook raised but nothing is left running (#23)? HA's `async_unload_entry` returning `False` vs raising, and the resulting entry state.
9. **Unowned tasks.** For peers that give every task an owner (trio, anyio task groups), what do they do with tasks created outside any owner on a 3.11-compatible asyncio backend? Is there a peer pattern for an explicit "unowned" bucket with a policy (warn, track, refuse)?
10. **Test-body tasks.** How do peer harnesses keep the test body's own tasks out of the app's failure accounting? HA's `verify_cleanup` snapshots `asyncio.all_tasks()`; does anything mark the test task explicitly, as `PROTECT_TASK` intended?
