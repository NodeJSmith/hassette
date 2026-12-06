# Design: One Reporter per Lifecycle Failure Path

**Date:** 2026-12-05
**Status:** built
**Mode:** sketch
**Issues:** #4660
**Prior art:** design/research/2026-12-05-lifecycle-failure-single-reporter/prior-art.md

## Summary

`deliver_failure` (`src/hassette/core/failure_report.py`) marks each exception it reports (`_REPORTED_ATTR`) and drops any later report of the same object. The mark exists because a single lifecycle failure reaches several reporters:

- **Init attempt:** a raising `on_initialize` is reported by `run_hooks` → `handle_failed` (`src/hassette/resources/operations.py`), by `report_when_done` on the init coordinator task and on each `start()` joiner (`src/hassette/resources/lifecycle.py`), and by the `except` in `AppLifecycleInstances.initialize_instance` (`src/hassette/core/app_lifecycle_instances.py`). When a child's `initialize()` fails inside its parent's `_initialize_body`, the parent's coordinator receives the same exception.
- **Serve:** `Service._serve_wrapper` (`src/hassette/resources/service.py`) calls `report_service_failure`, then `handle_failed`/`handle_crash`, and both of those report again.
- **Shutdown:** `report_when_done` on the shutdown body task and the coordinator's `except` both report a raising body. The coordinator's outer `except` reports, re-raises, and its task's `report_when_done` reports again. `shutdown_batch` (`operations.py`) and `AppLifecycleInstances.shutdown_instance` report a child's `shutdown()` exception that the child's own coordinator already reported.

The change makes each path have exactly one reporter by construction, as Home Assistant and NetDaemon do (prior-art brief, patterns 1 and 7), and then deletes `_REPORTED_ATTR` and its check. `deliver_failure` then logs and delivers every call. A path that still has two reporters will show up as a duplicate ERROR in tests.

Where each piece lives:

- The init attempt's reporter is the catch around the resource's own steps in `_initialize_body`, in `Resource` (`src/hassette/resources/base.py`) and `Service` (`service.py`) (D1).
- `handle_failed`/`handle_crash` (`lifecycle.py`) only transition status (D2).
- A parent's handling of a child init failure lives in the child loop of `_initialize_body` (D3).
- The rule that callers of `initialize()`/`start()`/`shutdown()` never report what they receive, and that the refusal check reports its own refusal, lives in `coordinate_initialize`/`start()` (D4).
- The startup-timeout report lives in `initialize_instance` (D5).
- Shutdown reporting lives on the body and coordinator tasks' done-callbacks (D6).
- D7's rule is written once, in the `failure_report.py` module docstring, which already describes the channel, and checked by a new question in `src/hassette/resources/REVIEW.md` that replaces "Terminal-State Guard Completeness".

Docs: `docs/pages/core-concepts/apps/task-bucket.md` ("Every absorbed failure is logged once…", "Writing a sink") promises one log and one sink call per failure. That promise still holds, but it now comes from having one reporter per path instead of from the channel. Update only those two paragraphs, and only if their wording claims the channel does the de-duplicating. Also update the in-code statements of the de-dupe contract: `Hassette.report_failure`'s docstring (`core.py`), the `failure_report.py` module docstring and `deliver_failure`, `handle_failed`'s docstring, the `start()` joiner comment and `cancel()` docstring in `lifecycle.py`, and the "Terminal-State Guard Completeness" question in `src/hassette/resources/REVIEW.md`, which names `report_if_terminal`. The changelog line for D2 comes from the PR title and body.

Out of scope: the non-lifecycle report sites (bus, scheduler, command executor, task bucket, DB write queue, duration hold, cleanup stage). Each already reports an exception that it absorbs (Assumed).

## Posture

- **Failure handling:** loud failure. Each failure path logs exactly one ERROR, and no de-dupe safety net is kept. A path left with two reporters shows up as a duplicate ERROR in tests, by design.
- **Compatibility:** internals may break freely (pre-V1, no shims). `await resource.initialize()` and `start()`'s returned task still raise the original exception. The changed `deliver_failure` contract and the change to what `handle_failed` does get a changelog line.
- **Scope:** every path the mark hides today, init, serve and shutdown alike. No new "dependency failed" messaging beyond what a decision adds.
- **Rollout:** ships outright.
- **Hardening:** project defaults. Tests pin exactly one ERROR per path.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: Which site reports a failure inside an init attempt?

**Situation:** Inside `_initialize_body`, a hook failure goes through `run_hooks` → `handle_failed`, which reports it and sets FAILED. `_auto_wait_dependencies` failures go through `handle_failed` too. The body's other steps (`handle_starting`, the child loop, `handle_running`, and spawning `serve()` in `Service`) aren't wrapped, so their only reporter is `report_when_done` on the init coordinator task. That callback also reports every hook failure a second time.

**Deciding factor:** exactly one reporter for every way the body can fail, at the point that decides the resource's FAILED state.

**Options:**
- **A:** One `except Exception` around the resource's own steps in `_initialize_body` (in both `Resource` and `Service`) reports and transitions to FAILED, then re-raises. Those steps are `handle_starting`, the dependency wait, the hooks, and the post-loop `handle_running` / serve spawn, so it takes two catch regions around the child loop. The child loop sits outside the catch, under D3's handling, per D7. `run_hooks` in fail-fast mode stops reporting, and the init task loses its `report_when_done`.
- **B:** `report_when_done` on the init coordinator task is the only reporter. Every body step, including the hooks, re-raises without reporting.
- **C:** Keep `run_hooks`/`handle_failed` reporting hook failures, add separate catches for the other body steps, and drop the init task's `report_when_done`.

| | A | B | C |
|---|---|---|---|
| Reporters per body failure | One catch | One callback | Several catches |
| Report and FAILED transition at the same site | Yes | No | Yes |
| Can tell a child's failure apart (D3) | Yes: the child loop sits outside the catch (D7) | No (needs a mark or a wrapper) | Yes, by structure |
| Sites to keep in step | 2 bodies | 1 callback | Hooks + 4 steps × 2 bodies |
| What peers do | HA `_async_setup_component`, NetDaemon: the code that sets the state catches and logs once | Textual worker runner | No peer |

**Recommendation:** A, because it puts the single report where the FAILED decision is made, the shape every peer setup runner uses. It is also the only option that lets D3 tell a child's failure apart without bringing the mark back.
**Pick B instead if** the parent/child case (D3) is dropped from scope, since B then has the fewest sites. **Pick C instead if** hook failures must be reported before any status event is sent and A's catch can't guarantee that order.
**Reversibility:** easy (internal to two body methods and `run_hooks`)
**Ratified:** Chose A (one catch around the resource's own steps in `_initialize_body`, with the child loop outside it per D7) over the init-task callback and per-step catches, to put the single report where FAILED is decided and keep child failures distinguishable, accepting two body methods to keep in step, and accepting that if the FAILED status event's send raises inside the catch, the original is still reported but the send error replaces it on the way out and is never reported (reversed 2026-12-06; see Addendum).

### D2: Do `handle_failed` and `handle_crash` keep reporting?

**Situation:** `handle_failed` (and `handle_crash`) both report and transition status. `_serve_wrapper` reports through `report_service_failure` first, before any await, which spec 134 D8 requires so the escalation decision happens immediately. It then calls `handle_failed`/`handle_crash`, which report the same exception again. `run_hooks`' continue-on-error mode for shutdown hooks needs `report_if_terminal=True`, because a Service's status is already STOPPED by the time those hooks run.

**Deciding factor:** a status transition that can be called from any site without creating a second report.

**Options:**
- **A:** `handle_failed`/`handle_crash` only transition status and emit events, and never call the failure channel. `handle_failed` keeps its two log-only rules: a `CancelledError` logs a WARNING (and still transitions to FAILED), and a call on an already-terminal resource is skipped with a DEBUG line. Every caller that absorbs a failure reports it explicitly first: the D1 catch, `run_hooks` continue-on-error, and `_serve_wrapper` through `report_service_failure`. `report_if_terminal` is deleted.
- **B:** They keep reporting, and gain a `report=False` keyword for callers that have already reported (`_serve_wrapper`, the D1 catch).

| | A | B |
|---|---|---|
| A new caller can double-report by mistake | No | Yes, if it forgets `report=False` |
| Flags on the transition | None (`report_if_terminal` removed) | `report_if_terminal` + `report` |
| Sites that report explicitly | D1 catch, `run_hooks`, serve wrapper | Fewer |
| Public behaviour change | `handle_failed` stops logging (exported from `hassette.resources`, but undocumented and unused in the user corpus) | None |
| What peers do | HA: the log sits beside the state assignment, not inside a shared transition helper | unknown |

**Recommendation:** A, because a transition that never reports can't create a duplicate, and dropping `report_if_terminal` removes a flag rather than adding one.
**Pick B instead if** `handle_failed` is meant as user-facing API for custom resources that rely on it logging.
**Reversibility:** easy
**Ratified:** Chose A (transition-only `handle_failed`/`handle_crash`) over a `report=False` opt-out, so no caller can double-report by forgetting a flag and `report_if_terminal` goes away, accepting that `handle_failed` stops reporting for any outside caller. Its cancellation WARNING and terminal-status DEBUG skip stay as log-only behavior, and every caller reports before calling it, so a late teardown error is still an ERROR.

### D3: When a child's `initialize()` fails inside its parent's init body, what does the parent report?

**Situation:** `Resource._initialize_body` and `Service._initialize_body` `await child.initialize()` for each child that isn't STARTING or RUNNING. A child that fails reports its own failure in its own body (D1), then re-raises into the parent's body. Today the parent's coordinator reports the same object again (the mark drops it), and the parent's status stays STARTING because nothing marks it FAILED.

**Deciding factor:** the root cause is reported once, and the parent's own failure is still visible without repeating the child's traceback.

**Options:**
- **A:** The child loop, which sits outside D1's catch (D7), catches the child's exception, logs one WARNING on the parent's logger naming the child that failed, with no traceback and nothing sent to the sink, transitions the parent to FAILED, and re-raises.
- **B:** Same as A, but the parent logs only at DEBUG.
- **C:** The parent reports the exception through the channel as its own failure: two ERRORs, and two sink entries (owner child, owner parent).

| | A | B | C |
|---|---|---|---|
| ERRORs per child failure | 1 | 1 | 2 |
| Sink entries (harness raises) | 1 (child) | 1 (child) | 2 |
| Parent's failure visible at default level | Yes, one line | No | Yes, with the traceback repeated |
| Parent ends FAILED | Yes | Yes | Yes |
| What peers do | HA `_async_process_dependencies` logs one line naming the failed dependencies; AppDaemon logs one "prevented apps" line | No peer hides it | No peer repeats the traceback |

**Recommendation:** A, because it matches HA and AppDaemon (the child logs its traceback once, and the parent gets one line naming the child) and keeps the posture's one ERROR per failure.
**Pick B instead if** parent-with-children init failures are only framework-internal and a WARNING would be noise. **Pick C instead if** the harness should count a parent's failed init as a separate failure from its child's.
**Reversibility:** easy
**Ratified:** Chose A (parent logs one WARNING naming the child, no traceback, no sink entry, then FAILED) over a DEBUG line or a second channel report, to report the root cause once while keeping the parent's failure visible, accepting one extra WARNING line per child failure.

### D4: What do callers of `initialize()`, `start()` and `shutdown()` report, and who reports an admission refusal?

**Situation:** The exceptions that leave `initialize()` come from the attempt (reported inside it under D1), from a shielded shutdown coordinator (reported on the shutdown side under D6), or from the admission check. That check raises `RestartRefusedError` in `coordinate_initialize`, and synchronously from `start()`, before any attempt exists. Today the `start()` joiner's `report_when_done`, the cross-thread `_run_on_loop_thread`, `initialize_instance`'s `except` and `Hassette._start_wave`'s `logger.exception` all report what they receive. A refusal has no other reporter, so a fire-and-forget `start()` relies on the joiner's callback. (`LifecycleReentryError` is raised only from inside a resource's own lifecycle task, so the enclosing attempt's catch reports it.)

**Deciding factor:** one rule a caller can follow without checking exception types.

**Options:**
- **A:** The admission check reports `RestartRefusedError` itself, through the failure channel, immediately before raising it, in both `coordinate_initialize` and `start()`. After that, every exception leaving `initialize()`, `start()`, a joiner or `shutdown()` has already been reported, with the `LifecycleReentryError` exception that D7 states, so callers never report what they receive. The joiner's `report_when_done`, `_run_on_loop_thread`'s report and `_start_wave`'s `logger.exception` go away. (`_run_on_loop_thread` wraps both `start` and `cancel`. Neither can raise anything but the already-reported refusal today, so it drops the exception silently. An unexpected bug raised there would reach asyncio's callback handler, which logs it, but not the failure channel.) Joiners keep a done-callback that marks their exception retrieved without reporting it. This is D7's rule applied to front doors: any `raise` added to a front door later reports before raising. `mark_ready` moves out of `initialize_instance`'s `try`, so the catch covers only `initialize()` and its startup deadline. It gets no catch of its own: it is a debug log, attribute writes and `Event.set()`, and can't fail.
- **B:** Refusals stay unreported at their source. The joiner's callback and each caller that absorbs an exception report it only when it's a `RestartRefusedError`.

| | A | B |
|---|---|---|
| Caller rule | Never report | Report if `RestartRefusedError` |
| Places with a type check | 0 | Joiner, `initialize_instance`, `_start_wave`, `_run_on_loop_thread` |
| A caller that handles the refusal still gets an ERROR | Yes | No |
| What peers do | HA: setup logs, then returns; callers never log | No peer filters by type |

**Recommendation:** A, because "anything a lifecycle front door raises is already reported" is one rule with no type checks, which is the HA shape. The cost is an ERROR even when a caller expected and handled the refusal. No caller in `src/` does that today: `_start_wave` fails startup on it, and `initialize_instance` shuts the instance down as a failed init.
**Pick B instead if** a caller is meant to treat `RestartRefusedError` as an expected outcome it can handle quietly.
**Reversibility:** easy
**Ratified:** Chose A (the admission check reports `RestartRefusedError` before raising; callers of lifecycle front doors never report) over type-filtering callers, to give one rule with no type checks, accepting an ERROR even when a caller handles the refusal.

### D5: How does `initialize_instance` report its startup timeout?

**Situation:** `initialize_instance` wraps `await inst.initialize()` in `anyio.fail_after(self.startup_timeout)`. It attaches "timed out while starting" whenever the caught exception is a `TimeoutError`, which also matches a hook that raised `TimeoutError` itself. Under D4, callers don't report what `initialize()` raises, so this site should report only the timeout its own scope caused.

**Deciding factor:** the timeout note goes only on the timeout this scope caused.

**Recommendation:** Report with the note only when the `fail_after` scope's own deadline fired (the scope reports it caught its own cancellation). Any other exception has already been reported (D1, D4) and isn't reported again. The commit `except` that follows is unchanged, since it already reports a failure it absorbs. This is the HA shape: the code that owns the timeout reports it, in the same `try` as the exception branch (brief, pattern 7).
**Pick an `isinstance(exc, TimeoutError)` check instead if** a hook's own `TimeoutError` should also get the "timed out while starting" note. It can't happen under D1: that exception was already reported, so the note would be a second ERROR.
**Reversibility:** easy
**Ratified:** Chose reporting only when the `fail_after` scope's own deadline fired over an `isinstance(TimeoutError)` check, so the timeout note lands only on the timeout this scope caused, accepting that a hook's own `TimeoutError` carries no startup-timeout note, and that a body failure arriving after the startup timeout (before shutdown cancels the attempt, or when it ignores the cancellation) is reported as its own ERROR, so one attempt can produce two.

### D6: Which site reports a shutdown failure?

**Situation:** Shutdown has three sources of duplicates. When the shutdown body raises, the body task's `report_when_done` and the coordinator's `except Exception` around `body_task.result()` both report it. The coordinator's own outer `except` reports, re-raises, and its task's `report_when_done` reports again. Callers that receive a raising `shutdown()`, namely `shutdown_batch` (`operations.py`) and `AppLifecycleInstances.shutdown_instance`, report it a third time. The body task can outlive its coordinator when the operation's owner walks away (`_force_terminal`), so a body failure can arrive after nobody is awaiting it any more.

**Deciding factor:** one reporter per shutdown failure, including a body that fails after its coordinator has walked away.

**Options:**
- **A:** The task done-callbacks are the only reporters. The body task's `report_when_done` reports body failures, and the coordinator task's `report_when_done` reports coordinator failures. The coordinator's `except` branches only build the INCOMPLETE outcome. Callers of `shutdown()` don't report what it raises. `shutdown_instance` still reports failures of its own steps (deadline arithmetic, `walk_away_from_instance`), which aren't the shutdown's exception: it retrieves `task.result()` in its own `try` that settles the instance without reporting, separate from the `try` around the deadline arithmetic and `walk_away_from_instance`, which keeps reporting (D7). `shutdown_batch` drops its `report_failure` on child results.
- **B:** The coordinator's `except` branches are the reporters, since they store the outcome. Both tasks lose `report_when_done`, and callers don't report.

| | A | B |
|---|---|---|
| Reporters per failure | One callback | One except |
| Body failure after walk-away | Reported | Lost (only the loop handler at GC, outside the channel) |
| Matches D4's "front doors raise already-reported" rule | Yes | Yes |
| What peers do | Textual worker runner reports once from the task that ran the work | HA unload: one `except` that logs and stores the state |

**Recommendation:** A, because it is the only option that still reports a body failure after a walk-away, and it keeps the reporter on the task that ran the work. This differs on purpose from D1's catch. Init reports where its FAILED state is decided, inside the body. Shutdown's report stays on the task that ran the work, so a walk-away can't lose it, and one callback line covers three `_shutdown_body` implementations (`Resource`, `Service`, `Hassette`). A catch inside each of those bodies would be the peer shape (Textual, HA), but it means three sites instead of one.
**Pick B instead if** a body failure after a walk-away is accepted as lost, so the report can sit next to where the outcome is stored.
**Reversibility:** easy
**Ratified:** Chose A (body and coordinator task done-callbacks are the only shutdown reporters) over the coordinator's except branches, so a body failure after a walk-away is still reported, accepting that the report is no longer next to where the outcome is stored.

### D7: What rule tells a catch site whether it reports?

**Situation:** With the mark gone, the only way a catch site can know whether an exception was already reported is where the catch sits. The challenge found three sites where the catch covers both kinds: the D1 body catch wraps the child loop, `initialize_instance`'s `try` covers its own `mark_ready` (which can't fail, so it moves out rather than gaining a reporter), and `shutdown_instance`'s one `except` covers both `task.result()` and its own steps. Nothing checks the rule, so a path left with no reporter fails silently. Peers avoid this because their setup code returns state rather than re-raising. Hassette keeps the re-raise (Posture), so the rule has to be stated.

**Deciding factor:** one rule, stated once, that every site follows and that tests check in both directions (a missing report and a duplicate).

**Options:**
- **A:** State one rule and enforce it with per-path tests. *A reporting catch covers only its own resource's work. An exception received from another lifecycle operation is never reported by the receiver: a child's `initialize()`, a `shutdown()` call, any front door's raise.* Each front door's raise site reports before raising. The one exception is `LifecycleReentryError` from `reject_lifecycle_reentry`: it can only be raised from inside the resource's own lifecycle task (a hook calling its own front door), so the enclosing attempt's catch reports it. Catches that cover both kinds are split (D1, D4, D6). The paths are listed: hook failure, dependency wait, child init, post-loop step (`handle_running` / serve spawn), serve failure, shutdown body, shutdown coordinator, walk-away body failure, cross-thread `start()`, restart refusal, startup timeout, and a hook re-entering its own front door (`LifecycleReentryError`). Each one gets a test that pins exactly one ERROR and one sink entry.
- **B:** Decide each mixed catch on its own (child loop, `mark_ready`, `shutdown_instance`, and how lost reports are detected), with no stated rule.

| | A | B |
|---|---|---|
| Rule written for the next site | Yes | No |
| A lost report fails a test | Yes, on listed paths | Only where a test happens to exist |
| New product mechanism | None | None |
| What peers do | One catch where the state is set; observers get state, not an exception | Same |

**Recommendation:** A, because the ledger's central claim ("one reporter by construction") needs the structure to exist at every site, and a written rule plus per-path tests is the cheapest way to keep it true.
**Pick B instead if** the wording of D1, D4 and D6 should stay as first ratified.
**Reversibility:** easy
**Ratified:** Chose A (one stated rule: a reporting catch covers only its own resource's work and never reports what another lifecycle operation raised; mixed catches are split; listed paths are pinned by exactly-one tests) over per-site fixes, so the one-reporter structure exists at every site and a lost report fails a test, accepting that the wording of D1, D4 and D6 is reopened.

## Assumed

- No user code depends on `handle_failed` logging: it is exported from `hassette.resources` but appears in no `docs/`, `examples/` or `~/source/hautomate` file. Evidence: grep over those three locations returned nothing.
- The non-lifecycle report sites already report only exceptions they absorb: `bus_service.py` predicate/dispatch catches, `scheduler_dispatch.py` trigger/predicate catches, `command_executor.py` handler and error-handler catches, the `task_bucket.py` loop exception handler (unretrieved tasks only), `database_write_queue.py`, `bus/duration_hold.py`, and the `base.py` cleanup stage. The `report_when_done` users on held bucket tasks (`state_proxy.py`, `app_bootstrap_coordinator.py`, `listener_miss_recorder.py`) are those tasks' only observers, since teardown drains them with `cancel_and_drain`. Evidence: each catch site reports and then returns or continues without re-raising (read at the cited lines).
- A lifecycle task whose exception nobody retrieves produces asyncio's "exception was never retrieved" log when it's garbage-collected, and `TaskBucket`'s loop handler doesn't cover lifecycle tasks, because `create_lifecycle_task` bypasses bucket ownership. So a task that loses its reporting callback (the init task under D1, joiners under D4) still needs a done-callback that retrieves the exception, the way HA's setup clears the flag on its shared future (brief, pattern 2). Evidence: `create_lifecycle_task` docstring (`lifecycle.py`); CPython `futures.py` `__log_traceback`.
- `_wait_for_wave` doesn't report: `Hassette._start_wave` reads the attempts' errors from it only to build the fatal reason. (`_start_wave`'s separate `logger.exception` around `start(member)` does log; D4 removes it.) Evidence: `core.py` `_start_wave` comment "The attempt's own exception reporter already reported a FAILED wave's traceback".
- The harness sink (`src/hassette/testing/_harness_support.py`, `Hassette.failure_sink`) gets every `deliver_failure` call, so a leftover duplicate reporter shows up in harness tests as two collected failures. Evidence: `failure_report.py` calls the sink after logging, with no other filtering.

## Build

- [x] Implementation and tests committed
- [x] Docs: none needed on the docs site. `task-bucket.md`'s "logged once" and "receives each failure once" still hold and never claimed the channel de-duplicates. In-code statements, `REVIEW.md` and `.claude/rules/resource-lifecycle.md` updated.
- [x] Ship-time challenge

**Calls made during the build:**
- Shared helpers in `lifecycle.py`: `fail_attempt()` (report, then `handle_failed()`) is D1's catch body in both `_initialize_body` methods; `refuse_restart()` builds and reports D4's refusal for both admission checks; `mark_exception_retrieved()` is the retrieve-only done-callback on the init task and `start()` joiners. One definition each instead of four or two copies.
- D3's child loop is one `initialize_children()` in `operations.py`, shared by `Resource` and `Service`: the two bodies already said "keep child propagation in sync", and the loop now carries the WARNING and FAILED transition.
- `handle_starting()` sits inside D1's first catch, as D1's option text lists it among the resource's own steps.
- `run_hooks()` fail-fast mode no longer calls `handle_failed()` at all (not only stops reporting): D1's catch reports first and then transitions, so the transition belongs there too, and a hook failure no longer reaches FAILED before it is reported.
- `_run_on_loop_thread` catches only `RestartRefusedError` and logs it at DEBUG: the ledger's "drops silently" plus "anything else reaches asyncio's callback handler" needs that one type caught, or the already-reported refusal would get a second log from asyncio.
- `_start_wave`'s fatal reason now names the exception (`describe_exception`), since its `logger.exception` is gone and the reason is the only place an unexpected `start()` bug would show.
- `shutdown_batch()` lost its `resource` parameter: D6 removed its only use.
- `tests/unit/resources/lifecycle/test_init_failure_logging.py` was folded into the new `test_single_reporter.py`, which pins every D7 path; its de-dupe DEBUG assertions no longer describe the code.
- `AppTestHarness._safe_app_shutdown`'s WARNING with traceback stays: it is test-harness teardown logging, not a failure-channel report, and it never reaches the sink.

## Addendum

- **2026-12-06, D1 send-error acceptance reversed (ship-time challenge, Finding 1).** D1 accepted that a raising FAILED send replaces the reported original on the way out. The challenge found the same shape, never decided, in `initialize_children`, and a fourth site (`run_hooks`) suppressing it instead, with the init task's retrieve-only callback dropping any replacement without a trace. Resolved once in the transition: `handle_failed()`/`handle_crash()` send through `send_failure_status()`, which reports a raising send as its own failure and returns, so the caller's original always propagates and `run_hooks` no longer needs `suppress(Exception)`. Prior art: `design/research/2026-12-06-failure-transition-send-errors/prior-art.md` (peers mostly leave the state-set unguarded, but there the secondary error still surfaces; HA guards at the broadcast primitive, not per site).
- **2026-12-06, re-raise model replaced by spec 172.** PR #4674's review ledger found 16 findings over 5 rounds converging on this ledger's positional rule (catch placement decides who reports an exception received from another lifecycle operation): a hook awaiting another resource's `initialize()` and an `initialize()` spawned into a TaskBucket both re-reported, because user code can await a front door from anywhere. `design/specs/172-lifecycle-failure-boundary-type/design.md` replaces the Posture's "`await resource.initialize()` still raises the original exception" and D7's rule for front-door re-raises: a reported failure that keeps travelling is a `ResourceFailedError` carrying the original, and the channel logs that type as one WARNING. It also moves the shutdown coordinator's report from its done-callback (D6) into its `except`. Catch placement still decides who reports a resource's own work.
