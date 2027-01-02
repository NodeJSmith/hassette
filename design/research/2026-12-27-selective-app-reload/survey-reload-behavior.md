# Survey: how other projects reload only what changed

Read on 2026-12-27. Nothing was run. "By code reading" marks behaviour inferred from control flow. File:line refs are at these commits:

| Short | Repo @ commit |
|---|---|
| AD | github.com/AppDaemon/appdaemon @ c00e13200c03d93bf5760e84c27fc5599ff0e2af (after tag 4.6.0) |
| PS | github.com/custom-components/pyscript @ 2799772243bc3abf6df2c67a3c013e23d427b01e |
| OH | github.com/openhab/openhab-core @ 07007c06d9fc1f03f042c112045f0d3096961e8c |
| HMR | github.com/promplate/pyth-on-line @ 9ed0f4df5f7f64576b0121d575ee438582189254 (core); promplate/hmr @ dd3fbfb (uvicorn-hmr) |
| VITE | github.com/vitejs/vite @ 744c1c3c6a98234674b51a081467c4c17e16337f |
| NR | github.com/node-red/node-red @ 3d7a7c4b7432a52189bce4fc53fbdd8b8e281252 |
| ST | github.com/streamlit/streamlit @ 8726ddc00515e26bd35f4aff904596747ac3f4be |
| PHX | github.com/phoenixframework/phoenix @ 5d4037f2bcefd3ccb5afaefbd61382fca1c290b2 |
| IPY | github.com/ipython/ipython @ a81db90e7595cf7d77569088b7afcf9c1ca3d6a6 |
| REV | github.com/timholy/Revise.jl @ c82917cffb7ea0c4ca98aa0f1f1dea2be7b236b2 |

File path shorthands:
- AD: `am.py` = `appdaemon/app_management.py`, `dm.py` = `appdaemon/dependency_manager.py`, `dep.py` = `appdaemon/dependency.py`
- PS: `init` = `custom_components/pyscript/__init__.py`, `gc` = `custom_components/pyscript/global_ctx.py`
- OH: `FW` = `bundles/org.openhab.core.automation.module.script.rulesupport/src/main/java/org/openhab/core/automation/module/script/rulesupport/loader/AbstractScriptFileWatcher.java`, `DT` = same folder `AbstractScriptDependencyTracker.java`, `SEM` = `bundles/org.openhab.core.automation.module.script/src/main/java/org/openhab/core/automation/module/script/internal/ScriptEngineManagerImpl.java`
- HMR: `core.py` = `packages/hmr/reactivity/hmr/core.py`
- NR: `flows.js` = `packages/node_modules/@node-red/runtime/lib/flows/index.js`

## Sources Found

| Source | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/app_management.py | code | yes | restart/reload verbs, pass order, failure marking, log lines | 1-5 |
| https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/dependency_manager.py (and dependency.py) | code | yes | bad files excluded from the import graph until mtime changes | 2, 3 |
| https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/docs/APPGUIDE.rst#L236-L262 | docs | yes | states the terminate()-error limitation | 3 |
| https://github.com/AppDaemon/appdaemon/issues/2381 | issue, closed not planned (stale bot) | yes | "Modification affects apps set()", app keeps old code silently | 6 |
| https://github.com/AppDaemon/appdaemon/issues/2187 | issue, closed not planned | yes | non-app module not reloaded before 4.5 (needed `global: true`) | 6 |
| https://github.com/AppDaemon/appdaemon/issues/877 , /1135 , /1509 | issues, closed | yes | old `from x import y` bindings; "re-initialized not actually reloaded" | 6 |
| https://github.com/AppDaemon/appdaemon/issues/2508 , /2626 | issues, closed fixed | body | dependency bookkeeping bugs (deleted app, new folder) | 6 |
| https://github.com/custom-components/pyscript/blob/2799772243bc3abf6df2c67a3c013e23d427b01e/custom_components/pyscript/__init__.py | code | yes | staleness, cascade, `global_ctx`, retry | 1-5 |
| https://github.com/custom-components/pyscript/blob/2799772243bc3abf6df2c67a3c013e23d427b01e/docs/reference.rst#L195-L222 | docs | yes | documents "other changes are ignored" for single reload | 1, 4 |
| https://github.com/custom-components/pyscript/discussions/428 | discussion | yes | users asked to reload all when a helper decorator left triggers in the wrong context; workaround `global_ctx="*"` | 4, 6 |
| https://github.com/openhab/openhab-core/blob/07007c06d9fc1f03f042c112045f0d3096961e8c/bundles/org.openhab.core.automation.module.script.rulesupport/src/main/java/org/openhab/core/automation/module/script/rulesupport/loader/AbstractScriptFileWatcher.java | code | yes | load, unload, retry rules | 1-3, 5 |
| .../loader/AbstractScriptDependencyTracker.java and .../internal/ScriptEngineManagerImpl.java (same commit) | code | yes | runtime-recorded script-to-library edges, dropped on unload | 2, 3 |
| https://github.com/openhab/openhab-addons/issues/19091 , https://github.com/openhab/openhab-core/pull/4922 | issue closed, PR merged | issue yes; PR description only | dependents held compiled scripts tied to the old library | 6 |
| https://community.openhab.org/t/how-to-reload-all-mainui-rules/161359 | forum | yes (first post and reply) | user wants reload-all after a library edit | 4, 6 |
| https://github.com/promplate/pyth-on-line/blob/9ed0f4df5f7f64576b0121d575ee438582189254/packages/hmr/reactivity/hmr/core.py (and fs.py, tests/py/test_hmr.py) | code | yes | runtime-tracked reactive dependencies | 2, 3, 6 |
| https://github.com/vitejs/vite/blob/744c1c3c6a98234674b51a081467c4c17e16337f/packages/vite/src/node/server/hmr.ts | code | yes (ranges) | dead end or cycle means full reload; on file create, re-process failed-resolve importers | 3, 5 |
| https://github.com/vitejs/vite/pull/16303 , /issues/10663 | PR, issue | search highlight | the missing-file case was a real bug fixed in 2024 | 3 |
| https://github.com/node-red/node-red/blob/3d7a7c4b7432a52189bce4fc53fbdd8b8e281252/packages/node_modules/@node-red/runtime/lib/flows/index.js | code | yes | full / flows / nodes / reload deploy types | 1, 4, 5 |
| https://discourse.nodered.org/t/1-3-4-not-using-modified-class-function-node-in-subflow/45582 | forum | yes | class instance in context keeps old code across deploys | 6 |
| https://github.com/streamlit/streamlit/blob/8726ddc00515e26bd35f4aff904596747ac3f4be/lib/streamlit/watcher/local_sources_watcher.py#L151-L206 | code | yes | evicts all watched modules, comment says why | 4, 6 |
| https://github.com/streamlit/streamlit/issues/9638 | issue, open, relabelled from bug | yes (via search text) | maintainer: redefinition on any edit is expected | 6 |
| https://github.com/phoenixframework/phoenix/blob/5d4037f2bcefd3ccb5afaefbd61382fca1c290b2/lib/phoenix/code_reloader/server.ex#L111-L165 | code | yes | serialized compile; no failure memory | 3 |
| https://mix.hexdocs.pm/Mix.Tasks.Compile.Elixir.html , https://elixir.hexdocs.pm/Module.html | docs | page text | stale = newer mtime and different content; a missing `@external_resource` is still a dependency | 2, 3 |
| https://github.com/ipython/ipython/blob/a81db90e7595cf7d77569088b7afcf9c1ca3d6a6/IPython/extensions/autoreload.py#L273-L342 | code | yes | failed reload keyed by (file, mtime) | 2, 3 |
| https://ipython.readthedocs.io/en/stable/config/extensions/autoreload.html | docs | yes | lists stale-identity caveats (enums) | 6 |
| https://github.com/timholy/Revise.jl/blob/c82917cffb7ea0c4ca98aa0f1f1dea2be7b236b2/docs/src/limitations.md | docs | yes | explicit "no intention of ever fixing" | 6 |
| https://www.home-assistant.io/blog/2022/11/02/release-202211 , https://github.com/home-assistant/core/pull/80282 | blog, PR | search highlight | HA moved automation/script reload to changed-only after a 180-vote complaint | 4 |
| https://github.com/dagster-io/dagster/discussions/14709 | discussion | yes (search text) | Reload restarts the whole code-server subprocess | 4 |

## Patterns Found

### P1. Static import graph, reload upward closure, restart dependent apps
- **Used by:** AppDaemon.
- **How it works:** `ast.parse` over module bodies (top-level imports only). Modified files are closed over importers (`dm.py:dependent_modules`), then mapped to apps. Modules are `importlib.reload`ed in topological order, then apps stopped, then started (`am.py:1093-1190`). Helpers that did not change are not re-executed.
- **Strengths:** no runtime hooks; narrow.
- **Weaknesses:** misses function-level, `try`-nested and dynamic imports (`dep.py:70-74`); history of silent "affects nothing" results (#2381).
- **Example:** https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/app_management.py#L1326-L1390
- **Read:** `am.py`, `dm.py`, `dep.py`, `models/internal/app_management.py`.

### P2. Edges recorded at import time, per unit
- **Used by:** pyscript (imports set on each context), openHAB (script to library file), hmr (name-level reads).
- **How it works:** the importer records what it actually loaded. pyscript `gc:236-305`; openHAB `DT:112`, `SEM:143-146`; hmr `core.py:44-57`.
- **Strengths:** sees function-level and dynamic imports that ran.
- **Weaknesses:** a unit that failed to load may have no recorded edges. openHAB drops them (`SEM:236`). pyscript sidesteps this by retrying every unstored file (P4a).
- **Example:** https://github.com/openhab/openhab-core/blob/07007c06d9fc1f03f042c112045f0d3096961e8c/bundles/org.openhab.core.automation.module.script.rulesupport/src/main/java/org/openhab/core/automation/module/script/rulesupport/loader/AbstractScriptDependencyTracker.java#L88-L100
- **Read:** as listed.

### P3. Give up on narrowing: evict or restart everything
- **Used by:** Streamlit (evict all watched modules), Dagster (restart code-server subprocess), Node-RED "Full" and "Restart Flows".
- **How it works:** Streamlit comment at `local_sources_watcher.py:179-190`: ideally evict the module and its importers, but "determining all import paths for a given loaded module is non-trivial", so it unloads all watched modules.
- **Strengths:** nothing to get wrong in a graph.
- **Weaknesses:** Streamlit users still hit class-identity breaks, since unchanged classes are redefined (#9638, open).
- **Example:** https://github.com/streamlit/streamlit/blob/8726ddc00515e26bd35f4aff904596747ac3f4be/lib/streamlit/watcher/local_sources_watcher.py#L179-L201
- **Read:** that file; Dagster: `secondary:` maintainer's discussion answer.

### P4. Retrying failures

**P4a. Don't record a failed unit, so every later pass retries it.**
- **Used by:** pyscript. A raising load is not stored (`gc:418-425`), and an absent autoload file is forced (`init:686-688`). Any watched `.py`/`.yaml`/requirements event triggers the pass.
- **Strengths:** no bookkeeping; covers "the missing file now exists" for free.
- **Weaknesses:** a persistently broken script re-runs and re-logs on every unrelated save.
- **Read:** `init`, `gc`.

**P4b. Keep a set of "failed to resolve" units and re-process all of them when any file is created.**
- **Used by:** Vite. `importAnalysis.ts:379` adds the importer to `_hasResolveFailedErrorModules`; `hmr.ts:487-490` adds the whole set on a `create` event.
- **Strengths:** one set, no need to know which path would have satisfied the import. Unaffected modules untouched.
- **Weaknesses:** only for unresolved imports.
- **Example:** https://github.com/vitejs/vite/blob/744c1c3c6a98234674b51a081467c4c17e16337f/packages/vite/src/node/server/hmr.ts#L485-L497
- **Read:** those two files.

**P4c. Quarantine the failing file until its mtime changes.**
- **Used by:** AppDaemon (`bad_files`, `am.py:1029`, `dm.py:26-34`), IPython autoreload (`failed[file] = mtime`, `autoreload.py:305,341`).
- **Strengths:** no retry loop or repeated traceback.
- **Weaknesses:** the file that *raised* is not necessarily the file that will be *fixed*. In AppDaemon, by code reading: a `ModuleNotFoundError` marks the importing file bad; a quarantined file is left out of the next graph build (`dm.py:88`), so its edge to the missing helper is gone; creating the helper then maps to no app. Not run; no issue found that confirms it.
- **Read:** `am.py:999-1032`, `dm.py`, `dep.py:112-137`, `autoreload.py`.

**P4d. Retry only when the unit itself changes (accepted or unnoticed limitation).**
- **Used by:** openHAB, hmr (by code reading), Revise (`retry()` is a manual verb, `packagedef.jl:2435`).
- **How it works:** openHAB on failure calls `removeEngine` (`FW:314-319`), which calls `removeTracking` (`SEM:231-236`). Fixing the library then notifies no one; re-save the script. The comment says loading "is re-tried", but the triggers in `FW` are a script file event, a library change (needs tracking), a script engine factory being added, or a start-level change.
- **Read:** `FW`, `SEM`, `DT`; hmr `fs.py`, `core.py:213-227`, `test_hmr.py:353-363` (retry of a missing import happens after touching the importer).

### P5. Separate "restart" from "reload code"
- **Used by:** AppDaemon (`app/restart` vs `app/reload`), Node-RED (deploy types plus "Restart Flows"). pyscript and openHAB have no restart-without-reading-disk verb (none found in code read).
- **Read:** `am.py:598-663,2040-2047`; `api/flows.js:61-75`.

### P6. Serialize, then run whole passes
- **Used by:** AppDaemon (`check_updates_lock`), Phoenix (GenServer "sequential call operation", all waiting callers get the one result).
- **Read:** `am.py:1134`, PHX `code_reloader.ex` moduledoc, `server.ex:111-165`.

### P7. Narrow when safe, fall back to full when the graph says no
- **Used by:** Vite. `propagateUpdate` returns a dead end (no accepting boundary), or a boundary sits in an import cycle, and it sends `full-reload` with the reason in the log (`hmr.ts:699-728, 755-768`).
- **Read:** `hmr.ts:700-896`.

## Answers

### 1. Single-unit reload

| Project | Loads edited code? | Changed shared dependency pulled in? | Cascades to other users? | Restart without new code? |
|---|---|---|---|---|
| AppDaemon `restart_app` | **No.** Re-runs `terminate`/`initialize` on the same object (`am.py:598-600, 651-661`); creates a new one only if none exists | No | No | This is it. In dev mode the file poll reloads changes separately |
| AppDaemon `app/reload` (all, no per-app form) | Yes, app modules | Changed files are picked up in the same pass (`am.py:1326-1350`) | Yes, transitively | n/a |
| pyscript `reload global_ctx=apps.x` | Yes, `x` and the files of its package | **No.** Only the named context is considered changed (`init:663-669`); loaded modules are reused (`gc:245-246`). Docs: "other changes are ignored" | If the named context is itself a module, yes, all importers (`init:695-724`). Otherwise no | None found |
| pyscript `reload` (no arg) | Yes, everything that differs on disk | Yes | Yes, for `modules.*` | None found |
| openHAB (save/touch a script) | Yes, that script (`FW:307-314`) | The script gets a fresh engine, so it re-requires | No; a library save is what cascades (`DT:88-100`) | None found |
| Node-RED "Modified Nodes" | Flow config only, not node package code | n/a | `diffConfigs` marks `linked` neighbours (`util.js:473,774`), but `nodes` stops only changed and removed (`flows.js:470`); `flows` also stops linked and rewired (`flows.js:472`) | "Restart Flows" re-reads storage and does a full restart (`api/flows.js:73-74`, `flows.js:141-147`) |

### 2. Staleness

| Project | Mark | Stored |
|---|---|---|
| AppDaemon | file mtime, per file | `FileCheck.mtimes`; nothing on the app object (`dm.py:26-34, 73-90`) |
| pyscript | `FileSource` (path, text, mtime) plus app config inequality | on each context (`init:684`) |
| openHAB | none; watch event only. Flags `queued`, `loaded` | `ScriptFileReference` (`ScriptFileReference.java:28-31`) |
| hmr | watcher event dirties a reactive node; dependents rerun only for names whose values changed | in-memory signal graph (`core.py:309-319`) |
| Vite | watcher event, graph invalidation | `EnvironmentModuleGraph` |
| Elixir mix | mtime newer and contents differ | compile manifest (docs) |
| Streamlit | mtime, then content hash | per path watcher (`polling_path_watcher.py:112-140`) |
| IPython | mtime | `modules_mtimes`, `failed` (`autoreload.py:183-191`) |
| Node-RED | config object diff | active config in memory |

No project read stores a fingerprint of a unit's whole dependency closure.

### 3. Failed import retry

| Project | What retries it | Missing file later created | Unaffected units |
|---|---|---|---|
| AppDaemon | edit to a file in its graph closure, or its config. Failed apps are `compile_error` and skipped (`am.py:983`). `app/reload` selects only running apps (`am.py:1149`), so it does not retry them (by code reading) | New-file branch exists (`am.py:1360-1390`), but see P4c: by code reading it can miss the case where the importer was quarantined | left alone |
| pyscript | any watched event, or any `reload` | yes (retry of all unstored autoload files) | left alone |
| openHAB | editing/touching the failed script | no (by code reading) | left alone |
| Vite | edit of the file; any file creation for unresolved imports | yes (`hmr.ts:487-490`) | left alone |
| hmr | edit of a file the failed module read; syntax error leaves old code (`core.py:98-99`) | not by itself (by code reading) | left alone |
| Phoenix | next request recompiles everything stale | yes (compiler rescans) | left alone |
| IPython | mtime change of that file; old module stays loaded | n/a | left alone |
| Revise | file change or manual `retry()` | not examined | left alone |

### 4. Reload-all versus changed-only

| Project | Does "reload all" restart unchanged units? | Both offered? |
|---|---|---|
| AppDaemon `app/reload` | Yes, every **running** app (`am.py:1148-1152`). Unchanged helpers are not re-executed | Changed-only is the automatic poll; the service is always all |
| pyscript | default service: **no**; `global_ctx: "*"` or the integration's UI Reload: yes (`init:670-673`; docs L218-221) | yes. Users asked for forced all (discussion #428) |
| openHAB | no reload-all found for file scripts | users wrote their own rule to re-enable every rule (forum 161359) |
| Node-RED | "Full" and "Restart Flows" yes; "Modified Flows/Nodes" no | yes, user picks per deploy |
| HA automations/scripts | no since 2022.11; unchanged ones keep running | changed-only replaced reload-all because of user complaints |
| Streamlit | effectively yes (all watched modules) | no |
| Dagster | yes (subprocess restart) | no |

### 5. Reporting

| Project | Where | Wording found | Says why? |
|---|---|---|---|
| AppDaemon | log only | `Modified Python files: %s`, `Modification affects apps %s`, `New Python files affect apps %s`, `Stopping apps: %s`, `Stopped app '%s'`, `Calling initialize() for X`; DEBUG `Dependent modules: %s`, `Dependent apps: %s`, `Reloading '%s'` (`am.py:1338-1385, 1533-1541, 414, 1004`) | per batch, not per app |
| pyscript | log only; `reload` returns nothing | `Loaded <file>`, `Reloaded <file>`, `Unloaded <file>`, `Failed to load <file>` (`gc:427`, `init:757,778`) | no |
| openHAB | log only | `(Re-)Loading script '{}'`; DEBUG `Library {} changed; reimporting {} scripts...` (`FW:313`, `DT:90`) | only at DEBUG |
| Node-RED | log, editor toast | `Stopping modified nodes`, `Started modified nodes`, `Updated flows` | names no nodes |
| Vite | terminal | `hmr update <files>`, `page reload <file> (<reason>)` (`hmr.ts:763, 787`) | yes for full reload |
| uvicorn-hmr | terminal | `Watchfiles detected changes in %s. Reloading...`, `Reloading module '%s' from %s` (`uvicorn_hmr.py:165,227`) | per module |

Structured per-unit signals: AppDaemon fires `app_terminated` and `app_initialized` events per app in its admin namespace, without a reason (`am.py`, `terminate_app` and `start_app`); Vite pushes the list of updated modules to the browser over its websocket (`hmr.ts:790-794`). No project read returns restarted units and the reason in the response to the reload call. [no source found]

### 6. Mixed generations

| Project | Bug or limitation | Status |
|---|---|---|
| AppDaemon | `from mod import x` kept old binding (#877); app re-initialized, not reloaded (#1135, #1509) | fixed by later dependency work |
| AppDaemon | changed file maps to `set()` apps, so it keeps old code with only an INFO line (#2381) | closed not planned by stale bot; not verified against the current commit |
| openHAB | compiled UI scripts kept references into the old library context: `__wraprequire__ is not defined` (addons #19091) | fixed, core PR #4922 |
| pyscript | triggers created by a helper decorator belonged to the helper's context, so reloading the script duplicated them (#428) | fixed (#457) |
| Node-RED | class instance held in persistent context runs old code after any deploy | user-side; clear context or restart |
| Streamlit | `isinstance` fails after rerun (#9638 open, #6765, #5316 closed) | accepted, documented with workarounds: https://github.com/streamlit/docs/blob/main/content/develop/concepts/app-design/custom-classes.md |
| IPython | reload creates new Enum classes; identity comparison breaks | documented caveat |
| Revise | no tracking of data or implicit binding dependencies ("no intention of ever fixing"); running tasks keep old code | documented |
| hmr | dependents rerun only if they read a changed name; value-equality pruning | by design |

No `isinstance` report turned up for AppDaemon (`gh search issues "isinstance"`, `"isinstance reload"`).

## Anti-Patterns
- **Quarantine keyed on the raising file that also removes that file's graph edges** (AppDaemon, by code reading).
- **Dropping dependency records when a load fails** (openHAB): fixing the dependency no longer retries the dependent.
- **Changed file that affects nothing, reported only at INFO** (#2381).
- **Cascade that misses objects compiled from the old library** (openHAB #19091).
- **A single-unit reload that silently keeps old dependencies** (pyscript documents it; hassette would need to say so if it did the same, or cascade).

## Gaps
- HA custom-integration reload code was not re-read; the "doesn't reload code" point rests on the earlier research in the worktree.
- Dagster and HA changed-only reload rest on prose, not code.
- Homebridge, webpack, Erlang release handling and Neovim reloaders were not read; they are left out.
- Did not run anything, so the three "by code reading" retry claims (AppDaemon, openHAB, hmr) are unconfirmed.
