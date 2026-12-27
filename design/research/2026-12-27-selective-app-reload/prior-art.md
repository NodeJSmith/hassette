---
topic: "Reloading only the apps that import a changed file (#4141)"
date: 2026-12-27
status: Draft
---

# Prior Art: Selective App Reload

## The Problem

Any edit to loaded app code replaces all of it and restarts every app. #4141 narrows that to the apps that import the changed file, directly or through other modules. The risk is a missed dependency: the app keeps running old code and nothing says so. An extra dependency only costs an extra restart.

This brief covers what the earlier ones left open: how far to trust a static import graph, what marks an app out of date, what retries a failed import, what reloading one app should load, and what "reload all" should restart. Earlier: `2026-11-27-helper-module-reload/`, `2026-11-28-reload-all-guarantees/`, `2026-12-26-app-desired-state-reconcile/`.

The per-project evidence, with permalinks, is in two files beside this one: `survey-reload-behavior.md` and `survey-import-graphs.md`.

## How We Do It Today

- `CodeGeneration` (`src/hassette/app/loader.py`) hashes every app-code file before it is imported and compares hashes on each refresh. A difference in any loaded file evicts all app modules.
- `version_for(app_key)` returns one number for every app. Spec 190 D5 left it as the place to narrow.
- Reload on one app reruns the loaded code and notes when disk is newer (spec 190 D7). Reload all restarts every running or failed app, even when nothing changed.
- While any import is failing, a change to any app file restarts every app (spec 190 D6).

## What narrowing saves (measured 2026-12-27)

One downstream deployment: 54 configured apps in 83 files. Today's import graph was applied to its last 266 commits that touched app code still present.

| Apps a commit would restart | Share of commits |
|---|---|
| 1 or fewer | 58% |
| 3 or fewer | 79% |
| 10 or fewer | 93% |

The two widest helpers reach 38 and 26 apps, but 59 of the 83 files reach only one. That corrects the November brief, which judged the gain small from those two helpers alone. The deployment has no dynamic imports and no app imports nested in functions. A pull that brings several commits restarts more than one commit's share.

## Probe: evicting only some modules (observed 2026-12-27)

- Evicting a changed file and its importers gives each of them the new code. An unchanged helper keeps its module, so the classes it shares with untouched apps stay the same object.
- **A file must also depend on the `__init__.py` of every package above it.** With `pkg/__init__.py` evicted and `pkg.sub` still loaded, importing `pkg.sub` returns the cached module and never runs the new `__init__.py`.
- A file that only says `import pkg` and reads `pkg.helper.X` as it loads stays on old code when `helper` changes, unless the graph covers that case.

## Patterns Found

### 1. Restart the changed units and their importers
- **Used by:** AppDaemon, pyscript, openHAB (scripts and their libraries), Home Assistant automations and scripts (changed ones only; they have no imports).
- **How it works:** AppDaemon parses imports and closes over importers. pyscript and openHAB record what each script loaded. Home Assistant compares each automation's config and leaves equal ones running, since 2022.11, after a request with over 180 votes that every edit reset all automations.
- **Strengths:** an edit doesn't reset the timers and state of unrelated apps.
- **Weaknesses:** a missed edge is silent. AppDaemon reads only top-level imports, and #2381 reports a change that mapped to no apps and left old code running.
- **Example:** https://www.home-assistant.io/blog/2022/11/02/release-202211
- **Read:** AppDaemon `app_management.py`, `dependency.py`, `dependency_manager.py`; pyscript `__init__.py`, `global_ctx.py`; openHAB `AbstractScriptDependencyTracker.java`; the Home Assistant release notes (its code: `2026-12-26` brief, B2).

### 2. Replace everything
- **Used by:** Streamlit, Django, werkzeug, Dagster; Vite when its graph can't answer.
- **How it works:** Streamlit unloads every watched module because finding importers is "non-trivial".
- **Strengths:** nothing to miss.
- **Weaknesses:** every edit costs a full restart.
- **Read:** Streamlit `local_sources_watcher.py`; Django `autoreload.py`; Vite `hmr.ts`. Dagster is `secondary:` (a maintainer's answer).

### 3. Offer "what changed" and "everything" as two actions
- **Used by:** pyscript (`reload`, or `global_ctx: "*"` for all), Node-RED (Modified Nodes, Modified Flows, Full, Restart Flows).
- **How it works:** the default pyscript reload compares disk with what each script was loaded from and reloads the differences. `"*"` forces the rest.
- **Strengths:** a deploy disturbs little, and a forced reload remains for state the graph can't see.
- **Weaknesses:** two actions to explain.
- **Read:** pyscript `__init__.py` L663-692, docs `reference.rst` L195-222; Node-RED `flows/index.js`.

### 4. Reloading one unit leaves other changes alone
- **Used by:** AppDaemon `restart_app` (loads no code), pyscript `global_ctx=<name>` ("other changes are ignored").
- **How it works:** neither loads a changed helper along with the named app. pyscript does cascade when the named thing is itself a module.
- **Weaknesses:** pyscript's version runs the new script against old helpers, and documents it.
- **Read:** AppDaemon `app_management.py` L598-663; pyscript as above.

### 5. Retry a failed load
- **Used by:** pyscript retries every failed script on each reload. Vite retries every importer with an unresolved import when any file is created. AppDaemon waits for the failing file to change.
- **Weaknesses:** two peers lose the link between a failure and its fix, by code reading: AppDaemon drops a failed file from its graph, and openHAB drops a failed script's library records. Creating the missing helper, or fixing the library, then retries nothing.
- **Read:** pyscript `global_ctx.py` L418-425; Vite `hmr.ts` L483-498; AppDaemon `dependency_manager.py` L78-92; openHAB `AbstractScriptFileWatcher.java`, `ScriptEngineManagerImpl.java`. None of it was run.

### 6. Read imports from the source, and accept what that can't see
- **Used by:** ruff, grimp, tach, Pants, gazelle, mypy.
- **How it works:** every import statement at any depth becomes candidate names, which resolve to files.
- **Weaknesses:** none follows an import whose name is computed at runtime. They ignore it, document it, or let the user declare it. None falls back to "depends on everything".
- **Read:** listed per tool in `survey-import-graphs.md`.

## Anti-Patterns

- Dropping a failed file from the graph (pattern 5).
- Taking `from pkg import name` as either a submodule or an attribute. For invalidation it has to count as both, as mypy does.
- Recording imports at runtime through `sys.meta_path` or the `import` audit event. Both see only a module's first importer (observed in a probe).

## Gaps

- Nothing was run except the CPython probes, so the AppDaemon and openHAB retry gaps are unconfirmed.
- No peer's reload call returns which units restarted and why. They log it.

## Relevance to Us

- **The graph can also own the retry rule.** If a file's dependencies are kept as names and resolved against the files on disk, a failed app depends on its broken helper, and on a missing one once it exists. The special case that restarts every app while an import is failing can go.
- **No per-app fingerprint is needed.** No reload peer stores one. Evicting a file's importers always includes the app's own file, so a number per file is enough.
- **A manual "load what changed" is the piece peers have and we lack.** Without automatic reloads, narrowing alone changes nothing for a deploy, because Reload all restarts everything by design.
- **Loading code from a one-app Reload costs more here than in peers.** Hassette keeps apps on matching versions and never runs new code on old config (spec 190 D7, D10), and a one-app Reload reads no config.

## Recommendation

1. Build the graph from import statements at any depth, keyed by file, and document computed imports as a limit. Peers do no more.
2. Let the graph decide what retries, and drop the restart-everything-while-failing rule.
3. Make the manual deploy action load what changed, and keep a forced restart of everything beside it.
4. Keep Reload on one app as a restart on loaded code.
5. Log the restarted apps and the files that caused it.

## Sources

Permalinks, with whether each was opened, are in the two survey files. Checked again for this brief: pyscript, AppDaemon, Vite and Node-RED source at the commits the surveys name, and the Home Assistant 2022.11 release notes.
