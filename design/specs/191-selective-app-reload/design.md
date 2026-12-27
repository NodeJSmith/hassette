# Design: Restart Only the Apps That Import a Changed File

**Date:** 2026-12-27
**Status:** built
**Mode:** sketch
**Issues:** #4141
**Prior art:** design/research/2026-12-27-selective-app-reload/prior-art.md, design/research/2026-11-27-helper-module-reload/research.md, design/research/2026-11-28-reload-all-guarantees/prior-art.md

## Summary

An edit to any loaded app file replaces all app code and restarts every running or failed app. Spec 190 (#4527) shipped that as a step and left the seam for this change. Here a refresh replaces only the changed files and the files that import them, directly or through other files, and restarts only the apps among those. In one downstream deployment of 54 apps, 79% of the last 266 app commits would restart 3 apps or fewer.

**Terms**
- **Refresh:** a pass that re-reads the config and compares app files with disk. A file save starts one when automatic reloads are on.
- **Affected file:** one whose content changed, or that imports an affected file. An app is affected when its own file is.
- **Swap:** evicting files from `sys.modules` so the next import reads them again. It used to evict every app file and now evicts the affected ones.

**Where each piece lives**
- **The import graph:** a new `src/hassette/app/import_graph.py`. It takes the source of the app files, from the same read that hashed them, and returns which files are affected by a set of changed ones. It also takes the app roots, the package name and `sys.path`, which decide the names a file can be imported by. It keeps no state and imports nothing it reads. `CodeGeneration` keeps each file's parsed imports beside its hash, so only a changed file is parsed again.
- **What each file was loaded from, and its version:** `CodeGeneration` in `src/hassette/app/loader.py`, which already holds the hashes and owns `swap`. It gains a second set of hashes, for what the last refresh acted on, because every look at the disk overwrites the first set for files that aren't loaded. Without it, a fix would be forgotten if a start or reload of another app noticed it first, or if it was saved while a refresh was stopping apps. A refresh counts a file as changed when the disk differs from either set. Startup's first read fills the second set in. After that only a refresh updates it, to what it read before the stops, and not if the swap failed. The single generation number becomes a number per file. A pass works out the affected files once, before the stops and whether or not they are loaded, and both the plan and the swap use that set. The swap first raises the number of every file in it, then evicts the loaded ones and drops the records of failed imports among them. `version_for` answers with the number of the app's own file, because that file is affected whenever anything it imports is. Reload all raises the number of every configured app's file, hashed or not.
- **Which apps restart:** nothing new. A pass already restarts an instance whose `InstanceInputs.code_version` differs (`src/hassette/core/app_lifecycle/desired_state.py`). `_current_inputs` in `change_reconciler.py` stops assuming that a swap moves every app's version.
- **Why they restarted:** `_log_pass` in `change_reconciler.py`. That file is 731 lines and house-lint fails it past 800, so logging or planning code moves out if it nears the limit.
- **The "newer code on disk" note (D1):** `run_pass` and `_answer` in `change_reconciler.py`, which today set one flag for every request. The flag becomes per app. To set it, only loaded files that differ on disk from what they were loaded from count as changed, and the note goes on each app whose own file those changes affect. The second set of hashes isn't used here: it would report code the app already runs. `NEWER_CODE_NOTE` in `common.py` points to Reload changed.
- **Reload changed in the core (D2):** queued beside Reload all in `PassWork` and `PassQueue` (`change_reconciler.py`), with a public method beside `reload_all` in `handler.py` and `start_stop.py` that raises the same errors, the one for a call from an app's hook included.
- **Hand actions (D2):** the route in `src/hassette/web/routes/apps.py`, `wire/src/hassette_wire/apps.py`, `client/src/hassette_client/client.py`, `src/hassette/cli/commands/app.py`, and beside `frontend/src/components/shared/reload-all-button.tsx` and `frontend/src/components/layout/palette-items.ts`.
- **Deleted:** `AppModuleRecord.files_seen` and the rule that restarts every app while an import is failing (D3).
- **Docs that change:** `docs/pages/web-ui/manage-apps.md` ("Reload All", "When Code Edits Take Effect"), every other page under `docs/pages/` that says a save restarts every app or points to Reload all for a deploy (`grep -rn "Reload all\|reload --all" docs/pages`), the reference pages for the new action (`cli/commands.md`, `web-ui/python-client.md`, `web-ui/api-errors.md`), and "App passes" in `.claude/rules/core-startup.md`. Any `docs/_static/web_ui_*.png` that shows the apps page toolbar is captured again for the new button. #4527 and #4498 haven't been released, so `operating/upgrading.md` describes the final behavior only.

**Replaces parts of spec 190:** D5 (every app restarts on any code change) and the second and third rules of D6. The second said an edit to a file nothing has loaded restarts nothing, even after something imports it. Now an app restarts for a file it imports even if that import hasn't run yet, and an app started by hand on an edited file can restart once more at the next refresh. The third said any file change counts while an import is failing (D3). Its D7 is reopened in D1 below. Spec 190's file is a record and isn't edited.

**Differs from #4141's acceptance criteria:** the issue has a one-app Reload load edits and restart dependents, and wants a reason for each restarted app. D1 and D5 settle both differently. The PR says so, so closing the issue doesn't read as meeting them.

**Out of scope:** restarting apps when a data file they read changes; reloading installed packages; loading new code before stopping the old app (#2481, closed).

## Posture

- **Failure handling:** fail loudly. A broken file fails the apps that import it, and the rest keep running. No rollback.
- **When unsure:** restart an app too many rather than leave one on old code. Document what the graph can't see instead of building around it.
- **Compatibility:** reload behavior changes freely, with no shims. Web API changes only add.
- **Scope:** #4141 as amended here, plus Reload changed (D2). No tracking of data files.
- **Rollout:** ships outright, with no setting to turn it off.
- **Hardening:** project defaults, plus logging which apps restarted and which files caused it (D5).
- **Altitude:** build. One session builds it, and the ledger cites files.

## Decisions

### D1: Does Reload on one app load edited code?

**Situation:** Today Reload (and Start) on one app reruns the code already loaded. If a file on disk is newer, the result says so, and only Reload all or an automatic reload loads the edit (spec 190 D7). #4141 asks for the opposite: Reload loads the app's edits, changed helpers included, and also restarts other apps that use those helpers. Spec 190 turned that down because any edit then restarted every app. Now it would restart only the apps sharing the edited files, so the question is open again.

Loading code for one app has two complications:
- **It can pull in more than you asked for.** Say app A's helper changed. App B uses that helper too, so B's file is read again, and B may import another file that was also edited. To avoid new code running against old, that file has to be loaded as well, along with everything that imports it, and so on.
- **It skips the config.** Reload on one app doesn't re-read `hassette.toml`. New code could then run on old config, which spec 190 D10 rules out.

**Deciding factor:** an action on one app affects one app.

**Options:**
- **A:** Keep it. Reload restarts that app on the loaded code. The "newer code on disk" note now appears only when the app's own file or one it imports has changed.
- **B:** Reload and Start load the app's edits and everything they pull in, and re-read the config.
- **C:** Load the app's edits but restart no other app.

| | A | B | C |
|---|---|---|---|
| Edit an app, press Reload | Old code, and a note | New code | New code |
| Restarts other apps | Never | When they share an edited file | Never |
| Apps stay on matching versions | Yes | Yes | No |
| Puts part of a `git pull` live | No | Yes, the part this app touches | Yes, and can mix versions |
| Added code | Narrower note | Working out what else to load, plus a config read | A second loading path |
| What peers do | AppDaemon `restart_app` | None found | pyscript, for a named script |

**Recommendation:** A, because B turns "reload this app" into a partial deploy whose size you can't see beforehand. D2 can add a clear action for loading edits instead.
**Pick B instead if** you expect Reload to run what you just saved, and other apps restarting along with it is fine. **Pick C instead if** a quick fix to one app matters more than matching versions.
**Reversibility:** easy
**Ratified:** Chose restarting the app on the loaded code over loading its edits with or without a cascade, so an action on one app affects only that app, accepting that Reload can run old code, which the note says when a file that app imports is newer on disk.

### D2: What loads edits by hand?

**Situation:** Without automatic reloads, Reload all is the only way to load edits. It re-reads the config, replaces all app code, and restarts every running or failed app even when nothing changed. Narrowing file saves alone therefore gives nothing to someone who deploys with `git pull` and then a reload. Reload all is on `main` but hasn't been released, so it can still change.

A forced restart is still needed for what the import graph can't see (D4), and for an app that failed for a reason other than its code, such as a device being offline.

**Deciding factor:** a deploy disturbs only what it changed.

**Options:**
- **A:** Leave Reload all as the only action.
- **B:** Add **Reload changed** beside it: exactly what a file save does with automatic reloads on. `hassette app reload --changed`, a button and a command palette entry, and `POST /api/apps/reload` with `changed_only`. None of them asks first.
- **C:** Make Reload all load only what changed, with `--force` for the rest.

| | A | B | C |
|---|---|---|---|
| Deploy of a one-app edit | Restarts every app | Restarts that app | Restarts that app |
| Name matches what it does | Yes | Yes | No: "all" reloads what changed |
| Forced restart of everything | Yes | Yes | Yes, with an option |
| New surface | None | One flag, one button, one palette entry, one request field, one client method and one core method, both named `reload_changed` | One option on each |
| New core code | None | Small: a refresh that returns its results | Small: the same |
| What peers do | AppDaemon | Node-RED (separate deploy types) | pyscript (`"*"` forces all), Home Assistant automations |

Under B, Reload changed applies config edits, refuses an invalid config and lists each app it acted on, as Reload all does. If both are waiting for the same pass, one Reload all serves both.

**Recommendation:** B, because each name says what it does and both needs are covered.
**Pick A instead if** every install that cares about downtime has automatic reloads on. **Pick C instead if** you'd rather have one button, with the forced restart tucked away.
**Reversibility:** hard after release (a public command and API field)
**Ratified:** Chose adding Reload changed beside Reload all over leaving Reload all alone or making it load only changes, so a deploy by hand restarts only what it changed and each action's name says what it does, accepting a second public action to document and support.

### D3: After an import fails, what tries it again?

**Situation:** Today, while any app's import is failing, a change to any app file restarts every app. The fix may be in a file that never loaded, and nothing recorded which file that was. Kept as is, one broken app would switch narrowing off for all the others.

The graph knows more. It holds the names a file imports, whether or not they exist yet, so a failed app is tied to its own file, its helpers, and a helper that hasn't been created.

**Deciding factor:** a broken app doesn't disturb a working one, and the save that fixes it brings it back.

**Options:**
- **A:** Treat failed apps like any other: retry when a file they import changes, appears or is deleted.
- **B:** Retry every app whose import failed on any app-code change. Working apps are left alone.
- **C:** Keep today's rule.

| | A | B | C |
|---|---|---|---|
| Working apps restart while one is broken | No | No | Yes, on every save |
| Fixing the broken file recovers the app | Yes | Yes | Yes |
| Creating the missing helper recovers it | Yes | Yes | Yes |
| Fix is in a file the graph can't link (D4) | Needs Start or Reload | Recovers | Recovers |
| Repeated failures in the log | Only when something relevant changed | On every save | On every save |
| Special-case code | None; deletes some | One rule | One rule and a stored snapshot |
| What peers do | AppDaemon, but it loses track of a broken file's imports | pyscript, on every reload | None found |

Under A, a file with a syntax error has no readable imports, but apps that import it still depend on it, so fixing it retries them.

**Recommendation:** A, because the graph already has the answer and the special case can be deleted.
**Pick B instead if** a failed app that quietly waits for a hand start worries you more than repeated log errors. **Pick C instead if** none of this is worth touching before the release.
**Reversibility:** easy
**Ratified:** Chose retrying a failed app when a file it imports changes, appears or is deleted over retrying it on every save or restarting every app, so a broken app never disturbs a working one and its fix still brings it back, accepting that a fix in a file the graph can't link needs a hand start.

### D4: How hard does the graph look for hidden imports?

**Situation:** The graph reads import statements anywhere in a file, including inside functions, `try` blocks and `TYPE_CHECKING`. Five things stay out of sight:
- **An import by computed name:** `importlib.import_module(f"apps.{name}")`.
- **An import by a name in a string:** `importlib.import_module("apps.helper")`.
- **A package import that relies on someone else:** `import pkg`, then `pkg.helper.X`, when neither this file nor `pkg/__init__.py` imports `helper`. It works only because another file did.
- **An import that passes through code outside the app directories:** an app imports `mypkg.utils`, which imports `mypkg.apps.helper`. The graph reads only app files.
- **A star import of a package that lists names without importing them:** `from pkg import *`, when `pkg/__init__.py` names `helper` in `__all__` but doesn't import it.

An app that uses one isn't restarted when the hidden file changes. Until Reload all or its next relevant edit, it keeps old code if it read the file while loading. If it reads the file while running, it can get the new code or raise `AttributeError`. The one downstream deployment checked uses none of them.

**Deciding factor:** no machinery for a pattern nobody is known to use, as long as there is a documented way out.

**Options:**
- **A:** Import statements only. The docs name the limit and point to Reload all.
- **B:** A, plus names in strings and package attribute reads.
- **C:** B, plus: a file that imports by computed name counts as importing every app file.

| | A | B | C |
|---|---|---|---|
| Hidden import patterns covered | None | Two | Three as written, but not an import through outside code, a star import or an alias for `import_module` |
| Unneeded restarts | Few | Few | That app, on every save, even if it only loads an installed package |
| Extra code to maintain | None | Two more rules | Three more rules |
| What the user sees when it's missed | Old code, or new code or an error if read while running | Old code, more rarely | Old code, rarely |
| What peers do | AppDaemon (reads less), grimp, mypy | Pants and ruff, strings only and opt-in | None found |

**Recommendation:** A, because every tool surveyed stops at or near here, and Reload all is the way out.
**Pick B instead if** you want the cheap cases covered up front. **Pick C instead if** silently running old code is unacceptable even for unusual apps.
**Reversibility:** easy (each rule can be added later)
**Ratified:** Chose reading import statements only over also following strings, attribute reads or computed names, to carry no machinery for patterns nobody is known to use, accepting that an app using one may keep old code, pick up new code without restarting, or raise `AttributeError` until Reload all, which the docs say.

### D5: Where do you see which apps restarted, and why?

**Situation:** A pass logs one line, such as `Updated apps (app code changed): restarted a, b`. With every app restarting, "why" was obvious. Now the useful fact is which file did it. The Reload all response lists each app's outcome without a reason. A file save has no response at all, so the log is the only place for it.

A changed file that affects no app is the case to watch. AppDaemon had a bug where an edit mapped to no apps and only a vague log line hinted at it (#2381).

**Deciding factor:** someone wondering "why did this restart?" or "why didn't it?" finds the answer in one place.

**Options:**
- **A:** The log only. The line names the changed files, and a changed file that restarts no app gets its own INFO line.
- **B:** A, plus the changed files in the response to a hand reload, shown by the CLI and the UI.
- **C:** B, plus a reason for each app ("imports `notify.py`").

| | A | B | C |
|---|---|---|---|
| Covers file saves | Yes | Yes, in the log | Yes, in the log |
| Covers a hand reload | Log | Log and response | Log and response, per app |
| Says which file affected which app | No | No | Yes |
| Added API | None | One list field | One field per app |
| What peers do | AppDaemon, pyscript, Vite | None found | None found |

Many changed files are cut to the first few and a count.

**Recommendation:** A, because it covers both ways a reload starts, and the response still lists the apps.
**Pick B instead if** you deploy from the CLI and want the files in its output. **Pick C instead if** you expect to ask "why this app?" often.
**Reversibility:** easy (the fields can be added later)
**Ratified:** Chose the log over also listing changed files or per-app reasons in the response, so one place answers why an app did or didn't restart for saves and hand reloads alike, accepting that a hand reload's output doesn't name the files.

## Assumed

- **Evicting only the affected files works.** Importers get the new code, and an unchanged helper keeps its module, so untouched apps and restarted ones share its classes. Evidence: "Probe" in the prior-art brief.
- **Every file depends on the `__init__.py` of each package above it.** Without that, an edited `__init__.py` never runs again while one of its submodules stays loaded. Evidence: the same probe.
- **`from pkg import name` counts as importing both `pkg` and `pkg/name.py`.** Evidence: the import-graph survey, Q1 (mypy does this; tools that pick one miss cases).
- **The graph is keyed by resolved file, and evicting a file evicts every module name it was loaded under.** Its names are its path below every `sys.path` entry that contains it, plus its path below each app directory under the package named after `apps.directory`. Hassette puts the apps directory, each app's `app_dir` and their parents on `sys.path`, and an install can add higher ones, such as `src/` for an editable install. So one file can load as `helper`, `apps.helper` and `mypkg.apps.helper`, and `apps.foo` can be a file in another app's `app_dir`. A helper that is a link loads under the link's name. Evidence: `ensure_on_sys_path` calls and `app_code_modules` in `src/hassette/app/loader.py`; `ensure_namespace_package` in `src/hassette/app/module_setup.py`.
- **Imports resolve against the files on disk now plus the ones known before, under every name a file can be imported by.** That covers files that were added, deleted or moved. Evidence: import-graph survey, Q3.
- **The graph on disk is enough.** A loaded file whose imports differ from disk has itself changed, so it is already affected. Evidence: `CodeGeneration.hashes` (`loader.py`) holds what each loaded file was imported from.
- **A swap evicts affected files whether or not their app is running,** so a stopped app starts on current code. A hand-stopped app stays stopped. Evidence: spec 190 D3 and D5.
- **Reload all still evicts everything and restarts every running or failed app,** whatever the graph says. It moves every app's version, including an app whose file is missing or links outside the app directories and so is never hashed. Evidence: `run_pass` in `change_reconciler.py`; D2 decides only what is added beside it.
- **The order inside a pass doesn't change:** every stop, then the swap, then the first start. Evidence: spec 190 D8.
- **Parsing is cheap enough off the event loop.** 300 files took 344 ms, and an unchanged file needn't be parsed again. Evidence: import-graph survey, "Cost note".
- **Module-level state now survives in files that aren't affected.** Until now each swap reset all of it. If an unchanged helper keeps a list that apps add to when imported, a reloaded app adds itself twice. The docs must say so and point to Reload all. Evidence: `test_a_swap_discards_module_state` in `tests/integration/test_app_pass.py` pins today's behavior.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- The request queue moved from `change_reconciler.py` to a new `pass_queue.py`: adding Reload changed pushed the file toward the line limit, and the queue was the self-contained part.
- A file's number is the number of the last swap it was part of, not a count of its swaps: an app file that is a link and is pointed at a new target each deploy would otherwise repeat a version and not restart.
- A file's record includes every path that leads to it, through links to files and directories, so an import by a link's name counts and pointing a link elsewhere is a change.
- An `__init__.py` added to a namespace package makes the swap evict the namespace too: the graph already ties the package's files to it, and it would never run otherwise, even after Reload all.
- `ReloadAllResponse` and `ReloadAllCounts` became `ReloadResponse` and `ReloadCounts`: both reload actions return them, and they haven't been released.
- An app directory that is no longer current, because the config dropped it or a link moved, counts as deleted, and what Hassette added to the import paths for it comes off. The user chose this at the ship-time challenge. A deploy that points `apps.directory` at a new release through a link otherwise kept running the old release while it stayed on disk.
- A swap also evicts a module by the path it was imported from, not only by the file that path leads to now. The user chose this at the ship-time challenge: a deleted link otherwise left its module loaded.
- `--changed` exits 1 only for the apps it acted on, and the docs say so. The user chose this at the ship-time challenge over also reporting apps that had already failed.
- With both Reload changed and Reload all waiting, the log says "reload all"; Reload changed alone logs "reload changed" beside the changed files.

## Addendum
