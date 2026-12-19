# Challenge Findings

**Format-version:** 4
**Target:** /home/jessica/source/hassette/.claude/worktrees/4881/design/specs/179-one-step-hassette-build/design.md (re-challenge)
**Critics:** systems-architect, operational-resilience
**Likely-invalid:** 0

Synthesis notes:
- Operational-resilience Finding 1's deadline claim was checked against the code. `_run_stop_stage` passes one shared `self._shutdown_deadline` to every wave (`core.py:594`). `shutdown_batch` tightens each child to that deadline (`operations.py:252-253`). `_run_stage` stops waiting at that same deadline, cancels the stage task and calls `_force_terminal()` on unfinished children (`core.py:628-672`, `:666`). `_force_terminal` runs no shutdown hooks (`base.py:386-400`). In practice the executor never receives an already-expired deadline, because the stage task is cancelled first. Its wave either never starts or is force-terminated. The consequence is the same either way: `serve()` never reaches `flush_queue()` (`command_executor.py:240`). The finding is kept as Finding 10.
- Systems-architect Finding 3 says "every clean shutdown logs late-arrival WARNINGs". That is not verified for production. `exit_after_run` → `cancel_remaining_tasks` waits on existing tasks with `asyncio.wait` (`server.py:~108`), which creates none, so the WARNINGs appear only if something creates a task after `_shutdown_body` returns. The module-harness case (operational-resilience Finding 2) is concrete, so the merged finding (Finding 3) keeps a `routine` likelihood on that path.
- None of the first round's decisions are re-raised. Findings 3, 7, 8 and 9 concern D4 option C and D5, which the first round created. Finding 11 concerns the wording that first-round Finding 11 introduced, and checks whether that fix is complete.

## Finding 1: Findings converge on D4 C's hooks resolving their target from D5's process-global instance slot

**Severity:** MEDIUM
**Type:** Structural
**Design-level:** Yes
**Likelihood:** routine
**Classification:** User-directed
**Raised-by:** Synthesis
**Converges:** Findings 3, 7, 8, 9
**visibility:** presented
**disposition:** applied

**Why-it-matters:** D4 option C makes the loop's task factory and exception handler resolve their owner at call time. They use `CURRENT_BUCKET` first, then whatever root D5's instance slot names. The hooks are installed once per loop and never removed. Both critics, working independently, found that the slot's lifetime differs from the lifetime of the root the hooks should serve:
- The slot outlives the root's shutdown (Finding 3).
- It is restored by save/restore, which assumes stops happen in reverse order of starts (Finding 7).
- After a nested root stops, it points at the outer root (Finding 8).
- The install-once, never-restore half replaces an embedder's task factory for good (Finding 9).

Each finding proposes its own local patch: a stopped-root check in the hooks, compare-and-restore on the slot, documentation of where call-time resolution applies, and chaining the factory. This is the ledger's third design for these hooks: bind at install, then a shared restore, then call-time resolution. Each round found a new seam. Should the mechanism be re-evaluated as a whole rather than patched finding by finding? That could include whether a fallback target is needed at all, or whether the remaining cases are limitations to accept and document.

**When-it-bites:** On every module-scoped harness test that runs a real `hassette.shutdown()` (Finding 3). Any loop that outlives a root carries the hooks. The other members need nesting, non-LIFO stops or an embedder's own factory.

**Evidence:** design.md D4 option C, D4 table rows "Interleaved roots on one loop" and "An embedder's loop after the root stops", D4 Ratified, D5 A; `task_bucket.py:443-469` (`make_task_factory`; the factory ignores any previous factory, and fallback admission happens at `:466-468`); `task_bucket.py:134-161` (`TaskBucket.add` warns on late arrival); `task_bucket.py:479-492` (`owning_bucket`); `core.py:736-737` (the restore being deleted); `tests/support/fixtures.py:33-66` (the module fixture restores the factory before teardown).

**Design-challenge:** The hooks need to know which root is running on this loop. D5's slot answers a different question: which root's globals are in effect. Should the hooks be tied to the slot at all?

**Deciding-factor:** fixing the shared cause once, rather than adding four local patches to a mechanism the user already redesigned once to remove a guard.

**Options:**
- **A** *(recommended)*: Re-evaluate the loop-hook targeting (D4 C on top of D5's slot) before addressing Findings 3, 7, 8 and 9 individually. Open questions: does a task no bucket claims need a root fallback at all? Where should the hooks learn their target: the globals slot, the loop, or the root's own running lifetime? What should a hook do once its target has stopped? Does hassette own the loop's task factory, or share it with what was there before? Is the root-fallback admission worth its cost, given that HA installs no task factory?
- **B**: Keep D4 C as ratified and resolve Findings 3, 7, 8 and 9 individually.

**Criteria:**
| | A | B |
|---|---|---|
| Addresses the shared cause | Yes | No; four separate patches |
| Mechanisms added to the hooks | Decided by the re-evaluation | Up to four (stopped-root check, compare-and-restore, documented boundary, factory chaining) |
| Up-front cost | A short re-evaluation before the build | None |
| Fits the user's "redesign over guard" preference | Yes | No |
| What peers do | HA sets its exception handler once and installs no task factory (D4 Ratified); open to A | Unlike HA |

**Recommendation:** A. Both critics hit the same seam, the slot's lifetime against the root's, from four directions. Three of the four members are rare, but Finding 3 is routine and its fix already touches the mechanism. Patching all four would leave a hooks design held up by guards, which is the shape the user rejected when choosing C.
**Pick-instead-if:** B: you're satisfied that Findings 7, 8 and 9 are acceptable limitations (their recommendations are Accept) and that Finding 3 has a clean local fix, so a re-evaluation would cost more than one fix.

## Finding 2: D5 deletes the ContextVars but never says what `context.py`'s public API becomes

**Severity:** HIGH
**Type:** Gap
**Design-level:** Yes
**Likelihood:** routine
**Classification:** User-directed
**Raised-by:** systems-architect
**visibility:** presented
**disposition:** applied

**Why-it-matters:** `context.py` exports `HASSETTE_INSTANCE`, `HASSETTE_CONFIG`, `HASSETTE_SET_LOCATION`, `set_global_hassette` (which returns a `Token`), `set_global_hassette_config`, `get_hassette`, `get_hassette_config` (which falls back from the config slot to `get_hassette().config`), `use(var, value)` and `use_hassette_config`. D5 says the two vars become plain slots, and the migration notes point at "the `context.py` layer". It never says which names survive, so the build session would design this API mid-PR across 26 files.

Specific gaps:
- `use()` is generic over ContextVars. It still serves `CURRENT_BUCKET` through `use_task_bucket`, but it can't take a slot.
- `use_hassette_config` has 17 uses. They set config before any root exists, for app-config parsing tests.
- `test_sync_facades.py` uses the `Token`/`.reset()` API directly.
- Config gets two sources of truth: the config slot and `instance.config`. `use_hassette_config(other)` while a root is live would now override config for the whole process, so `date_utils` (which reads the instance) and `AppConfig` (which reads the config slot) can see different configs.
- The deleted middleware tests were the only guard that a handler running in an empty Context sees the root. Nothing replaces them with a test that a slot is visible from a fresh Context and from a worker thread.

**When-it-bites:** At build time, as an unplanned API design. After that, on every test that needs config or an instance without a full root.

**Evidence:** `src/hassette/context.py:15-104`; `grep -rn use_hassette_config tests src` (17 hits); 26 files reference the globals' API; config-slot readers are `config/config.py:544` (`HassetteConfig.get_config`), `config/helpers.py:28` (`get_dev_mode`, a `default_factory` on `HassetteConfig.dev_mode` at `config.py:188`) and `app/app_config.py:122` (`hassette_env_files`); `core/startup_tasks.py:12-50` (`run_apps_pre_check(config)` runs before construction); `web/request_context.py:1-25`.

**Design-challenge:** The config slot is kept for one reason: the startup tasks (the app precheck, which parses `AppConfig` and reads env files through the config slot) run before the root exists. The ledger should state that reason, and the precedence between the two sources.

**Deciding-factor:** settling the replacement surface in the ledger before the build, without reordering the ratified `create_core` sequence.

**Options:**
- **A** *(recommended)*: D5 names the surface:
  - Two slots with getters, and one save/restore layer (set config, run the build step, set instance, restore both).
  - A config-only save/restore manager for parsing before a root exists, keeping the `use_hassette_config` name.
  - `set_global_hassette*`, `HASSETTE_SET_LOCATION` and the two vars' use of `use()` are deleted. `use()` stays for `CURRENT_BUCKET`.
  - A stated precedence rule: the config slot when set, else `instance.config`. Inside the layer both are set from the same config, so they agree.
  - A test that a set slot is visible from `Context().run` and from a worker thread.
- **B**: One slot, as HA does. Config is always read from the instance. The startup tasks move after construction, with the instance slot set. Code that reads config before a root exists takes it explicitly, and the 17 `use_hassette_config` test sites need a root or an explicit config.
- **C**: Leave the surface to the build session, recorded under "Calls made during the build".

**Criteria:**
| | A | B | C |
|---|---|---|---|
| API settled before the build | Yes | Yes | No |
| Sources of truth for config | Two, with a stated rule | One | Undecided |
| Changes the ratified `create_core` order | No | Yes (startup tasks after construction) | No |
| Precheck's app imports before `validate_registries` (as today) | Yes | No | Yes |
| Test churn | Low (manager kept) | 17 sites rewritten | Unknown |
| What peers do | Departs from HA's single `hass` slot | HA: one slot, config hangs off `hass` | n/a |

**Recommendation:** A. The build-altitude ledger has to name the surface, and A does so without reopening step order. The departure from HA is deliberate: HA has no window where config exists before the root, and hassette's precheck imports user apps in that window today. Moving the precheck after `validate_registries` would change what gets validated, and nobody has checked that.
**Pick-instead-if:** B: you confirm the app precheck can run after construction without app-registered types missing `validate_registries`, and you'd rather remove the second source of truth than state a rule for it. C: never at this altitude. The ledger claims build altitude, so the surface belongs in it.

## Finding 3: After a root stops, the call-time hooks keep routing new tasks and failures into it

**Severity:** MEDIUM
**Type:** Fragility
**Design-level:** No
**Likelihood:** routine
**Classification:** User-directed
**Raised-by:** systems-architect, operational-resilience
**visibility:** presented
**disposition:** skipped

**Why-it-matters:** Today `_shutdown_body` restores the previous factory and handler at the end of shutdown, so tasks created afterwards are plain. Under D4 C the hooks stay, and the instance slot still names the stopped root until the globals layer exits. For the harness that happens at `stop()`; for `create_core` it happens after `exit_after_run`. Until then:
- Every new task with no `CURRENT_BUCKET` goes through `global_bucket.add(task, fallback=True)`, which logs "arrived after its owner stopped" and tracks the task in a dead bucket.
- The exception handler reports pytest's own unretrieved task failures to the stopped root's `report_failure` and sink.
- `_start_module_harness` exists because of this case. A test that runs a real `hassette.shutdown()` leaves pytest-asyncio's teardown Task routed into the stopped bucket. The fixture reads `harness._previous_task_factory`, which D4 C deletes, and D4's table has no row for "the slot names a root whose shutdown has finished".

Related changes:
- A leaked task whose context names a stopped bucket is now cancelled before its first step. Today the factory is gone by then and the task runs untracked.
- With nested roots, a context-free task from the outer root is admitted to the inner root's bucket.
- "Installs the hooks if they aren't there yet" has no stated detection mechanism. The handler's chained `previous` is captured once and never refreshed.

**When-it-bites:** Every module-harness test whose run includes a real shutdown. That produces WARNING noise and can fail tests that assert no late arrivals or an empty sink. In production, only if something creates a task after `_shutdown_body` returns, which has not been verified.

**Evidence:** `tests/support/fixtures.py:33-66` (docstring and `:62`); `task_bucket.py:134-161`, `:443-469`, `:495-530`; `core.py:712-737`; `tests/support/task_buckets.py:41-61` (`stopped_fallback_task_factory` models today's arrangement during exit); `server.py:229-237`.

**Design-challenge:** Production wants late WARNINGs during shutdown, which is what `stopped_fallback_task_factory` models. Nobody wants them after shutdown ends. Which lifetime should the hooks' fallback target follow: the globals' or the running root's?

**Deciding-factor:** the hooks' target follows the root's running lifetime, as today's restore does, without the hooks inspecting another component's state.

**Options:**
- **A**: The hooks treat a slot root whose shutdown stage has finished as no target. Tasks created after that are plain, and failures go to the previous handler.
- **B**: Keep the stopped root as the target. Late tasks keep warning, and the module fixture gets its own workaround, such as exiting the globals layer before creating any task.
- **C** *(recommended)*: The root registers itself as the hooks' target when it binds the loop (`run_forever` or the harness start) and clears that registration at the end of `_shutdown_body`, where the restore is today. The hooks read that registration, not D5's slot. The ledger also names the detection mechanism (a marker on the installed factory) and states what happens to `previous`.

**Criteria:**
| | A | B | C |
|---|---|---|---|
| Behavior after shutdown matches today | Yes | No (warns) | Yes |
| Module fixture needs a workaround | No | Yes | No |
| Hooks inspect another component's state | Yes (root's shutdown stage) | No | No |
| New state | None | None | One per-loop target registration |
| Removes the hooks' dependence on D5's slot | No | No | Yes |
| What peers do | HA: no task factory; handler set once | none known | HA: no task factory |

**Recommendation:** C. It puts the target's lifetime where today's restore puts it, at the end of shutdown, so behavior is unchanged without a guard in the hooks. It also removes the slot dependence behind Findings 7 and 8. If Finding 1's re-evaluation is chosen, this finding is folded into it.
**Pick-instead-if:** A: you want no new state and accept the hooks checking the root's shutdown stage. B: you'd rather keep late-arrival WARNINGs for every post-shutdown task and give the module fixture its own teardown order.

## Finding 4: The harness's three service tiers are an implicit table the ledger doesn't name

**Severity:** MEDIUM
**Type:** Structural
**Design-level:** Yes
**Likelihood:** routine
**Classification:** User-directed
**Raised-by:** systems-architect
**visibility:** presented
**disposition:** applied

**Why-it-matters:** D1 and D2 delete `_harness_graph.py`, including its `COMPONENT_CLASS_MAP` and the consistency test against real `depends_on`. The harness still has to know three things:
1. which services each `with_*` builder starts, which scopes the named error;
2. which doubles are always on (executor, websocket, offline `ApiResource`, database);
3. which services are built but never started.

Item 1 is a builder-to-service map that needs an accessor override per service on `HarnessHassette`. A new production service gives no signal that it needs a builder, a double, or neither. It silently lands in tier 3. Two further gaps:
- `with_state_proxy()` starts `ApiResource` through production `depends_on`, but `ApiResource` is also an always-on double that `with_api_mock()` swaps for a real one. Nothing says what a closure start does when one of its members is a double.
- Nothing replaces the old consistency test.

**When-it-bites:** Every time a core service is added or its `depends_on` changes, which is the change-amplification this ledger set out to remove.

**Evidence:** `src/hassette/testing/_harness_graph.py:14-43`; `src/hassette/core/state_proxy.py:62` (`depends_on = [ApiResource, SchedulerService]`); design.md D2 A and A+edges.

**Design-challenge:** One fact per owner. Where do the tiers live, and what forces a decision when a service is added?

**Deciding-factor:** a new service forces a tier decision, with each fact recorded once.

**Options:**
- **A**: One explicit table in `_harness_resources.py` mapping each service slot to `real-on-builder(name)`, `always-double` or `built-unstarted`. It drives the accessor guard, the closure start and a completeness test.
- **B** *(recommended)*: Keep only the builder-to-service map. "Double" means `HarnessHassette` overrides that service's factory method, so the override is the record. Everything else is built and unstarted. A completeness test asserts that every service slot on `Hassette` is either in the builder map, overridden, or on an explicit unstarted list. The ledger also states that a closure start of a double starts the double.
- **C**: Leave the tiers implicit and decide them during the build.

**Criteria:**
| | A | B | C |
|---|---|---|---|
| New service forces a decision | Yes | Yes | No |
| Places one service's tier is recorded | One table, plus the override itself | One (map or override) | Scattered |
| Double inside a closure specified | Must be added | Yes | No |
| Replaces the deleted consistency test | Yes | Yes | No |
| What peers do | HA's test root starts every core service, so it has no tiers | Same | Same |

**Recommendation:** B. A's table would repeat what the factory overrides already say, a second owner for the same fact. B keeps one list, the builder map, plus a test that refuses an unclassified service. Peers avoid tiers by starting everything, which D2 already rejected for this harness because real services do I/O.
**Pick-instead-if:** A: you want one file a reader can scan for every service's harness mode, accepting the duplication with the overrides. C: never at build altitude.

## Finding 5: Never-started services now get shut down by the harness, and nothing shows that is safe

**Severity:** MEDIUM
**Type:** Gap
**Design-level:** Yes
**Likelihood:** plausible
**Classification:** User-directed
**Raised-by:** operational-resilience
**visibility:** presented
**disposition:** applied

**Why-it-matters:** Under one-step construction, about a dozen real services are built and never started: web API, integration, runtime query, telemetry query, logging, session, the file and UI watchers, the app handler and its coordinator. Harness `stop()` then calls `shutdown()` on every child and turns any error into an `ExceptionGroup` that fails the test. `coordinate_shutdown` has no never-started shortcut, so every `before_shutdown`/`on_shutdown`/`after_shutdown` hook runs.

What the critic checked:
- Most hooks are guarded.
- `LoggingService.on_shutdown` re-adds `self._stream_handler` to the process-global loggers whenever it is non-`None`. The ledger doesn't say what the harness passes as `stream_handler`.
- `FileWatcherService`, `WebUiWatcherService`, `TelemetryQueryService`, `AppHandler` and the coordinator were not checked.

The teardown order is a separate gap:
- Harness teardown walks `reversed(self.hassette.children)`, which is constructor insertion order, not `depends_on` waves.
- So D2's new rule that the executor stops after the bus is never exercised under the harness. It holds there only because of constructor order.

**When-it-bites:** The first time a shutdown hook assumes `on_initialize` ran. It shows up as an `ExceptionGroup` at teardown across many tests. Production has the same path when a startup wave fails and later waves were never started, so the check protects production too.

**Evidence:** `src/hassette/testing/_harness.py:~556-580` (`_shut_down_children_and_streams`, `reversed(self.hassette.children)` at `:575`); `src/hassette/core/logging_service.py:142-152`; `src/hassette/resources/base.py:620-653`; `src/hassette/resources/lifecycle.py` (`coordinate_shutdown`); design.md Assumed (which covers construction and `RuntimeQueryService` publishing, not shutdown).

**Design-challenge:** The Assumed section covers building and publishing on a never-started service, but not stopping one.

**Deciding-factor:** the harness's teardown exercises production's stop path, including D2's new stop order.

**Options:**
- **A** *(recommended)*: Add "a never-started service shuts down cleanly" to Assumed, checked by a test that builds a full root and shuts it down with nothing started. State that the harness passes `stream_handler=None`. Have harness teardown use production's stop waves.
- **B**: Add the same assumption, test and `stream_handler` statement, but keep insertion-order teardown, and state that D2's stop order is exercised only in production.
- **C**: The harness shuts down only the services it started.

**Criteria:**
| | A | B | C |
|---|---|---|---|
| Never-started shutdown verified | Yes | Yes | No (path skipped in tests) |
| D2's stop order exercised by tests | Yes | No | Partly |
| Production's failed-startup path covered | Yes | Yes | No |
| Harness code | Reuses production waves | Unchanged loop | New started-set tracking |
| What peers do | unknown | unknown | unknown |

**Recommendation:** A. The smoke test is cheap and covers a path production already has. Using the waves means the harness proves D2's ordering rather than relying on constructor order.
**Pick-instead-if:** B: the waves can't run under the harness without production's stage deadlines and force-terminate behavior leaking into tests. C: you'd rather not run any hook on a never-started service in tests, accepting that the production path stays untested.

## Finding 6: The executor edge adds one serial startup wave on every boot, and its size is unmeasured

**Severity:** TENSION
**Type:** Approach-now
**Design-level:** Yes
**Likelihood:** routine
**Classification:** User-directed
**Raised-by:** operational-resilience
**visibility:** presented
**disposition:** applied

**Why-it-matters:** `CommandExecutor` (level 1, after `DatabaseService`) now comes before `BusService` (level 2). The scheduler, state proxy, bootstrap coordinator, app handler, runtime query and web API services each move one level later. Startup gains one serial wave with its own readiness wait (`_start_wave`), and the dashboard comes up one wave later when HA is down. D2 records the shift but not its size, and the Build step measures suite time, not boot time. The critic's view is that the failure mode improves: an executor that fails to start now fails alone, with its own name, instead of in a joint report.

**When-it-bites:** Every boot, by the executor's initialization time. That is small unless the database is slow, and the database already has its own wave.

**Evidence:** design.md D2 A+edges and Ratified; `core.py:447-492` (`_start_wave`); design.md Build checklist.

**Design-challenge:** Is the stop-order guarantee worth a serial startup wave? The ledger can only say so with a number.

**Deciding-factor:** the ratified edge stays, with its startup cost recorded as a number rather than as "shifts by one level".

**Options:**
- **A** *(recommended)*: Keep the edge and add a boot-time measurement, before and after, next to the suite timing in Build.
- **B**: Drop the edges and return to D2 A, with the executor in the same wave as the bus and scheduler.
- **C**: Keep the edge and record nothing more, since D2's Ratified already names the shift.

**Criteria:**
| | A | B | C |
|---|---|---|---|
| Executor stops after its submitters | Yes | No | Yes |
| Startup waves | One more | Unchanged | One more |
| Cost known when shipping | Yes | n/a | No |
| Reopens a ratified decision | No | Yes | No |
| What peers do | NetDaemon orders from declared dependencies (D2 table) | HA starts core services together | Same as A |

**Recommendation:** A. Neither critic argued against the edge, and one Build line turns a stated cost into a measured one.
**Pick-instead-if:** B: the measured boot delay turns out to be noticeable and you value startup latency over the stop order. C: you consider the wave cost negligible by inspection.

## Finding 7: Slot save/restore assumes LIFO stops, but D4's table calls interleaved roots safe

**Severity:** MEDIUM
**Type:** Fragility
**Design-level:** Yes
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** systems-architect
**visibility:** presented
**disposition:** skipped

**Why-it-matters:** D5 A restores the previous slot values on exit without checking that the slot still holds this layer's root. Suppose root A starts (prev=None), root B starts (prev=A), then A stops and restores None. B is still live, but `active_tz()` falls back to the system timezone, `get_instance()` raises, and B's task-factory fallback has no root. ContextVar tokens failed loudly in this case (`ValueError`); plain save/restore fails silently. D4's table cell "Interleaved roots on one loop: Safe (the D5 slot decides)" overstates what C provides.

**When-it-bites:** Only when two roots overlap and stop out of order. Pytest tears fixtures down in reverse setup order, so the stack is normally LIFO. It needs a test that starts and stops two harnesses by hand, out of order. The result is a wrong-timezone parse or a misattributed failure, not a crash.

**Evidence:** design.md D4 table row "Interleaved roots on one loop", D5 A; `src/hassette/testing/_harness.py:596-625` (today's guarded restore).

**Design-challenge:** The table claims a property the restore doesn't have.

**Deciding-factor:** the cost of a permanent check against a case pytest's teardown order doesn't produce.

**Options:**
- **A**: Restore only if the slot still holds this layer's value. Otherwise raise in the harness and log in `create_core`. Correct the D4 table cell.
- **B** *(recommended)*: Accept as a known limitation: overlapping roots that stop out of LIFO order leave the slot pointing at the wrong root, silently. Correct the D4 table cell to say so.

**Criteria:**
| | A | B |
|---|---|---|
| Fails loudly on out-of-order stop | Yes | No |
| New code | A compare on every exit | None |
| Fits "two unrelated live roots unsupported" | Yes | Yes |
| What peers do | Flask's app-context pop asserts it pops its own context | HA: plain slot, nothing restored |

**Recommendation:** B. The case needs a hand-written out-of-order stop that pytest never produces, and the result is recoverable, not data loss. The table cell is corrected either way. If Finding 1's re-evaluation is chosen, this is folded into it.
**Pick-instead-if:** A: you want the "fail loudly" posture applied here too, given a one-line compare.

## Finding 8: A stopped nested root's context-free stragglers resolve to the outer root

**Severity:** MEDIUM
**Type:** Fragility
**Design-level:** Yes
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** operational-resilience
**visibility:** presented
**disposition:** skipped

**Why-it-matters:** ContextVar values travel into tasks and executor threads through `copy_context()` and survive `reset` in those copies. Plain slots do not. After an `AppTestHarness` inside a module harness stops, the slot points at the outer root. Code from the inner root that runs later and was never admitted to a bucket, such as a context-free callback or a late `active_tz()` call, then resolves to the outer root. Through D4's call-time lookup, its tasks and failures land in the outer root's bucket and sink, and can fail an unrelated outer test. A sync-executor thread that outlives the join (`core.py` already logs survivors) sees `None` after a harness stop. `owning_bucket` limits the damage: tasks admitted before the stop still report to the inner root. D5's table row "Nested harness: Restores the outer root" overstates the isolation.

**When-it-bites:** A nested harness with a leaky app that creates context-free work after the inner root stops.

**Evidence:** `src/hassette/context.py:15-21`; `task_bucket.py:479-492` (`owning_bucket` prefers the admitting bucket); `src/hassette/testing/_harness.py:596-620`; design.md D5 table row "Nested harness".

**Design-challenge:** The nested-harness row describes slot restore, not isolation.

**Deciding-factor:** recording the boundary honestly versus adding test machinery for a leaky-app case.

**Options:**
- **A**: State in D4 and D5 that call-time resolution applies only to tasks no bucket admitted, and that a stopped root's sink drops reports. Add a nested-harness test.
- **B** *(recommended)*: Accept as a known limitation: after a nested root stops, its context-free stragglers are attributed to the outer root. Record it in D5's Ratified "accepting" clause.

**Criteria:**
| | A | B |
|---|---|---|
| Ledger states the real boundary | Yes | Yes (as an accepted limitation) |
| New test or sink behavior | Yes | None |
| What peers do | Flask's app context is per-Context (D5 option C's isolation) | HA: one slot, no nesting |

**Recommendation:** B. It needs a leaky app inside a nested harness, and the result is a misattributed test failure, which is visible and recoverable. If Finding 1's re-evaluation is chosen, this is folded into it.
**Pick-instead-if:** A: nested `AppTestHarness` inside module harnesses is a pattern hautomate's tests use heavily enough that misattribution would cost real debugging time.

## Finding 9: The task factory isn't chained and is never restored, so an embedder's own factory is lost

**Severity:** MEDIUM
**Type:** Approach-now
**Design-level:** No
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** operational-resilience
**visibility:** presented
**disposition:** skipped

**Why-it-matters:** Audience assumption: embedders running hassette on a shared, long-lived loop. `make_task_factory` builds a plain `asyncio.Task` and ignores any factory installed before it. The exception handler is chained to `previous`; the factory is not. Today `_shutdown_body` restores the embedder's factory. D4 C deletes that restore, so an eager-task factory or an OpenTelemetry/Sentry context-propagating factory is dropped for the rest of the loop's life. D4's table row says the loop "keeps pass-through hooks", which is true for the handler but not for the factory.

**When-it-bites:** Only for an embedder with a custom factory whose loop outlives the root. `hassette run` is unaffected.

**Evidence:** `task_bucket.py:443-469` (`asyncio.Task(coro, loop=loop, **kwargs)` at `:455`); `core.py:736-737`; design.md D4 table row "An embedder's loop after the root stops".

**Design-challenge:** Who owns the loop's task factory?

**Deciding-factor:** a correct table row at the lowest cost, for an audience the project doesn't target today.

**Options:**
- **A**: Chain the factory: call the previous factory when there is one, then admit the result to the bucket.
- **B** *(recommended)*: Accept as a known limitation: hassette replaces the loop's task factory for the loop's life, and a factory installed before it is not called. Correct D4's "pass-through" row.

**Criteria:**
| | A | B |
|---|---|---|
| Embedder's factory survives | Yes | No |
| New code | Chaining in the factory | None |
| Table row accurate | Yes | Yes (after correction) |
| What peers do | HA installs no task factory | Same |

**Recommendation:** B. No known user embeds hassette on a shared loop that has its own factory. If Finding 1's re-evaluation is chosen, this is folded into it.
**Pick-instead-if:** A: embedding hassette in another asyncio application is a supported use you want to keep working.

## Finding 10: The executor now stops after the bus, so a slow bus shutdown can cost the executor its final flush

**Severity:** MEDIUM
**Type:** Fragility
**Design-level:** Yes
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** operational-resilience
**visibility:** presented
**disposition:** applied

**Why-it-matters:** The executor's `serve()` flushes its write queue only when its own shutdown event is set. The stop stage runs its waves one after another under one shared deadline. Today the executor stops in the same wave as the bus. With D2's edge it starts stopping only after the bus and scheduler waves finish. If a hung handler makes the bus's shutdown use up the stage deadline, `_run_stage` walks away and force-terminates the executor. `_force_terminal` runs no hooks, so the execution and invocation records queued during the hang are lost. Those are the records that would explain the hang. The walk-away ERROR names the force-terminated executor, but the lost records are not counted. Synthesis verified this path in the code (see the notes at the top).

**When-it-bites:** Only when the bus or scheduler hangs long enough to use up the stop stage's deadline.

**Evidence:** `core.py:577-598` (`_run_stop_stage`, shared deadline at `:594`), `core.py:628-672` (`_run_stage`, `_force_terminal` at `:666`), `core.py:569-575` (`_foundation_services`: session, database, sync executor); `resources/operations.py:231-260` (`shutdown_batch` tightens each child to the shared deadline); `resources/base.py:386-400`; `command_executor.py:201-240`.

**Design-challenge:** The edge keeps the executor alive after its submitters, but its last flush now depends on every earlier wave finishing in time.

**Deciding-factor:** whether diagnostics from hung shutdowns justify moving the executor into the stage built for sinks.

**Options:**
- **A**: Move `CommandExecutor` into the foundation stage, ahead of the session finalize and the database drain. Its flush then gets the foundation budget, and `_finalize_session` reads drop counters after the flush.
- **B** *(recommended)*: Accept as a known limitation: when the stop stage walks away before the executor's wave, the executor's unflushed records are lost. The walk-away ERROR names it. Record this in D2's Ratified cost.

**Criteria:**
| | A | B |
|---|---|---|
| Flush survives a hung bus | Yes | No |
| Change to the exit stages | Executor joins the foundation stage; finalize order changes | None |
| Loss visible | n/a | Yes (walk-away ERROR names the executor) |
| What peers do | unknown | unknown |

**Recommendation:** B. It needs a hung bus, and the loss is named in the ERROR the walk-away already logs. It is not silent. A is a reasonable redesign: the executor is a sink like the database. But it reorders the foundation stage, and nothing in this ledger needs that.
**Pick-instead-if:** A: you rely on execution telemetry to diagnose shutdown hangs, or you'd rather the executor's position follow from its role as a sink than from a `depends_on` edge.

## Finding 11: Per-resource logger setup is process-global, and D1/D5 support two live roots

**Severity:** MEDIUM
**Type:** Structural
**Design-level:** Yes
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** systems-architect
**visibility:** presented
**disposition:** accepted

**Why-it-matters:** The Summary, reworded by first-round Finding 11, says each resource sets its own logger's level and identity, which is "process-global by logger name and safe under one live root per process". D1 and D5 explicitly support a nested harness, which is two live roots. Building the inner root rewrites the outer root's logger levels and identities, and the inner root's exit doesn't restore them. The slots are restored; the logger state is not.

**When-it-bites:** A nested harness whose config sets different log levels. The outer harness's logging changes after the inner one runs. The impact is low.

**Evidence:** design.md Summary first bullet; D5 table row "Nested harness".

**Design-challenge:** The Summary claims safety under a condition (one live root) that D5's supported nesting breaks.

**Deciding-factor:** an accurate Summary at the lowest cost.

**Options:**
- **A**: Move logger level and identity setup out of the constructors into the enter/exit layer, alongside the slots.
- **B** *(recommended)*: Accept as a known limitation: nested roots share process-global logger state, and the inner root's levels persist after it stops. Reword the Summary to say so.

**Criteria:**
| | A | B |
|---|---|---|
| Summary accurate | Yes | Yes (after rewording) |
| New code | Logger setup moved for every resource | None |
| What peers do | unknown | HA: loggers are process-global, set once |

**Recommendation:** B. Nested harnesses rarely use different log levels, and the cost is log noise.
**Pick-instead-if:** A: nested harnesses with differing log configuration are common in your test suites.

## Finding 12: `run_forever()`'s slot check gives one message for two different causes

**Severity:** TENSION
**Type:** Approach-now
**Design-level:** No
**Likelihood:** rare
**Classification:** User-directed
**Raised-by:** systems-architect
**visibility:** presented
**disposition:** applied

**Why-it-matters:** `create_core`'s second-instance guard and `run_forever()`'s new check both read the instance slot, independently. A root started outside `create_core` gets "the slot isn't this root". So does a root started while another root is current, but the message doesn't tell that user that two live roots are unsupported. This guard is the ledger's only replacement for the isolation the ContextVars provided.

**When-it-bites:** A test or embedder that builds two real roots and runs the first.

**Evidence:** design.md D5 A; `core.py:330-345` (today's `run_forever` binding and guard).

**Design-challenge:** Should one function own slot checks, so the error can name the cause?

**Deciding-factor:** a clear error for an unsupported case versus no extra code.

**Options:**
- **A**: One function in `context.py` reads the slot for both checks and raises one error type with a message per cause (unset, or another root is current).
- **B** *(recommended)*: Accept as a known limitation: `run_forever()`'s error doesn't say whether the slot is unset or names another root.

**Criteria:**
| | A | B |
|---|---|---|
| Message names the cause | Yes | No |
| Code | One shared check | None |
| What peers do | unknown | unknown |

**Recommendation:** B. Two live roots are already documented as unsupported, and the error still stops the run. If the build writes the check anyway, A's wording costs nothing and can be picked at that point.
**Pick-instead-if:** A: you want the message to cover both causes, given that the check is being written in this PR regardless.
