# Feasibility: one production failure-report seam instead of five per-surface mechanisms

Scope: spec 169 ledger (`design/specs/169-harness-failure-surfacing/design.md`), read-only investigation of the worktree at `/home/jessica/source/hassette/.claude/worktrees/1328-1329-1340`. The only thing executed was a 6-line AsyncMock probe (noted where used); the test suite was not run.

## Verdict

**Feasible, and smaller than mechanisms 2–4. It also closes coverage gaps the ledger doesn't name.** The seam would be one synchronous, never-awaiting `Hassette.report_failure(source, exc, kind)`. Its production body is a no-op, and each site keeps its own log line. `HarnessHassette` overrides it to collect.

It fits an existing precedent closely: `Hassette.report_service_failure()` is already a synchronous seam that `HarnessHassette` replaces. Its docstring says so: "the seam harnesses replace" (`src/hassette/core/core.py:517-519`, `src/hassette/testing/_harness_resources.py:51-52`).

- **Mechanism 1 (handlers/jobs).** Not removed. The stub executor still has to catch, because the real `CommandExecutor` never runs under the harness. The stub reports into the same seam, so there is one collector instead of a harness-private one.
- **Mechanism 2 (lifetime recorder on `app.task_bucket`).** Replaced by one call in `TaskBucket._done`. This also widens coverage from `app.task_bucket` to every bucket in the app's subtree (Bus, Scheduler).
- **Mechanism 3 (predicate refactor into a new executor method).** Replaced by one call in each `_record_predicate_failure`, scheduler and bus, and `CommandExecutor` doesn't change. The bus side is a gap the ledger misses.
- **Mechanism 4 (`ShutdownOutcome.errors` through ~6 producers).** Replaced by one call in `run_hooks()`'s continue-on-error branch. `ShutdownOutcome` and spec 141 stay untouched. D9's summary raise still covers causes that carry no exception.
- **Mechanism 5 (await the startup joiner).** Unchanged. Init failures propagate, so the seam must not report them.

**Biggest risk:** the no-duplicates guarantee rests on a convention ("report only where production stops the exception propagating"). Nothing structural enforces it. A re-raise chain in which one task awaits another (`run_parallel`, or user tasks awaiting user tasks) delivers the same exception object to `_done` twice. The collector needs identity dedup, and the codebase already has a precedent for that (`_last_error_logged`). A secondary point to flag up front: the production body is a no-op, so this is test-motivated production code. It is justified because it fixes the shipped `AppTestHarness`, and `report_service_failure` and `install_exception_recorder` are precedents.

---

## 1. Inventory: where production observes a failure raised by user code

"Harness?" says whether the site executes under `AppTestHarness`. "Absorbs?" says whether the exception stops there (S = swallowed) or keeps propagating (R = re-raised). That column is the dedup key in §3.

| # | Site | User code covered | Exc in hand | Today | Absorbs? | Harness? |
|---|---|---|---|---|---|---|
| 1 | `CommandExecutor._execute` `except Exception: pass` after `track_execution` populated `result.exc` (`core/command_executor.py:347-355`), then `log_error` (`:473-483` handler, `:521-529` job) and error-handler spawn (`:489-506`, `:533-550`) | listeners, jobs, sync handlers (via adapter), DI failures | yes, `result.exc` (`utils/execution.py:41-43, 140-141`) | ERROR log, ERROR/TIMED_OUT `ExecutionRecord` enqueued, error handler spawned in executor bucket | S | **No.** Bus/Scheduler get `make_stub_executor` (`testing/_harness.py:532-575`); `hassette._command_executor` is `Mock(spec=CommandExecutor)` (`:583-584`) |
| 2 | `harness_dispatch` (`testing/_harness_support.py:88-113`) | listeners, jobs (harness substitute for #1) | yes | no error handler: **re-raises** into the `bus:/scheduler:mode_invocation` task. With a handler: runs it and swallows the original; handler failure logged at WARNING | R / S | Yes (harness-only) |
| 3 | `CommandExecutor.invoke_error_handler` (`command_executor.py:553-578`) | user error handlers | yes | `_error_handler_failures += 1`, ERROR (`logger.exception`) or WARNING on timeout | S | **No** (AsyncMock; see #6/#7) |
| 4 | `TaskBucket._done` done-callback (`task_bucket/task_bucket.py:167-185`) | `task_bucket.spawn`, `asyncio.create_task` under a bucket context (factory routes to `CURRENT_BUCKET`, `:543-550`), and under the harness, the crashing `mode_invocation` tasks from #2 | yes | ERROR "task X crashed", then each `_exception_recorders` entry (only the drain installs one: `testing/_simulation.py:698-704, 771`) | S (task ends; an awaiter may still retrieve it, see §3) | Yes |
| 5 | `TaskBucket.cancel_all` (`task_bucket.py:481-486`) | same tasks, during shutdown | yes | WARNING "errored during shutdown" (the same exception already went through #4's `_done`) | S (duplicate of #4) | Yes |
| 6 | `SchedulerDispatchMixin.dispatch_and_log` predicate `except` (`core/scheduler_dispatch.py:268-276`), then `_record_predicate_failure` (`:319-370`) | job predicates | yes | ERROR (`logger.exception`), ERROR record via `_executor.enqueue_record`, error handler spawned as `_executor.invoke_error_handler(...)` | S | Yes, but under the stub executor `enqueue_record` is a `MagicMock` and `invoke_error_handler` an `AsyncMock`, so **the user's error handler never runs** (probe: `AsyncMock(spec=CommandExecutor).invoke_error_handler(h, ctx)` leaves `h` uncalled) |
| 7 | `BusService._match_listeners` predicate `except` (`core/bus_service.py:432-440`), then `record_predicate_failure_safely` (`:553-562`) and `_record_predicate_failure` (`:564-626`); also duration-hold `evaluate_predicate` (`bus/duration_hold.py:105-115`, wired via `partial(self.record_predicate_failure_safely, is_synthetic=True)` at `bus_service.py:123`) | bus predicates/conditions, hold predicates, `immediate=True` predicates | yes | ERROR, ERROR record, error handler spawned via `_executor.invoke_error_handler` | S | Yes, with the same AsyncMock problem: **the error handler never runs, and nothing surfaces. Not covered by the ledger** (D3 names job predicates only) |
| 8 | `dispatch_and_log` trigger `except` (`scheduler_dispatch.py:178-194`) | custom `TriggerProtocol.next_run_time` | not bound (`except Exception:`), but available | ERROR, job → `COMPLETED/TRIGGER_ERROR` | S | Yes. **Not covered by the ledger** |
| 9 | `run_hooks(continue_on_error=False)` init branch (`resources/operations.py:125-131`) | `on_initialize`/`before_`/`after_initialize`, `AppSync.*_sync` via `run_in_thread` (`app/app.py:346-380`) | yes | `handle_failed(..., log_level=DEBUG for apps)` (`init_failure_log_level`, `lifecycle.py:296-307`), **re-raise** | R | Yes. The exception reaches the `start()` joiner, whose observer logs ERROR (`lifecycle.py:179-187, 468-510`) |
| 10 | `run_hooks(continue_on_error=True)` shutdown branch (`operations.py:119-124`) | `before_/on_/after_shutdown` (+ `_sync`), including `ShutdownHookTimedOutError` from `run_bounded_hook` (`:135-161`) | yes, every one, collected into `handled` | ERROR line, `handle_failed` (first failure only; later ones hit the "already in failed state" early return, `lifecycle.py:326-328`), returned to `_shutdown_body`, then `shutdown_hook_outcome` keeps only `type(...).__name__` (`operations.py:164-177`) | S | Yes (callers: `base.py:650-659`, `service.py:145-146, 166-169`) |
| 11 | `_run_post_hook_shutdown_stage` `cleanup()` / `_on_children_stopped()` (`resources/base.py:505-515, 531-536`) | none for apps: `App.cleanup` is `@final` and only closes the store (`app.py:316-330`) | yes | ERROR, FAILED outcome with reason | S | Yes (framework code) |
| 12 | Shutdown body / coordinator raised (`lifecycle.py:668-673, 690-698`); `shutdown_batch` child raised (`operations.py:214-221`) | none (framework) | yes | ERROR, INCOMPLETE outcome | S (the coordinator re-raises at `:698`) | Yes (framework) |
| 13 | `Service._serve_wrapper` (`resources/service.py:176-222`) | an **app-owned `Service.serve()`** (allowed with `required = False`, per `.claude/rules/resource-lifecycle.md`) | yes | `report_service_failure` first, then `handle_failed` | S | Yes, but `HarnessHassette.report_service_failure` is a no-op (`_harness_resources.py:51-52`). **Not covered by the ledger** |
| 14 | `make_async_adapter._sync_fn` (`task_bucket.py:342-350`) | sync handlers/jobs on the thread pool | yes | ERROR, **re-raise** (the executor then logs again: double ERROR in production today) | R | Yes |
| 15 | `TaskBucket.run_sync` (`task_bucket.py:389-396`) | sync code calling async APIs | yes | ERROR, re-raise to the caller | R | Yes |
| 16 | `DurationHoldManager.immediate_fire_task` outer `except` (`duration_hold.py:165-172`) | dispatch failures of an immediate fire (predicate raises are already #7) | yes | WARNING | S | Yes (under the stub in `parallel` mode, a handler exception can land here via `run_parallel` re-raise, `execution_mode.py:374-393`) |
| 17 | `BusService.serve` loop `except` (`bus_service.py:720-722`) | none expected (dispatch catch-all) | yes | ERROR | S | Yes |
| 18 | `handle_failed` (`lifecycle.py:310-362`) | n/a. A state transition called by #9, #10 and others | yes | logs at the given level, sets `_last_error_logged` | n/a (a transition, not an owner) | Yes |
| 19 | `post_to_loop` callbacks (`task_bucket.py:319-321`), untracked `PROTECT_TASK` tasks (`:552-557`) | user callbacks posted from threads | only via the loop's exception handler | asyncio default handler (no hassette handler is installed; no `set_exception_handler` anywhere under `src/`) | n/a | Yes, invisible today |

## 2. Under the harness: what executes, and should it use the real executor?

**What executes.** #2, #4–#13 and #14–#18 run. #1 and #3 don't: the harness builds `AsyncMock(spec=CommandExecutor)` stubs (`_harness.py:644-663`) whose `execute` side-effect is `harness_dispatch`. So for handlers and jobs the report has to come from the stub. The stub is harness code, so it can call `hassette.report_failure(...)` (or append to the collector) directly. The predicate paths (#6, #7) run in real `SchedulerService`/`BusService` code but call into the stub executor. The record goes to a `MagicMock` and the error handler to an `AsyncMock` that never invokes it. Under the seam design, the fix for D4 parity is to give the stub's `invoke_error_handler` a real side effect: run the handler and report its failure. That covers bus and scheduler predicate error handlers in one place, with no production refactor of `_record_predicate_failure`.

**What the stub skips, and why.** The docstring at `_harness_support.py:94-97` says: "The harness does NOT test timeout enforcement, task spawn isolation, or failure counter — those are covered by integration tests via real CommandExecutor." The stub dates from the commit that introduced `CommandExecutor` (3ee529c9, #329), which replaced the harness's direct `listener.invoke` with a mock executor so the harness wouldn't need the database. No design doc gives a further rationale: grepping `design/` for `harness_dispatch`/`_stub_execute` finds only spec 025's open question and spec 059's rename note. Concretely, the stub skips:
- the deadline (`track_execution(timeout=cmd.effective_timeout)`, `command_executor.py:348`)
- tier-aware traceback suppression
- execution-context/structlog binding (`:423-459`)
- records (`enqueue_record`)
- the spawned, rate-unlimited error handler (it runs inline instead, so the drain covers it)
- the failure counters
- the thread-leak check

**Would the real executor be viable or simpler?** It's viable, but it isn't simpler, and it changes harness semantics:
- `CommandExecutor.__init__` reads `hassette.database_service`, which raises when unwired (`core/hassette_accessors.py:219-223`), and the harness wires no database. That needs a harness subclass, or a fake DB, with `register_listener`/`register_job` stubbed to counters (the bus and scheduler need real ids back), `enqueue_record` as a no-op (otherwise the write queue fills and the capacity WARNING fires, `core/execution_pipeline.py:89-101`), and `serve()` never started.
- Error handlers would move to `self.task_bucket.spawn(...)` on the executor (`:502, :546`). The drain only watches `app.task_bucket` and bus dispatch, so D4's "assert the error handler's side effects inside `pytest.raises`" would race unless the drain also waits on the executor's bucket.
- Handler timeouts would start being enforced (600 s defaults, `config/models.py:349, 586`), so TIMED_OUT becomes a reportable kind too.
- The payoff would be that the seam call sits in production `_execute`, so handler failures flow through production's own catch.

That is a fidelity-vs-determinism decision in its own right. Recommendation: keep the stub, have it report through the seam, and leave real-executor-in-harness out of this spec.

## 3. Double reporting: one decision-owning site per failure kind

**Rule: report only where production stops the exception propagating ("absorbs" = S in §1). Never report where it is re-raised.** The rule follows the codebase's existing ownership language: "A failure from STARTING belongs to the attempt's caller" (`.claude/rules/resource-lifecycle.md`), and `handle_failed`'s docstring defers to "a strictly outer, decision-owning layer" (`lifecycle.py:317-324`). Per failure kind:

| Failure kind | Production owner (report here) | Harness owner | Non-owners (never report) |
|---|---|---|---|
| Handler / job raised | #1 `_execute` | #2 stub (must swallow, not re-raise, so the `mode_invocation` task doesn't crash and #4 never sees it) | #14 `_sync_fn`, #16, #17 |
| Error handler raised | #3 `invoke_error_handler` | stub (`harness_dispatch` + stub `invoke_error_handler`) | none |
| Spawned task crashed | #4 `TaskBucket._done` | same | #5 `cancel_all` (same exception, already through `_done`) |
| Bus/job predicate raised | #7 / #6 `_record_predicate_failure` (one call each; #7 covers duration-hold through the `partial`) | same | none |
| Custom trigger raised | #8 | same | none |
| Shutdown hook raised / timed out | #10 `run_hooks` continue-on-error branch (sees every exception; `handle_failed` sees only the first) | same | #18 `handle_failed`, #12 outcome merges |
| App-owned service serve failed | #13 `report_service_failure` (already a seam) | `HarnessHassette.report_service_failure`: collect instead of no-op | `handle_failed` |
| Init hook raised | none. It propagates to the joiner (R) | D6 awaits the joiner | #9, #18, the lifecycle observers |

**Residual duplicates, and why identity dedup closes them.** `_done` fires per task, and one exception object can end several tasks:
- `run_parallel` re-raises the inner task's exception into the outer one (`execution_mode.py:392-393`). Under the stub this happens in `parallel` mode, but only if the stub keeps re-raising.
- A user task that awaits another user task.
- A duration timer whose `on_fire` re-raises "so task_bucket error handling/telemetry sees it" (`bus/duration_timer.py:175-181`).

The drain's `seen_tasks` guard (`_simulation.py:696-702`) dedups by task, so today it would record such an exception twice. Dedup the collector by exception identity (`any(e is exc for e in seen)`) instead. That is the same idiom `_last_error_logged` uses to give each failure one ERROR traceback "however many tasks re-raise it" (`lifecycle.py:481-504`).

**Windows, which replace D3's single read point.** Tag every report with a `kind`:
- After the final quiescence wait (D3), the harness takes and clears everything, and handler/job/predicate/task/error-handler kinds become `HandlerError`.
- After `app.shutdown()` it takes only shutdown-hook (and service) kinds into the teardown group. Other kinds arriving during teardown are dropped, which preserves D3's choice that teardown-caused handler failures stay in the logs.

Exceptionless non-`DONE` causes (forced terminal, cancelled body, `cleanup()` timeout) still go through D9's summary raise from `result`/`reason`. `ShutdownHookTimedOutError` arrives as a real exception through #10, so a TIMED_OUT outcome from a hook gets a traceback too.

## 4. Seam shape

**A method on `Hassette`:** `report_failure(source: Resource, exc: BaseException, kind: FailureKind) -> None`. Synchronous and never raising, under the same contract `report_service_failure` documents ("The report never awaits", `.claude/rules/resource-lifecycle.md`; `service.py:178-180`).
- **Reachability.** Every site already holds `.hassette`: resources, `TaskBucket` (a Resource), and the dispatch mixins (`scheduler_dispatch.py:36`).
- **Lifetime.** "One live `Hassette()` per process" makes the instance the natural process-wide owner, with no new global state.
- **Override point.** `HarnessHassette` already overrides two methods for the harness (`_harness_resources.py:18-52`). `AppTestHarness` builds a fresh `HassetteHarness` per use (`app_harness.py:290-301`), so there is no cross-test leakage. A module-scoped standalone `HassetteHarness` collects without raising, as D2 already accepted.
- **Filtering.** `HarnessHassette` collects everything. `AppTestHarness` keeps reports whose `source` is the app or has the app on its `parent` chain. That walk is the one `owner_log_identity` already does (`base.py:238-248`; the app's `parent` is set to the harness root in `app_harness.py:341`). TaskBucket reports pass `self.parent`, the bucket's owner (`task_bucket.py:573-574`). The filter keeps framework-service task crashes (StateProxy, BusService buckets) from failing user tests. Bus and Scheduler hook failures inside the app's subtree still count, which agrees with D9 failing on the app's merged outcome.

**Why the production body should be a no-op rather than "keep today's log/record".** Each site logs through its own resource logger. Logger names nest by parent (`base.py:166-177`), and each logger carries the owning app's identity and an app/framework author (`base.py:174-177, 179-186, 228-248`; App's `lifecycle_logger` is deliberately framework-authored). Moving the log calls into one `Hassette` method would collapse that attribution. Records also differ per site (handler vs job vs predicate fields). So keep logs and records where they are, and make the seam a pure notification.

**Alternatives rejected:**
- *Loop exception handler, the literal HA pattern.* Hassette retrieves every tracked task's exception in `_done` (`task_bucket.py:168-169`), so almost nothing reaches a loop handler. It would only catch #19, and could be added as an optional extra backstop in `HassetteHarness.start/stop`, which already swaps the loop's task factory (`_harness.py:382, 525`).
- *ContextVar.* Done callbacks run in the context copied when the callback was added, which is fragile across `create_lifecycle_task` (it bypasses bucket attribution). It also adds hidden global state, which D2 rejected as option C.
- *A hook on an existing service.* No single service is reachable from every site. `CommandExecutor` is the obvious candidate, but it's mocked under the harness.
- *Keep the per-bucket `install_exception_recorder`.* It is already a seam, but it is per-bucket. Covering Bus and Scheduler buckets would mean installing on each one. The pre-v1 choice is between deleting it (documented publicly in `docs/pages/core-concepts/apps/task-bucket.md:123` and pinned in `tests/unit/test_framework_injection_points.py:443-465`) and keeping it alongside. Deleting it is cleaner; it has no other `src/` caller.

## 5. Verdict detail

**Replaces:**
- Mechanism 2: one line in `_done`. The lifetime-recorder plumbing and `seen_tasks` go away.
- Mechanism 3: one line in each `_record_predicate_failure`, plus a stub `invoke_error_handler` side effect. No `record_job_failure` executor method and no `CommandExecutor` change.
- Mechanism 4: one line in `run_hooks`. No `ShutdownOutcome.errors` field, no `merge_outcomes` identity dedup, no `compare=False`/`repr=False` field, none of the memory retention D10-A accepted, and spec 141 D2 untouched.
- Mechanism 1 is folded in: the stub reports into the same collector, so D2's list becomes the override's list.

**Newly covered:**
- bus and hold predicates (#7)
- predicate error handlers actually running under the harness (#6/#7)
- custom trigger failures (#8)
- app-owned service failures (#13)
- user tasks in the app's Bus/Scheduler buckets

**Can't cover:**
- init failures (by design: D6 owns them)
- exceptionless shutdown causes (D9 summary)
- `post_to_loop` callbacks and untracked `PROTECT_TASK` tasks (loop-handler territory)
- failures that framework code handles anywhere outside a report site

**Production files touched:**
- `src/hassette/core/core.py`: the method and a `FailureKind` enum, or put the enum beside the `ShutdownOutcome` types.
- `src/hassette/task_bucket/task_bucket.py`: the `_done` call; optionally delete the recorder API.
- `src/hassette/core/scheduler_dispatch.py`: predicate and trigger sites.
- `src/hassette/core/bus_service.py`: `_record_predicate_failure`.
- `src/hassette/resources/operations.py`: the `run_hooks` shutdown branch.
- Optional, for symmetry and any future real-executor harness: `src/hassette/core/command_executor.py` (`_execute` error path, `invoke_error_handler`).

Harness side: `_harness_resources.py` (override, plus collecting in `report_service_failure`), `_harness.py` (stub reports; stub `invoke_error_handler`), `_harness_support.py`, `app_harness.py`, `_simulation.py`. Test support: `tests/support/mock_hassette.py:127` and `tests/support/web_mocks.py:106` need a `report_failure` no-op beside the existing `report_service_failure` one, or sealed mocks raise `AttributeError` inside done callbacks.

**Risks, in order:**
1. The "absorb-only" reporting convention isn't enforced. Mitigate with identity dedup and a test per kind that asserts exactly one report.
2. Test-motivated production code with a no-op body. Flag it, citing the `report_service_failure` precedent.
3. A new `report_failure` call in `_done` runs for every crash in every process. It must stay allocation-light and never raise. Model it on `report_service_failure` and test it.

**Ledger impact:**
- D3's "Coverage beyond `harness_dispatch`" row and the `CommandExecutor` refactor are replaced.
- D10 becomes moot: pick B's production footprint (none on the outcome) with A's user result (original exception).
- D2's ratified home moves from `HassetteHarness` to the `HarnessHassette` override that `HassetteHarness` exposes. Same rationale, since the list sits beside its writer, but it needs re-ratifying.
- D7/D8 unchanged.

## `HandlerError`: ExceptionGroup subclass or plain `ExceptionGroup` with notes?

Keep the thin subclass (D1-A/D11-A). The deciding fact is that user handlers can raise `ExceptionGroup`s themselves, for example from an `asyncio.TaskGroup` inside a handler. With a plain wrapper, `pytest.raises(ExceptionGroup)` or `except ExceptionGroup` can't tell "the harness aggregated handler failures" from "my handler raised a group". D8's teardown group is also a plain `ExceptionGroup`, and it nests the handler group, so the only clean way to pick the handler failures out of a teardown group is `.subgroup(lambda e: isinstance(e, HandlerError))`, which needs the type. D11's `except (HandlerError, DrainTimeout)` needs it as well.

The subclass costs only what Finding 8 lists: the stock `(message, exceptions)` constructor, a `derive()` override so `split()`/`subgroup()` keep the type, and a pickle round-trip test for xdist. Stock `BaseExceptionGroup.__reduce__` rebuilds through that constructor, and `__notes__` lives in the instance `__dict__`, so this should hold, but the test pins it. Don't add attributes: Finding 10's single pinned `handler: <name>` note per member carries the identity.

Don't subclass `BaseExceptionGroup` to admit `pytest.fail()`/`Skipped` members. A `BaseExceptionGroup` subclass doesn't auto-narrow to `Exception`, so `HandlerError` would escape `except Exception`. D1's Finding 2 rule stands: re-raise the first non-`Exception` directly, with the others as notes. The seam doesn't change any of this. The `kind` tag only decides which window a report lands in, not the exception shape.
