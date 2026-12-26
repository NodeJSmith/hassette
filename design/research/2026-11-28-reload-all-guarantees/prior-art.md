---
topic: "In-process reload-all guarantees: validate before stop, one module generation, watcher coalescing"
date: 2026-11-28
status: Draft
---

# Prior Art: Reload-All Guarantees

## The Problem

PR #4525 (spec 162) reloads every app and its shared helper modules in place. Review keeps finding leaks in three guarantees, and each round patches one path:

1. **Refuse before anything stops.** A compile-only precheck refuses a reload-all on a syntax error, so the old apps keep running. It misses a helper imported for the first time and a file broken while the reload waits for locks, and compile() error types vary by Python version.
2. **One module generation across apps.** Every app-code module is evicted, then each app re-imports with `force_reload`. Starts outside the reload (bootstrap, web single-app start) can load the old generation, and an app importing another app's module by name can end up with two copies of that module.
3. **Watcher scheduling.** Each watcher batch is handled on its own. A `git pull` spanning batches runs several reload-alls, and a refused reload-all is forgotten until the next event.

The question for each: do comparable projects guard against this at all, how much machinery do they use, or do they accept and document the limitation?

## How We Do It Today

- **Precheck** (`precheck_apps_package`, `src/hassette/utils/app_modules.py:126-160`): compiles every loaded app-code module plus every enabled app's own file, in a worker thread, after `_reconcile_lock` and before any key lock, stop or eviction. It deliberately doesn't compile the whole tree (D2), so a scratch file can't block a reload. On 2026-11-27 the user chose A1: the precheck refuses on a syntax error, and any other import failure puts the dependent apps FAILED. #2481 ("load new code before stopping") stays closed.
- **Generation**: `evict_apps_package` (`app_modules.py:98-123`) runs once, between stop-all and create-all. `load_module_record(force_reload=True)` re-imports when the hash changed or the last import failed. `AppFactory.load_class` reuses the live class while any instance of the key is live. The web start and reload routes answer 409 while a reload holds the reconcile lock (`web/routes/apps.py:164-180`). Bootstrap's parked starts don't take that lock.
- **Watcher**: no state carries between events except the pre-release queue. A refused reload-all is dropped (KI-001). D5 relies on the watcher's quiet window with no extra settle wait, and accepts that a long pull reloads twice and heals itself.

## Patterns Found

### Mechanism 1: validate before / around teardown

**P1a. Import new generation first, stop old after, no refusal (AppDaemon)**
- **Used by:** AppDaemon.
- **How it works:** the lock-held pass imports every changed module and its dependents (topo order) before stopping any app. A failed import records `compile_error`, excludes the failed apps from `init_set`, and cascades failure to dependents. The apps in `reload` are still stopped because `term_set` ignores `failed`. Net effect: import errors are discovered before teardown but are not used to veto it. The old app's `terminate()` then runs against a module already reloaded in place.
- **Strengths:** error discovery is one pass; failure state is explicit (`compile_error`, shown in UI); failed file stays quarantined until its mtime changes, so no retry loop.
- **Weaknesses:** no old-generation preservation; the old app runs `terminate()` against new globals; a first-time-imported helper is handled the same as any other (it is imported as part of the pass, so it is covered, unlike a pure syntax precheck).
- **Example:** https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/app_management.py#L1295-L1325 and `check_app_updates` L908-993.
- **Read:** appdaemon `app_management.py` (L74, L814-850, L908-993, L1196-1345), `models/internal/app_management.py` (`LoadingActions.term_set`, `init_set`). Finding that failed apps are still stopped is from reading `term_set`/`_stop_apps`; not run.

**P1b. AST-parse every file up front to build the dependency graph; quarantine unparsable files (AppDaemon)**
- **Used by:** AppDaemon.
- **How it works:** `get_file_deps` does `ast.parse` on every python file in the apps dir on each change, as a side effect of building the graph; failures go to `bad_files` keyed by `(path, mtime)` and are skipped until the mtime changes. This is a syntax precheck that covers new/helper files, but its result excludes the file rather than refusing the reload.
- **Strengths:** whole-directory coverage, so new helpers and files broken during lock wait are covered by construction; Python-version-independent error types (it catches `Exception`).
- **Weaknesses:** static imports only (dynamic `importlib.import_module` is invisible); only the graph is protected, not the teardown; `ast.parse` ≠ `compile` (misses e.g. `return` outside function, which is a compile-stage SyntaxError).
- **Example:** https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/dependency.py#L77-L137
- **Read:** appdaemon `dependency.py`, `dependency_manager.py`.

**P1c. Parse-then-swap, keep old code on failure (jurigged)**
- **Used by:** jurigged (single process, function-level patching; not an app-lifecycle framework).
- **How it works:** build a new `CodeFile` from the new source (parse) before merging into live objects; any exception is logged and nothing is swapped.
- **Strengths:** the only peer found that actually keeps old code running on bad input.
- **Weaknesses:** works because it patches functions in place without stopping anything; there is no "stop the app, start the app" step to protect. Parse only; runtime exceptions at exec time can still leave partial state.
- **Example:** https://github.com/breuleux/jurigged/blob/6dac41c/src/jurigged/live.py#L100-L108
- **Read:** jurigged `live.py` L83-135, `codetools.py` L1164-1172.

**P1d. Restart and report; track the broken file so a fix re-triggers (Django, werkzeug, uvicorn)**
- **Used by:** Django (`_error_files`), werkzeug, uvicorn.
- **How it works:** no pre-validation. The new process imports everything; on failure Django records the failing filename and adds it to the watch set so the next save restarts. werkzeug and uvicorn just restart and print the traceback.
- **Strengths:** zero teardown-ordering problem; Django's `_error_files` is a direct answer to "a refused reload is forgotten until the next file event" (the broken file is itself watched/remembered).
- **Weaknesses:** downtime equals restart; irrelevant when the process must stay up (hassette's reason for in-process reload).
- **Example:** https://github.com/django/django/blob/c896b3e/django/utils/autoreload.py#L60-L84
- **Read:** django `autoreload.py` L33-90, L344-410; werkzeug `_reloader.py` L210-222, L394-423; uvicorn `basereload.py`, `watchfilesreload.py` L79-90.

**P1e. Stop first, log import error, accept the limitation (pyscript, NetDaemon, AppDaemon docs)**
- **Used by:** pyscript; NetDaemon (no code reload at all); AppDaemon docs state the terminate-error case.
- **How it works:** pyscript stops changed contexts, then loads; failure logs "Failed to load". NetDaemon requires add-on restart for any code change and fails whole-compile if source is bad. This is the hassette #2481 outcome, and it is the dominant pattern.
- **Strengths:** simplest; no generation hazards.
- **Weaknesses:** a typo takes the automation offline until fixed.
- **Example:** https://github.com/custom-components/pyscript/blob/ad31306d40be0ecc8f9b76782bc18d6066946cc4/custom_components/pyscript/__init__.py#L760-L790; https://netdaemon.xyz/docs/user/
- **Read:** pyscript `__init__.py` L335-350, L655-830; netdaemon `DynamicallyCompiledAppAssemblyProvider.cs`; docs by search highlight (secondary: netdaemon.xyz/docs/user/ snippet).

### Mechanism 2: one module generation across apps

**P2a. Single global lock + dependency-ordered in-place reload of the transitive closure (AppDaemon)**
- **Used by:** AppDaemon.
- **How it works:** `check_updates_lock` serialises every reload pass (file-change, service-triggered `RELOAD_APPS`, plugin restart). Reload set = changed modules plus all dependents via the static import graph, imported topo-sorted with `importlib.reload` (same module object, so no duplicate copies). Apps that depend on a reloaded module are restarted (`dependent_apps`, transitive). Note `RELOAD_APPS` mode adds all running apps and their modules (`modules_from_apps`), i.e. reload-all is the same pass with everything marked dirty.
- **Strengths:** no two-copy problem (identity preserved); other starts must wait for the lock if they go through `check_app_updates`.
- **Weaknesses:** app starts outside this method are not obviously covered (not verified); in-place reload leaves `from mod import x` bindings stale in importers not themselves reloaded (issue #877, #1135); static-import graph misses dynamic imports; same-named modules in different folders collided in older versions.
- **Example:** https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/app_management.py#L951 ; issues #877, #1135.
- **Read:** appdaemon `app_management.py` L74, L951-967, L1295-1325; `dependency_manager.py` L200-248; issues #877 and #1135 opened.

**P2b. Per-context interpreter; generation = context, reload importers explicitly (pyscript)**
- **Used by:** pyscript (does not use `sys.modules`; its own AST interpreter and `GlobalContextMgr`).
- **How it works:** each file is a global context; `import_recurse` computes transitive importers of any module being reloaded; those contexts are deleted and re-created, with `force` set only on the top-level `__init__.py`/module file of each package. Stop-all-affected, then load-all.
- **Strengths:** the duplicate-module-in-`sys.modules` problem cannot occur by construction.
- **Weaknesses:** not transferable to real CPython imports; shows the design principle only (compute the importer closure, stop it all, then load).
- **Example:** https://github.com/custom-components/pyscript/blob/ad31306d40be0ecc8f9b76782bc18d6066946cc4/custom_components/pyscript/__init__.py#L695-L760
- **Read:** pyscript `__init__.py` L655-830.

**P2c. Whole-process restart: no generation problem (Django, werkzeug, uvicorn, NetDaemon, watchfiles `run_process`)**
- **Used by:** Django, werkzeug, uvicorn, NetDaemon, watchfiles `arun_process` (spawn context, "does not reuse imported modules").
- **How it works:** new interpreter, new `sys.modules`. A comment in `run.py` states the intent: spawn "to make sure code run in subprocess does not reuse imported modules".
- **Strengths:** perfect isolation. **Weaknesses:** not available in-process.
- **Example:** https://github.com/samuelcolvin/watchfiles/blob/a78e896/watchfiles/run.py (spawn_context comment near L247)
- **Read:** watchfiles `run.py` L212-262; werkzeug; uvicorn; django.

**[no source found]** for a peer that evicts all app modules from `sys.modules` then force-re-executes per app (hassette's current design), a generation counter, or a "mid-reload" gate for app starts outside the reload path. AppDaemon's lock is the closest.

### Mechanism 3: watcher-triggered reload scheduling

**P3a. Settle-window coalescing in the consumer (pyscript)**
- **Used by:** pyscript.
- **How it works:** wait for first event, drain until 50 ms of silence, hard cap 500 ms; one reload per window. Reload is awaited inline so a second reload cannot overlap; events during a reload are queued and produce a follow-up reload, which is cheap because `load_scripts` diffs and reloads only changed contexts.
- **Strengths:** small, no state beyond the queue; rerun-after-current falls out of the queue.
- **Weaknesses:** 500 ms cap is shorter than a large `git pull`; a refused/failed reload is not remembered (relies on diffing source/mtime next time, which does reload failed files since their ctx no longer exists).
- **Example:** https://github.com/custom-components/pyscript/blob/ad31306d40be0ecc8f9b76782bc18d6066946cc4/custom_components/pyscript/__init__.py#L229-L272
- **Read:** pyscript `__init__.py` L229-272.

**P3b. Polling + whole-state diff on a lock (AppDaemon, Django StatReloader, werkzeug StatReloader)**
- **Used by:** AppDaemon (utility loop each iteration, mtime FileCheck), Django and werkzeug (1 s stat polling).
- **How it works:** no event batches at all; each tick compares mtimes with the previous snapshot and acts on the current directory state. A git pull spanning seconds is naturally merged into whichever tick sees the changes; a bad file stays in `bad_files` (AppDaemon) or `_error_files` (Django) so it's re-examined when it changes.
- **Strengths:** idempotent by construction, state kept (what was last seen / what failed), refused change not forgotten.
- **Weaknesses:** latency of one poll; stat cost; may still reload twice if a pull straddles two ticks.
- **Example:** AppDaemon `utility_loop.py` L204-212; Django `autoreload.py` `StatReloader.tick`.
- **Read:** appdaemon `utility_loop.py`, `dependency_manager.py` L20-33; django `autoreload.py` L396-420; werkzeug `_reloader.py` L233.

**P3c. Library-level debounce/step, otherwise one action per batch (watchfiles, uvicorn)**
- **Used by:** watchfiles `awatch` (`debounce=1600`, `step=50`), uvicorn `--reload`, `arun_process`.
- **How it works:** batch ends after 50 ms quiet or 1.6 s max; each batch -> one restart. Rust keeps collecting while the consumer works, so a change during a restart yields one more batch (rerun-after-current, implicitly). No dirty flag or settle layer on top; a pull longer than 1.6 s of continuous activity splits into several batches (the same leak hassette observes).
- **Strengths:** cheap, tunable; **Weaknesses:** batch boundaries are not logical-change boundaries (watchfiles #360 open, watchdog #610 shows the per-file-restart worst case).
- **Example:** https://github.com/samuelcolvin/watchfiles/blob/a78e896/watchfiles/main.py#L96-L99
- **Read:** watchfiles `main.py`, `src/lib.rs` L43, L114, L255-316, `run.py`; uvicorn `watchfilesreload.py`.

**[no source found]** for an explicit "pending/dirty flag + rerun-after-current" or "refused-reload retained and retried on next success" in any peer's reload loop beyond the state-diff variants above.

## Anti-Patterns
- **In-place reload plus `from x import y` importers**: stale bindings survive (AppDaemon #877). Any design that reloads a helper module in place must also reload every importer, or require `import mod` style.
- **Per-file restart on a bulk change** (watchdog `auto-restart`, #610): minutes of restarts after a branch switch.
- **Failure marker not tied to file mtime/content**: a failure remembered without a way to clear it on the next edit leaves apps stuck (AppDaemon keys `bad_files` on `(path, mtime)` to avoid this).

## Emerging Trends
- Newer tooling (watchfiles, uvicorn, Django via django-watchfiles) converges on event batches with debounce; stat-polling remains the default in Django and werkzeug. Neither adds higher-level coalescing.

## Gaps
- Did not run AppDaemon to confirm that apps with a failed import are actually stopped (concluded from `term_set` and `_stop_apps`; a runtime check would settle it).
- Did not verify whether AppDaemon app starts outside `check_app_updates` (service `start`, L1593-1620) take `check_updates_lock`.
- HA core integration reload and HACS-style reloaders not examined (the #2481 note says config-entry reload doesn't reload code; not independently checked).
- Docs pages for AppDaemon APPGUIDE and netdaemon.xyz were taken from search highlights, not opened in full.

## Relevance to Us

- **Precheck.** No in-process peer refuses a reload to keep the old generation alive. AppDaemon imports first but stops the failed apps anyway. pyscript stops first and logs. NetDaemon has no code reload. Our refusal is already more than any peer promises. Each widening of the precheck builds further past the ecosystem baseline to close a gap peers leave open. The one peer mechanism that would close our first-time-helper gap is AppDaemon's parse-everything-and-quarantine. That conflicts with D2, which is there so a scratch file can't block a reload.
- **Generation.** AppDaemon's answer is structural: one lock around every reload pass, with a reload-all being that same pass with everything marked dirty. Our per-entry-point gates (a web 409, then bootstrap, then whatever comes next) are the shape AppDaemon avoids. No peer evicts and then force-re-executes per app. After eviction a plain import is already fresh, so `force_reload` is what lets an app re-execute a module another app has already loaded in the new generation.
- **Scheduling.** No peer keeps a dirty flag or retries a refused reload. watchfiles and uvicorn do one action per batch and accept that a long change splits. pyscript uses a 50 ms / 500 ms settle window with reloads awaited inline. Django and AppDaemon remember the *failed file* (keyed by mtime), so the fix re-triggers. That is the same thing our watcher does when the fixed file is saved. D5's "a long pull reloads twice" is the ecosystem norm.

## Recommendation

1. **Precheck: stop widening it, and document the edges.** Keep it for the common case, an edit to a loaded helper or app file. Accept and document the two leaks (a helper imported for the first time, and an edit made during the lock wait). In both, apps go FAILED with the import error, which is every peer's default behavior. Moving the precheck to after the lock wait is cheap if you want it, but no peer does even the first check.
2. **Generation: give it one owner instead of more gates.** Following AppDaemon, every path that creates an app instance (bootstrap, web start, watcher, reload-all) takes the same reconcile lock, so a reload-all is one serialized pass. Drop `force_reload` for reload-all restarts: after eviction, a normal import reuses whatever this generation already loaded. This is the one mechanism where peers use *structure* we lack, rather than less machinery.
3. **Scheduling: accept and document.** Multiple reloads per long pull, and a refused reload waiting for the next save, match watchfiles, uvicorn, pyscript and AppDaemon. Add no pending flag. KI-001 and D5 already record both. Make sure the user docs say so.

Coverage was good: eight projects' code was read. Gaps: nothing was run, AppDaemon's out-of-pass starts weren't checked against its lock, and HA core's integration reload wasn't examined.

## Sources


| # | URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|---|
| 1 | AppDaemon `appdaemon/app_management.py` @49c7027 (https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/app_management.py) | code | yes | `check_app_updates` (L908-993) runs under one `asyncio.Lock` (L74, L951) and in order: config files, python files, `_import_modules` (L1295), then `_stop_apps` (L1196), then `_create_and_start_apps` (L1213). An import failure marks dependent apps `compile_error` + failed (L1318-1323), but `term_set = reload | term` (models/internal/app_management.py) does not subtract `failed`, so those apps are still stopped. | 1, 2, 3 |
| 2 | AppDaemon `appdaemon/dependency.py` L77-137, `dependency_manager.py` L15-80, L200-248 (same commit) | code | yes | Every python file is `ast.parse`d on each change to build a static import graph; files that fail are excluded and recorded in `bad_files` keyed by `(path, mtime)`, cleared only when mtime changes. Reload set = transitive dependents via reversed graph, imported in topo order. | 1, 2, 3 |
| 3 | AppDaemon `app_management.py` L814-850 `import_module` | code | yes | `importlib.reload(sys.modules[name])` in place if present, else `import_module`. Module object identity is kept (no second copy). On error, the failing file (from ImportError.path / SyntaxError.filename / last traceback frame) is added to `bad_files`. | 2 |
| 4 | AppDaemon `utility_loop.py` L195-215 | code | yes | `check_app_updates()` is called every utility-loop iteration (poll, mtime-based, not event-based). | 3 |
| 5 | https://github.com/AppDaemon/appdaemon/issues/1135 | issue | yes | Global-module reload bug: app class inheriting from a reloaded module stayed on old code. Closed as fixed in 4.2.3 ("new way of specifying global modules that allow nested dependencies"). Maintainer discussion shows reload-vs-reinitialise semantics were contested. | 2 |
| 6 | https://github.com/AppDaemon/appdaemon/issues/877 | issue | yes | `from mod import x` keeps stale bindings after in-place module reload; only `import mod; mod.x` works; dependencies are by module name so same-named files in different folders collide. Closed. | 2 (documented pitfall of in-place reload) |
| 7 | https://github.com/AppDaemon/appdaemon/blob/dev/docs/APPGUIDE.rst ("Reloading Modules and Classes") | docs | no (search highlight only) | "if a terminate function exists, and while executing it AD encounters an error, the app will not be auto reloaded... only when next the app's file has been changed." Accepted limitation, stated in docs. | 1 |
| 8 | pyscript `custom_components/pyscript/__init__.py` @ad31306 (https://github.com/custom-components/pyscript/blob/ad31306d40be0ecc8f9b76782bc18d6066946cc4/custom_components/pyscript/__init__.py) L229-272 `task_watchdog`, L335-350 `reload_scripts_handler`, L655-830 `load_scripts` | code | yes | Watchdog debounce: block for first event, then drain more with 50 ms idle timeout, capped at 500 ms total; then `await reload_scripts_handler` inline in the same task (serialises reloads; events arriving during a reload queue and trigger a follow-up reload). `load_scripts` diffs source/mtime/app_config per file and reloads only changed contexts plus importers (recursive `import_recurse`). Stops old contexts (`global_ctx.stop()`, L760-770) before loading new ones; a load error is logged ("Failed to load"), no precheck. | 1, 2, 3 |
| 9 | watchfiles `watchfiles/main.py` L53-102, `src/lib.rs` L43, L114, L255-316, `run.py` L212-247 @a78e896 | code | yes | `debounce` (default 1600 ms) = maximum time to group changes over; `step` (50 ms) = quiet interval that ends a batch earlier. Rust side accumulates events in `Arc<Mutex<HashSet>>` independent of Python polling, so events that arrive while the consumer is busy (e.g. `arun_process` stopping/starting the target) are returned in the next batch. `arun_process` does stop -> start per batch, no extra coalescing. | 3 |
| 10 | https://github.com/samuelcolvin/watchfiles/issues/360 | issue | partly (body) | Open report that debounce/step don't behave as documented on one system; evidence that batching boundaries are not a reliable "one logical change" signal. | 3 |
| 11 | https://github.com/gorakhargosh/watchdog/issues/610 | issue | partly (body) | `watchmedo auto-restart` restarted once per changed file during a branch switch (1000+ files, 0.25 s sleep each) -> minutes of restarts. The multi-reload-per-git-operation failure mode in the wild. | 3 |
| 12 | uvicorn `supervisors/basereload.py`, `watchfilesreload.py` L79-90 @955712b | code | yes | `should_restart` blocks on `next(self.watcher)` (one watchfiles batch), then terminates and respawns the whole worker process. | 2, 3 |
| 13 | werkzeug `src/werkzeug/_reloader.py` L394-423, L210-222 @0f43c6e | code | yes | Child process runs the app; reloader loop in child exits with code 3 on change; parent respawns the child (`restart_with_reloader`, `exit_code != 3` check). Fresh interpreter every time. Polling interval default 1 s. | 2, 3 |
| 14 | Django `django/utils/autoreload.py` L33-90, L344-410 @c896b3e | code | yes | `check_errors` wraps imports: on any exception records the exception and appends the offending file (`ev.filename` or last traceback frame) to `_error_files`; `_error_files` is added to the watched set, so fixing the broken file triggers a restart. Whole-process restart; `StatReloader` polls at 1 s and each changed file calls `notify_file_changed` -> `trigger_reload` (restart is idempotent). | 1, 3 |
| 15 | jurigged `src/jurigged/live.py` L83-135, `codetools.py` L1164-1172 @6dac41c | code | yes | `Watcher.refresh` -> `CodeFile.refresh` builds a new `CodeFile(...)` from the new source (parse) before `merge` touches running code; exceptions are caught and logged, old code keeps running. Patches function objects in place per file, with a per-file debounce timer (`JuriggedHandler`). | 1 (parse-then-swap at file granularity) |
| 16 | NetDaemon `src/AppModel/NetDaemon.AppModel.SourceDeployedApps/DynamicallyCompiledAppAssemblyProvider.cs` L18-26 @4696609 | code | yes | "We reuse an already compiled assembly since we only compile once per start". No in-process code reload; only YAML config has `ReloadOnChange` (IConfigurationBuilderExtensions.cs L88). | 1, 2, 3 |
| 17 | https://netdaemon.xyz/docs/user/ | docs | search highlight only | "You need to restart the add-on every time you change a file. C# needs to compile the changes." | 1-3 (accepted limitation) |
| 18 | https://github.com/markusstephany/netdaemon-toolkit/blob/main/docs/architecture.md | third-party doc | search highlight only | "No hot-reload... code changes only take effect after a process restart"; their reload button fires an event that makes an app exit the process so the supervisor restarts it; if compilation fails no app runs. | 1 |
| 19 | NodeJSmith/hassette issue #2481 (comment 2026-10-18) | issue | yes | The local won't-fix: "no comparable framework loads or validates new app code before stopping the running instance... AppDaemon and pyscript just log the import error." | context |
