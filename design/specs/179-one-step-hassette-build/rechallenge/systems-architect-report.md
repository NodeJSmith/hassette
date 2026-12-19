# Systems Architect re-challenge: spec 179 (one-step Hassette build)

Target: `design/specs/179-one-step-hassette-build/design.md` (status: draft, post-fix).

## Files examined

- `design/specs/179-one-step-hassette-build/design.md`, last line of `review-log.jsonl` (first-round findings 1-13)
- `src/hassette/context.py`
- `src/hassette/task_bucket/task_bucket.py` (add 139-157, make_task_factory 429-472, owning_bucket 475-492, make_exception_handler 495-530)
- `src/hassette/core/core.py` (wire_services 183-215, run_forever binding 330-350, `_shutdown_body` restore 720-745)
- `src/hassette/core/sync_executor.py` (submit/copy_context, 186-215)
- `src/hassette/utils/date_utils.py`, `src/hassette/config/helpers.py` (get_dev_mode), `src/hassette/config/config.py:538-545`
- `src/hassette/web/request_context.py`, `src/hassette/server.py` (create_core, run, serve)
- `src/hassette/testing/_harness.py` (start/aenter/loop emulation, 440-530), `_harness_graph.py`, `app_harness.py` (280-355)
- `src/hassette/utils/app_utils.py:455-475`
- Tests: `tests/integration/test_apps_env.py`, `tests/unit/test_validate_apps.py`, `tests/integration/test_sync_facades.py:170-200`, `tests/integration/test_app_factory_lifecycle.py:45-60`, `tests/unit/web/test_request_context.py`, `tests/integration/web_api/test_request_context.py`, `tests/integration/conftest.py:78`, `tests/system/conftest.py:314`
- Grep: 26 files in `src/` and `tests/` reference `HASSETTE_INSTANCE`, `HASSETTE_CONFIG`, `set_global_hassette*`, `use_hassette_config` or `context.use(`.

## What I checked and found sound

The per-task isolation of the two ContextVars is relied on by nothing besides the request middleware.

- `SyncExecutor.submit` copies context (`sync_executor.py:202`) only so that worker threads see the vars. A plain module slot is visible from every thread, so that is strictly better.
- `app_utils.py:469` takes `config` as an argument because a web request or the startup pre-check "may not carry the Hassette contextvars". A plain slot makes the caveat vanish.
- No source thread or secondary loop reads the vars for per-Context isolation. The only `threading.Thread` uses are the exit watchdog, the SIGINT waiter and the loop watchdog.
- Deleting the ASGI middleware is safe, because uvicorn runs in-process on the same loop.

The problems are around that core.

---

## Finding 1: D5 deletes the ContextVars but never says what the `context.py` public API becomes

- **Severity:** HIGH
- **Type:** Gap
- **Design-level:** Yes
- **Likelihood:** routine
- **Classification:** User-directed. Decide the replacement surface in D5, before building.

**Why it matters**
- `context.py` exports `HASSETTE_INSTANCE`, `HASSETTE_CONFIG`, `use(var, value)`, `use_hassette_config`, `set_global_hassette`, `set_global_hassette_config`, `HASSETTE_SET_LOCATION` and `get_hassette_config`. D5 says the two vars become "plain module-level slots" and the migration notes name "the `context.py` layer as the route for tests that need a real root". It does not say which of these survive.
- `use(var, value)` is generic over ContextVars and still serves `CURRENT_BUCKET`. It cannot take a slot.
- `use_hassette_config` has 14 call sites in `tests/unit/test_validate_apps.py`, `tests/integration/test_apps_env.py` and `tests/unit/utils/test_unconfigured_apps.py`. Those are the "app config parsing before a root exists" paths, so the config slot must be settable without an instance. The ledger never says so.
- `tests/integration/test_sync_facades.py:185-194` does `HASSETTE_INSTANCE.set(stub)` followed by `.reset(token)`. That is 26 files of tests and downstream user tests (hautomate) written against the Token API.
- `get_hassette_config` falls back from the config slot to `get_hassette().config`. After D5 there are two sources of truth for config: the slot, and `instance.config`.
  - `use_hassette_config(other)` while a root is live now overrides config process-wide, not per-Context.
  - `date_utils` reads the instance slot while `AppConfig` reads the config slot, so a test can see two different configs.
- Test coverage is removed, not replaced. `tests/unit/web/test_request_context.py` and `tests/integration/web_api/test_request_context.py` are the only guards that "a handler running in an empty Context sees the root". `test_app_factory_lifecycle.py:58` (`Context().run(...)`) becomes vacuous. Nothing guards "the slot is visible from a fresh Context and from a worker thread".

**When it bites:** at build time, as an unplanned API design made mid-PR across 26 files. It recurs on every future test that needs a config or instance without a full root.

**Evidence:** `context.py:15-23, 57-100`; `test_sync_facades.py:182-194`; `grep use_hassette_config tests` (14 uses); `request_context.py:1-12`.

**Design challenge:** Name the new surface in D5.
- A save/restore context manager over the slots: `use_root(instance=..., config=...)`, plus `use_hassette_config(config)` kept as a slot-based manager.
- Delete `use(var, value)` for the two vars, but keep it for `CURRENT_BUCKET`.
- State whether `HASSETTE_CONFIG` stays a separate slot or becomes a pure derivation of the instance slot. The startup-tasks window, where config is set before the root exists, is the only reason to keep it separate. State that explicitly.
- Add a replacement test that a slot set in one Context is readable from a fresh `Context().run` and from a thread. That is the property the deleted middleware tests protected.

---

## Finding 2: Save/restore assumes LIFO, and D4's table claims interleaved roots are safe

- **Severity:** MEDIUM
- **Type:** Fragility
- **Design-level:** Yes
- **Likelihood:** plausible
- **Classification:** Auto-apply. Make restore compare-and-restore.

**Why it matters**
- D5 A restores "the previous values" on exit, with no check that the slot still holds this root.
- D4's table says interleaved roots on one loop are "Safe (the D5 slot decides)". That is false for non-LIFO stops. Root A starts (prev=None), root B starts (prev=A), A stops and sets the slot to None. B is still live and `active_tz`/`get_instance` silently fall back to the system timezone and `HassetteNotInitializedError`. B's task-factory fallback then resolves to no root.
- This is the same bug class first-round Finding 5 found for the loop restore. The fix moved it into the slot rather than removing it.
- ContextVar tokens were also LIFO-bound, but that failed loudly (`ValueError`). Plain save/restore fails silently, which contradicts the "fail loudly" posture.
- A fixture that stops a function-scoped harness after a module-scoped one has been torn down, or pytest teardown ordering across scopes, produces the interleaving.

**When it bites:** rare to plausible, in test suites mixing harness scopes. The result is a wrong-timezone parse or a misattributed failure, not a crash.

**Evidence:** `design.md` D4 table row "Interleaved roots on one loop", D5 A; `_harness.py:600-625` (today's harness already needs a guarded restore).

**Design challenge:** The exit restores only if the slot still holds the value this layer set (`if slot is mine: slot = prev`). Otherwise it logs a warning, or raises in the harness. Correct the D4 table cell to match.

---

## Finding 3: "Installed once, never restored" changes exit-time behavior in production, and the hooks' call-time fallback is unspecified for a stopped root

- **Severity:** MEDIUM
- **Type:** Fragility
- **Design-level:** No
- **Likelihood:** routine (every shutdown)
- **Classification:** User-directed

**Why it matters**
- Today `_shutdown_body` restores the previous factory and handler (`core.py:731-737`) before `exit_after_run` runs. Tasks created during exit (uvicorn, anyio, `exit_after_run`) are plain tasks.
- Under D4 C plus D5, the hooks stay and the slot still points at the stopped root until `create_core`'s `with` exits, because `run()` runs `exit_after_run` inside the `with`.
  - Those exit tasks are admitted to the stopped root's bucket via the fallback path. `TaskBucket.add` warns "arrived after its owner stopped" even for `fallback=True` (`task_bucket.py:150-157`).
  - So every clean shutdown logs late-arrival WARNINGs that are noise, from tasks nobody can fix.
- A related change: after a root stops, a leaked task keeps `CURRENT_BUCKET` pointing at the stopped bucket.
  - Today the factory is removed, so its children run untracked.
  - Under C the factory is still there and `CURRENT_BUCKET` is set, so the non-fallback branch cancels the child before its first step. The ledger states the cost as "an embedder's loop keeps pass-through hooks". It misses that the hooks are no longer pass-through for tasks whose context names a stopped bucket.
- The call-time fallback ("bucket of the root in D5's instance slot, or a plain untracked task") is an inference from a global slot, not from what owns the loop or the task.
  - With nested roots (D1/D5 explicitly support `AppTestHarness` inside a module harness), an untracked task from the outer root's context-free callbacks gets admitted to the inner root's bucket.
  - The exception handler then attributes its failure to the inner root. `report_failure` goes to the inner root's sink.
- Unspecified mechanics: "installs the hooks if they aren't there yet" has no stated detection mechanism, such as a marker attribute on the factory. A third-party replacement (pytest-asyncio, anyio) breaks the "once" assumption in either direction, and the handler's chained `previous` is captured once and frozen.

**When it bites:** the exit WARNINGs on every run. The nested misattribution and cancelled-child cases are rare.

**Evidence:** `core.py:342-345, 731-737`; `task_bucket.py:139-157, 464-469`; `tests/support/task_buckets.py` (`stopped_fallback_task_factory`, which models today's exit arrangement); `server.py:229-237`.

**Design challenge:** Pick one of three fixes.
1. Mark the root "stopped" on `_shutdown_body` and have the hooks skip admission for a stopped slot root, so exit tasks stay plain.
2. Have `create_core` restore the slot before `exit_after_run`.
3. Pass the owner to the hooks explicitly (per-loop registry keyed by loop), not via a process global.

Also specify detection (a marker attribute) and what happens to `previous` when the loop's handler changed after install.

---

## Finding 4: "Constructor writes no globals" is not true of loggers, and D1/D5 intentionally allow overlapping roots

- **Severity:** MEDIUM
- **Type:** Structural
- **Design-level:** Yes
- **Likelihood:** rare
- **Classification:** User-directed

**Why it matters:** The Summary says each resource "still sets its own logger's level and identity, which is process-global by logger name and safe under one live root per process". D1 and D5 ratify the nested harness (`AppTestHarness` inside a module-scoped harness), which is two live roots. Constructing the inner root rewrites the outer root's logger levels and identities, and nothing restores them. The pure-constructor claim (the deciding factor of D5) is therefore false in the one scenario D5 uses to justify save/restore. The slot is restored but the logger state is not.

**When it bites:** a nested harness with a different log level or config. The outer harness's logs change after the inner stops. Rare and low impact, but it is exactly the kind of hidden global the change claims to remove.

**Evidence:** `design.md` Summary, bullet 1; D5 table row "Nested harness".

**Design challenge:** Either move logger level and identity setup out of the constructors into the same enter/exit layer as the slots, or state in D5 that nested roots share logger state and drop the "pure constructor" wording. Don't claim both.

---

## Finding 5: The harness split is three tiers keyed by a table the ledger doesn't name, so the deleted graph is replaced by an implicit one

- **Severity:** MEDIUM
- **Type:** Structural
- **Design-level:** Yes
- **Likelihood:** routine
- **Classification:** User-directed

**Why it matters:**
- Today `_harness_graph.py` has `DEPENDENCIES`, `COMPONENT_CLASS_MAP` and a consistency test against real `depends_on`. D1/D2 delete it, which is good: one graph, production's.
- Under D2 A+edges the harness must still know three things. Each is a separate list:
  1. Which services a builder starts, which determines the error-scope: "a service that a `with_*` builder starts, read while that builder wasn't requested".
  2. The always-on doubles (executor, websocket, offline `ApiResource`, database).
  3. The built-but-never-started set (everything else).
- The first is a builder-to-service map, and it duplicates information in production `depends_on` plus the old `COMPONENT_CLASS_MAP`. The named error is raised by overriding accessors on `HarnessHassette`, so each builder-startable service needs an accessor override. A new production service has no signal that it needs a builder, an always-on double, or neither. It silently lands in tier 3 and is "readable but never started".
- Closure interplay: `with_state_proxy()` starts `ApiResource` through production `depends_on` (`state_proxy.py:62`), and `ApiResource` is also an always-on offline double that `with_api_mock()` swaps for a real one. The ledger doesn't say what the closure does when a closure member is a double, or whether the closure start of a double is a no-op.
- The old graph had a consistency test. Nothing in the ledger replaces it for the new tables.

**When it bites:** every time a core service is added or its dependencies change. Exactly the change-amplification this ledger is meant to reduce.

**Evidence:** `_harness_graph.py:12-40`; `state_proxy.py:62`; `design.md` D2 A and A+edges.

**Design challenge:** Define one table in `_harness_resources.py` mapping each root service slot to a mode: `real-on-builder(name)`, `always-double`, or `built-unstarted`. Drive the accessor guard, the closure start and a completeness test from it. The test asserts that every service slot on `Hassette` appears in the table, so a new service forces a decision.

---

## Finding 6: `run_forever()`'s root check and the harness don't share a definition of "a supported root"

- **Severity:** TENSION
- **Type:** Approach-now
- **Design-level:** No
- **Likelihood:** plausible
- **Classification:** Auto-apply

**Why it matters:** The check "instance slot isn't this root" is the only guard for a bare `Hassette(config)`. But `create_core`'s second-instance guard also reads the slot, and `AppTestHarness` never runs `run_forever`. A test that builds a real root via the `context.py` layer and calls `run_forever` works. One that builds two roots and calls `run_forever` on the first raises with an error about the slot, which does not tell the user that two live roots are unsupported. The error message should name both causes (not set; set to another root). It is small, but the guard is the ledger's only substitute for the ContextVar isolation it deleted.

**Evidence:** `design.md` D5 A; `core.py:330-332` (today's "call wire_services()" guard being replaced).

**Design challenge:** One error type, two messages, and one place that reads the slot (the layer in `context.py`), not `create_core` and `run_forever` reading it independently.

---

## Pushback

- **"Plain slots lose per-Task isolation, so keep ContextVars."** I'd disagree. I checked every reader and every thread entry point (see "What I checked and found sound"). The only consumer of per-Context isolation was the middleware workaround, and CLAUDE.md already forbids two live roots. D5 A is right; its gaps are API definition (Finding 1) and restore safety (Finding 2).
- **"Always-on doubles are a second graph; go back to B (always-real, mock flag)."** B loses the constructor-argument path D1 chose and puts two modes in one double. The cost is Finding 5's missing table, not the split itself.
- **"Don't change `depends_on` for `CommandExecutor`; it widens the PR."** The ratified rule is coherent (start/stop need, not object need), and the shutdown-ordering gain is real. I'd not reopen it.
- **"The `Hassette()` constructor should lazily build services."** The ledger measures suite time first (Build, item 1). Reopening it before that measurement is premature.
