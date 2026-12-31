# Design: Reconcile Apps Against Desired State

**Date:** 2026-12-26
**Status:** built
**Mode:** sketch
**Issues:** #4527, #4057
**Prior art:** design/research/2026-12-26-app-desired-state-reconcile/prior-art.md, design/research/2026-11-28-reload-all-guarantees/prior-art.md

## Summary

Today a file-watcher event reloads `hassette.toml`, diffs the config before and after, sorts the result into `ChangeSet` buckets, and applies it once. A diff that isn't applied is lost, "the user stopped this" is guessed from a missing registry entry, per-app locks stand in for state, and each app re-imports only its own file. PR #4525 built reload-all on this and was closed after two review rounds kept landing on those four points.

This change replaces it with a **pass**: work out which app instances should be running and on what inputs, compare that with what is tracked, then stop, swap code and start whatever differs. A pass is safe to repeat. Watcher events, bootstrap, and web/CLI start, stop and reload all go through it, one pass at a time.

**Terms**
- **Inputs:** what an instance was built from: its own config block, the manifest fields that pick its class and store, and the code generation (D1).
- **Generation:** one import of all the app code. Swapping it evicts every app-code module, so the next import of each one is fresh (D5).
- **Intent:** a stored record that the user started or stopped an app or instance by hand (D2).
- **Refresh:** re-reading the config and checking app files on disk. Not every pass refreshes (D7).

**Where each piece lives**
- **Applied inputs:** a field on `InstanceEntry` in `src/hassette/core/app_lifecycle/registry.py`, which already holds each instance's status and error.
- **Intent:** `AppRegistry`, next to `_debug_capture`, which already holds user-set state that outlives an instance entry.
- **The pass and its request queue:** `src/hassette/core/app_lifecycle/change_reconciler.py`, which already owns reconciling. Its mixin loses the diff code. It also knows which apps the running pass is starting or stopping, which D15's check reads when a request is made. The task that runs passes is `AppHandler`'s serve task in `handler.py` (D8). `start_stop.py` keeps the stop and create bodies, and its public start, stop and reload methods become requests to the pass.
- **Callers and helpers that change with it:** `service.py` (locks, pre-release queue, `should_auto_reconcile`, `bootstrap_apps`), `config_state.py` (`_fold_unblocked_apps_into_changes`), `factory.py` (sibling-class reuse, and D12's failure marking), `src/hassette/web/routes/apps.py` (the busy check), and the CLI and UI files that show D7's note.
- **Docs that change:** `web-ui/manage-apps.md`, `web-ui/api-errors.md`, `web-ui/python-client.md`, `core-concepts/apps/configuration.md`, `core-concepts/configuration/index.md`, `getting-started/home-assistant-integration.md` (its warning says an edit restarts a stopped app), `getting-started/docker/troubleshooting.md`, `getting-started/docker/dependencies.md`, `web-ui/health-endpoints.md`, `core-concepts/configuration/snippets/file_discovery.md`, `core-concepts/apps/lifecycle.md` (D15), `cli/commands.md`, `troubleshooting.md` and `operating/upgrading.md`, all under `docs/pages/`. `src/hassette/config/hassette.dev.toml` and `hassette.prod.toml` set the key D13 removes, so it goes from them too.
- **Test reset:** `reset_app_handler` in `src/hassette/testing/_reset.py` stops every app and bootstraps again. `clear_all` therefore also drops the intent records, and `bootstrap_apps` becomes a request to the pass, so a reset doesn't bypass the serve task.
- **Generation, file fingerprints and eviction:** `src/hassette/app/loader.py`, which already owns module records and is the only code that removes app modules.
- **Startup import:** `src/hassette/app/precheck.py`, without its refusal (D13, D14). The refusal itself is caught and raised in `src/hassette/core/startup_tasks.py`; its setting, error and exit code are also in `server.py`, `cli/commands/run.py`, `exceptions/apps.py`, `exceptions/__init__.py` and `config/config.py` under `src/hassette/`, and in `hassette.schema.json`.
- **Deleted:** `change_detector.py`, `PendingReconciliation` in `common.py`, the per-app locks in `key_lock.py`, and every `force_reload` parameter (D13).

**Out of scope**
- The manual **Reload all**: its route, client method, CLI flag, UI button and per-app result. That is #4498, the next PR, and it becomes a refreshing pass that marks every tracked instance out of date.
- Reloading only the apps that import a changed file. That is #4141, which follows #4498.
- Adopting only the app-facing part of a reloaded config (#4524).
- Retiring the rows of configured apps that aren't running (#2781).

**Release hold:** this PR, #4498 and #4141 ship in one release, so D5's restart of every app on every save and D7's missing way to load code never reach users on their own. Nothing automated keeps the three together, because a release PR contains whatever is on `main`. Merge release PR #5135 (0.72.0) before this PR merges, then leave the next release PR unmerged until #4498 and #4141 are on `main`.

## Posture

- **Failure handling:** fail loudly. A failed import puts the apps that need it in `FAILED`, and every other app runs. No rollback and no automatic retries. An invalid `hassette.toml` keeps the running config.
- **Compatibility:** internals and reload behavior break freely, with no shims. Web API changes are additive where possible, and a behavior change gets a changelog entry.
- **Scope:** the #4527 rework, including watcher reloads that pick up helper edits. The manual Reload all stays in #4498 as the next PR.
- **Rollout:** ships outright. No flag, and the old path is deleted in the same PR.
- **Hardening:** project defaults, plus one INFO line per pass that changed something, saying what and why.
- **Altitude:** build. One session builds it, and the ledger cites files.

## Decisions

### D1: How does a pass tell that an instance is out of date?

**Situation:** `handle_change_event` copies the manifests, reloads the config and diffs the two (`change_reconciler.py:302-361`). The diff exists only during that call, so a change that arrives before bootstrap needs a queue, a merge step and a replay, and a refused reload is forgotten. Nothing asks whether a running app matches the config.

**Deciding factor:** repeating a pass is safe, and a missed one is caught by the next.

**Options:**
- **A:** Each tracked instance keeps the inputs it was built from, and a pass compares them with the current ones.
- **B:** Keep diffing two configs, but hold on to the old one until its diff has been applied.

| | A | B |
|---|---|---|
| A change that was refused or missed | Found by the next pass | Found if the old config was kept correctly |
| Changes before bootstrap | No special case | Still needs a held baseline |
| One app applied, another not | Tracked per instance | One baseline can't say |
| New state | One field per instance | One config copy |
| What peers do | pyscript, HA automation reload, kubelet | AppDaemon, supervisord, Node-RED (per command) |

A failed instance keeps its inputs too. A pass retries it only when they change or the user asks. A config edit to another app therefore never retries it, while a new generation does, because the code is one of its inputs (D5). Most peers retry on a change or a request too; pyscript retries a failed load on every reload. The refusal of an instance flagged needs-restart (see Assumed) is logged when its inputs change, not on every pass: logging it stores the new inputs on the entry, which nothing else reads because the instance is never recreated.

**Recommendation:** A, because it makes a pass repeatable and removes the pre-bootstrap queue instead of moving it.
**Pick B instead if** keeping `AppChangeDetector` and its tests matters more than losing the special cases.
**Reversibility:** easy (internal)
**Ratified:** Chose comparing each instance's stored inputs over holding a config baseline, to make every pass repeatable and drop the pre-bootstrap queue, accepting one more field on every tracked instance.

### D2: What does hassette store when a user starts or stops something by hand?

**Situation:** Nothing is stored. A stopped app is a missing registry entry, the same as one that never started. A pass that compares against config also has the opposite problem: an app the user started by hand although its config says `enabled = false` would look wrong and be stopped. The docs promise that such a start lasts until Hassette restarts (`docs/pages/core-concepts/apps/configuration.md:33`).

**Deciding factor:** no start or stop decision has to guess what the user wanted.

**Options:**
- **A:** A record per app and per instance that says "run" or "stopped". The instance's record wins over the app's, and the app's wins over config. An action on the whole app clears its instances' records.
- **B:** Only a "stopped" record, per instance.
- **C:** Only a "stopped" record, per app.

| | A | B | C |
|---|---|---|---|
| Hand-started `enabled = false` app survives a pass | Yes | No, or a special case | No, or a special case |
| Stopping one instance of several | Yes | Yes | No |
| Instance added to a hand-stopped app stays off | Yes | No, it starts | Yes |
| States to reason about | Run, stopped, none, at two levels | Stopped or none | Stopped or none |
| What peers do | None found with both levels | Docker, pm2 (per process) | AppDaemon, NetDaemon (one instance per app) |

With no record, config decides: a disabled or removed app stops, and an `autostart` app starts. `autostart = false` never stops anything. It only means an instance that isn't tracked isn't started, so turning it off on a running app leaves the app running, as the docs describe it. One thing changes for such an app: an instance added or renamed in config isn't tracked, so it doesn't start until the user starts it. Today it starts, because the app as a whole is tracked. The `--app` filter beats every record. A start, stop or reload an app requests through `app_handler` counts as made by hand and writes the same records.

A hand stop that fails leaves its instance `FAILED`, and later passes leave it alone, so an unrelated save never clears the failure. It goes when the user acts on it, or when the app or instance is disabled or removed. A refused stop of an instance flagged needs-restart is likewise not tried again on every pass.

**Recommendation:** A, because hand-starting a disabled app is documented behavior and only a "run" record keeps it.
**Pick B instead if** hand-starting a disabled app should stop being supported. **Pick C instead if** per-instance stops needn't survive a config edit.
**Reversibility:** easy (in memory, internal)
**Ratified:** Chose run/stopped records at app and instance level over a stopped-only record, to keep hand-started disabled apps running and hand-stopped ones off without guessing, accepting three states at two levels, and that an unexpected error between a pass's stops and starts can leave an app whose `autostart` was turned off while it ran stopped until someone starts it.

### D3: What brings a hand-stopped app back?

**Situation:** Today, editing a stopped app's own file or its config starts it again if it has `autostart = true`. #4525 kept that for file edits. Someone who stopped a misbehaving app and then edits it may want it back, or may still be working on it.

**Deciding factor:** hassette never restarts something you stopped.

**Options:**
- **A:** Only a hand start or reload of it, or changing its `enabled` setting.
- **B:** A, plus an edit to its own file or config.

| | A | B |
|---|---|---|
| Stop, edit, save | Stays stopped until you press Start | Starts on save |
| Helper edit or reload-all | Stays stopped | Stays stopped |
| Rule in one sentence | "It stays stopped until you start it" | Needs to say which edits count |
| Needs per-app file tracking | No | Yes, which D5 otherwise removes |
| What peers do | Docker, HA, NetDaemon; pm2 stops watching the file too | AppDaemon; supervisord on config edits, with a complaint open since 2013 |

Changing `enabled` in either direction drops the app's records, both "stopped" and "run", because the user has stated what they want again. Removing an app or instance from config drops its records too. A pass that skips a hand-stopped app whose inputs changed says so in the log, once per change: logging it stores the new inputs on the record.

A stopped app has no tracked instance to compare against, so each record stores the `enabled` value and the inputs that were current when it was written. A refreshing pass updates the config first, then drops every record whose `enabled` value no longer matches, and only then writes the records for the requests it is serving. A stop that arrives along with a config change is therefore never erased.

**Recommendation:** A, because it's one rule, and it's what peers with a durable stop do.
**Pick B instead if** your dev loop is stop, edit, save, and you want the save to start the app.
**Reversibility:** easy
**Ratified:** Chose a hand start, a hand reload or an `enabled` change over also counting file and config edits, so hassette never restarts something the user stopped, accepting that stop, edit, save no longer starts the app.

### D4: Does a hand stop survive a Hassette restart?

**Situation:** Today it doesn't: every `autostart` app starts at boot. Config can already say it permanently, with `enabled = false`.

**Deciding factor:** no new stored state while config can already express it.

**Options:**
- **A:** Records last until Hassette restarts.
- **B:** Save them in `hassette-state.db`.

| | A | B |
|---|---|---|
| Restart after stopping a misbehaving app | It starts again | It stays stopped |
| A stop you forgot about | Cleared by the next restart | Stays off until someone notices |
| Permanent off-switch | `enabled = false` | Two places can turn an app off |
| Added work | None | A table, a load step before bootstrap, a UI cue that it's held off |
| What peers do | AppDaemon, supervisord | Docker `unless-stopped`, HA, NetDaemon |

**Recommendation:** A, because it matches today's documented behavior, and B can be added later without changing the model.
**Pick B instead if** an app you stopped coming back after a reboot has bitten you.
**Reversibility:** easy (B can be added later)
**Ratified:** Chose keeping records in memory over saving them in `hassette-state.db`, to add no stored state while `enabled = false` already turns an app off for good, accepting that a restart starts a hand-stopped `autostart` app again.

### D5: When app code changes, which apps restart?

**Situation:** Today a save re-imports one app's own file and restarts that app. A helper edit does nothing until Hassette restarts. An app that imports another app's module keeps the old copy. 43 of one downstream app's last 79 code commits touched only one app's own file, and the rest touched helpers or several apps (`design/research/2026-11-27-helper-module-reload/research.md`).

**Deciding factor:** every app runs the same version of the code, with nothing to classify.

**Options:**
- **A:** Any change to loaded app code swaps the whole generation and restarts every tracked app.
- **B:** An edit to an app file nothing else imports restarts only that app. Anything else swaps the generation. (#4525's design.)
- **C:** Restart only the apps that import the changed file, directly or through other modules (#4141).

| | A | B | C |
|---|---|---|---|
| Helper edit takes effect | Yes | Yes | Yes |
| Saving one app's file | Restarts every app | Restarts that app | Restarts that app and its importers |
| Import analysis to maintain | None | Reads import statements; needed four corrections in #4525 | A full import graph |
| Can apps end up on mixed versions | Only by starting code that isn't loaded yet (D7) | If the analysis misses an import | If the graph misses an import |
| Cost for 60 instances | Estimated 3 to 5.5 s with no listeners per save, on today's one-after-another path; D8 starts apps concurrently | That, on helper edits only | Depends on the file |
| What peers do | Streamlit | None found | AppDaemon, pyscript |

The cost of A falls on editing with automatic reloads on: every save restarts every app, including their timers and in-memory state. `hassette run --app <key>` limits a dev run to the apps being worked on. A stopped app has no instance to restart, and its next start uses the current generation. Code that isn't loaded yet is read from disk at that moment, so an app whose code was never loaded can get newer files than the helpers already in memory (D7).

C is planned as #4141. A is the step it builds on, so the build keeps the seam. One place decides which modules to evict and which instances that makes out of date, and the code part of an instance's inputs is a value per app, which under A happens to be the same for every app. #4141 then narrows both without touching the pass.

**Recommendation:** A, because it removes the classifier, `force_reload` and the mixed-version cases together, and C can still be added on top as a narrower restart set.
**Pick B instead if** you often edit with every app running and the full restart would get in the way. **Pick C instead if** you'd rather build the graph now than find out whether A hurts.
**Reversibility:** easy (the restart set is one step of the pass)
**Ratified:** Chose swapping the whole generation and restarting every tracked app over classifying imports or building an import graph, so every app runs one version of the code, except when a start or reload has to import code that isn't loaded yet, accepting that each save with automatic reloads on restarts every app until #4141 narrows it, before the milestone's release.

### D6: How does a pass know that code changed?

**Situation:** Today it trusts the paths in the watcher's event. Paths are lost when an event is refused or arrives before bootstrap, and a directory-level event names no files. App modules carry a content hash, but helpers carry nothing.

**Deciding factor:** the answer comes from disk, so a lost event can't lose a change.

**Options:**
- **A:** Hash every app-code file just before a generation's first import, and compare with disk on each refresh: the loaded files, or all of them if an import failed.
- **B:** Mark the code changed when an event names a `.py` file, and keep the mark until a pass swaps the generation.

| | A | B |
|---|---|---|
| Missed or directory-only event | Caught by the next refresh | Missed |
| A save that changes nothing (`touch`, a branch switched and back) | No restart | Restarts everything |
| A scratch or test file nobody imports | No restart, unless an import is failing (below) | Restarts everything, unless filtered |
| Edits before bootstrap | Caught by the bootstrap pass | Needs the mark kept from startup |
| Cost | Hashing every app-code file per refresh, off the event loop | None |
| What peers do | pyscript (source text), AppDaemon and Django (mtime) | uvicorn, watchfiles |

Three rules make A safe:
- A file is hashed before it is imported, so a save that races the import causes one extra reload, never a missed one. Python imports helpers on its own while an app's file runs, so the hashes are taken for the whole apps tree before the first import, not per file as each one loads.
- Only files the generation has loaded count, so editing an unloaded file restarts nothing, then or after something later imports it. Files that aren't loaded yet are hashed again on each refresh, and before a start or reload imports anything.
- If any import failed in this generation, a change to any app-code file counts, added and deleted files included, because the fix may be in a file that never loaded.

**Recommendation:** A, because D5 makes a false "changed" expensive, and A only reports real changes.
**Pick B instead if** you'd accept a full restart on every `.py` save to avoid the hashing.
**Reversibility:** easy
**Ratified:** Chose hashing the whole apps tree before the first import and comparing the loaded files with disk over trusting event paths, so a lost event can't lose a change and only real changes restart apps, accepting a hash of every app-code file on each refresh.

### D7: What does Reload on a single app do?

**Situation:** The Reload button, `hassette app reload` and Home Assistant's reload button re-import the app's own file if it changed, or if its last import failed. With D5, new code arrives only as a whole generation. In production there is usually no watcher, so the files on disk may be a `git pull` that isn't meant to go live yet.

**Deciding factor:** an action on one app affects one app.

**Options:**
- **A:** Restart that app on the code already loaded. If files on disk are newer, say so in the result.
- **B:** If any loaded file changed, swap the generation and restart every app. Otherwise restart that app.
- **C:** Keep re-importing the app's own file.

| | A | B | C |
|---|---|---|---|
| Affects only the named app | Yes | No, when any file changed | Yes |
| Picks up an edit to the app's file | No, says so | Yes | Yes |
| Deploys a pulled tree by surprise | No | Yes | Partly |
| Every app on one version | Usually; the note says when not | Yes | No |
| Recovers an app whose own file failed to import | Yes, see below | Yes | Yes |
| Recovers an app that imports but fails to start, once its file is fixed | No, needs Reload all (or a save, with automatic reloads on) | Yes | Yes |
| What peers do | AppDaemon `restart`, HA config-entry reload | None found | pyscript, plus importers |

Under A:
- A module whose import failed isn't in the generation, so Start and Reload try it again from disk. A fixed typo in the app's own file, or in a helper that failed to import, therefore still recovers.
- A module that imported counts as loaded even when its app then failed: `on_initialize` raised, or the class was missing or invalid. With automatic reloads on, saving the fix swaps the generation and recovers the app (D5). Without them, Reload runs that same code again with the "newer code on disk" note, so the fix needs Reload all or a Hassette restart. Today `hassette app reload` alone recovers such an app (`docs/pages/web-ui/manage-apps.md`, "What Reload Re-imports"), so the docs and the changelog entry say this changed.
- Importing code that isn't loaded yet is allowed even when loaded files no longer match disk. The app may then fail with an import error or run against older helpers until the next Reload all or restart, and the note says so.
- Start and Reload both show the "newer code on disk" note. It uses the outcome's existing `reason` field. Today neither the CLI nor the UI shows a reason on a success (only `--json` has it), so both start to: `run_app_action` in `src/hassette/cli/commands/app.py` and `performAction` in `frontend/src/components/shared/action-buttons.tsx`.
- Start, Stop and Reload never re-read `hassette.toml`, as today. For the note, Start and Reload compare the loaded files with disk, and never swap the generation. Only a watcher event, the first pass after bootstrap is released (D11) and later Reload all refresh.

Until #4498 lands, an install without the watcher has no way to load an edit to working code short of a restart. Today it can for an app's own file. The release hold in the Summary covers that gap.

**Recommendation:** A, because "Reload this app" restarting 60 apps, or deploying a half-finished pull, would be a nasty surprise, and Reload all is the action that loads code.
**Pick B instead if** you want the existing button to deploy code without waiting for #4498. **Pick C instead if** a quick single-file fix in production matters more than every app sharing one version.
**Reversibility:** easy
**Ratified:** Chose restarting the app on the loaded code, with a note when disk is newer, over swapping every app's code or re-importing one file, so an action on one app affects only that app, accepting that #4498 must ship in the same release because nothing else loads new code by hand, that a fix to an app that imported but failed to start needs Reload all, and that importing code that isn't loaded yet can run it against older helpers, which the note shows.

### D8: Does a pass wait for apps to finish starting?

**Situation:** Today each app has its own lock, held through `on_initialize`, which may take up to 20 seconds (`app_startup_timeout_seconds`). Bootstrap starts apps concurrently. A reload starts them one after another. #4525's rule for how long its shared lock was held changed three times.

**Deciding factor:** nothing else touches an app while it is half started.

**Options:**
- **A:** One pass at a time. A pass ends when every app it started has finished starting or failed. Within it, apps start concurrently.
- **B:** A pass ends once the instances are created, and they finish starting on their own.
- **C:** Keep per-app locks, plus one lock for generation swaps.

| | A | B | C |
|---|---|---|---|
| Slow app delays other actions | Yes, but bounded (below) | No | Only when a swap is waiting |
| Stop or reload of an app that is still starting | Can't happen | Every path must handle it | Waits on that app's lock |
| Locks | None | None | Two kinds, with an order between them |
| Gap during a full restart | The slowest app, not the sum | Same | Same if starts run concurrently |
| What peers do | AppDaemon (one lock, but serial and with no timeout) | HA automations, kubelet | HA config entries |

Stops of different apps run concurrently too, as they do at process exit. The longest a pass can hold others up is about one stop deadline (`entry_deadline_seconds`), plus a startup timeout and another stop deadline for each instance of the app with the most instances. The instances of one app start in turn, as today, and one that fails to start is shut down before the next begins. Writing its registrations and declarations sits outside the startup timeout.

One task runs the passes: `AppHandler`'s serve task, which runs bootstrap today. A caller that goes away doesn't cancel a pass halfway. Process exit does, because it cancels the serve task before it stops the apps, so no app starts after that. Requests still waiting then fail, and so does any made after that, at once. Requests that arrive during a pass are merged into the next, and each caller gets the outcomes of its own request. An unexpected error in a pass fails the requests it was serving and is logged, and later passes still run. A failed bootstrap still ends the process.

All stops finish before the generation is swapped, and the swap happens before the first start. An instance name can move between apps, and an old app must not import new code while it shuts down.

**Recommendation:** A, because it removes a whole class of races for a delay with a known upper bound.
**Pick B instead if** a stop must never wait behind another app's slow startup. **Pick C instead if** you often act on apps while others are starting.
**Reversibility:** hard (every start and stop path relies on it)
**Ratified:** Chose one pass at a time that waits for its starts over releasing early or keeping per-app locks, so nothing ever acts on a half-started app, accepting that other actions can wait behind a slow stop or startup.

### D9: What does a web or CLI action do while a pass is running?

**Situation:** Today a second action on a busy app answers 409 `action_in_progress` at once, and an action on another app runs right away (`web/routes/apps.py:125`). With one pass at a time, an action on an unrelated app has to wait or be refused. The CLI gives up after 10 seconds.

**Deciding factor:** every action happens, in order, without the caller having to retry.

**Options:**
- **A:** 409 if the running pass is stopping or starting that app, or a request for it is already queued. Otherwise wait for the next pass.
- **B:** 409 whenever any pass is running.
- **C:** Never refuse. Queue the action for the next pass and wait.

| | A | B | C |
|---|---|---|---|
| Action on a busy app | 409, as today | 409 | Waits, then runs |
| Action on another app during a pass | Waits | 409, new | Waits |
| Stop during a full restart | 409, press it again | 409 | Runs right after |
| Repeated clicks on Reload | One reload | One reload | At most one extra reload |
| Core code | Queue, plus tracking which apps are busy | Busy check | Queue, plus the conflict rule below |
| Web API | No change | More 409s | `action_in_progress` removed (breaking) |
| #4498's Reload all | Needs a "wait" option | Needs a "wait" option | Waits like every other action |
| Client gives up first | The action may still happen | Not applicable | The action still happens |
| What peers do | None found | None found | HA config entries, Kubernetes |

Under C:
- A request that matches the app's last waiting request, with the same action and target, shares its run and result. Any other request for an app that already has one waiting goes in the pass after it, so every caller gets what they asked for, in order.
- Nothing is refused for being busy, except a request an app's own hook makes while a pass is waiting on that hook (D15). The refusals that aren't about being busy stay: `bootstrap_not_released` (D11), a blocked app and an instance that needs a restart.
- `ProblemCode.ACTION_IN_PROGRESS`, the client's `ActionInProgressError`, the route's busy check, and their docs and compatibility entries are deleted. The schemas and frontend types that carry the code are regenerated with `scripts/export_schemas.py --types`. It's a breaking change and gets the changelog footer. The Home Assistant integration (`NodeJSmith/hass-hassette`) imports `ActionInProgressError` and limits its buttons and switches because of the 409, so it needs a follow-up when it moves its `hassette-client` pin past this release.
- A CLI or client timeout can mean the action is still queued. The timeout message and the docs say so.

**Recommendation:** C, because it matches peers, removes the busy tracking, and makes #4498 simpler.
**Pick A instead if** you'd rather get an instant "busy" than wait. **Pick B instead if** every wait should be the caller's choice.
**Reversibility:** hard (removes a published error code)
**Ratified:** Chose never refusing over a 409 for a busy app, so every action runs in order without a retry and #4498 needs no wait option, accepting a breaking removal of `action_in_progress` and that a client can time out on an action that still runs.

### D10: What does a refresh do when `hassette.toml` is invalid?

**Situation:** Today the error is logged, the old config stays, and any app whose own file changed is still re-imported. With whole-generation swaps, that would run new code against the old config.

**Deciding factor:** never run a mix of old config and new code.

**Options:**
- **A:** Log the error and change nothing. The save that fixes the file triggers a pass that picks up everything.
- **B:** Keep the old config and still apply code changes.

Under A, only the refresh is skipped. A start, stop or reload served by the same pass still runs, on the config and code already loaded, as it would with no refresh waiting. The first pass after bootstrap is released follows the same rule: with an invalid file, apps start on the config and code Hassette already loaded.

| | A | B |
|---|---|---|
| A pull with a TOML typo | Everything keeps running as it was | Every app restarts, some may fail on the old config |
| Python edit while the TOML is broken | Waits for the TOML fix | Applied |
| Anything lost | No, D1 and D6 compare again next time | No |
| What peers do | HA `reload_all` refuses | None found |

**Recommendation:** A, because waiting loses nothing now that a pass is repeatable.
**Pick B instead if** you often keep a broken TOML around while editing Python.
**Reversibility:** easy
**Ratified:** Chose changing nothing until the file is valid over applying code changes alone, so new code never runs against old config, accepting that a Python edit waits while the TOML is broken.

### D11: What happens to changes and actions before bootstrap is released?

**Situation:** Apps can't start until Home Assistant has connected once, which may take a long time. The dashboard already works by then. Today config changes in that window are queued as a diff and replayed.

**Deciding factor:** no second pipeline.

**Recommendation:** before release, a watcher event refreshes the config, so the dashboard shows the current apps, and starts nothing. Release runs one ordinary refreshing pass, which re-reads the config and checks the files on disk. The serve task runs passes from the start and never sits waiting for release inside one, so stops and refreshes work before it. A hand stop before release is stored, so that app doesn't start at bootstrap. Today it starts anyway. Start and Reload keep answering 409 `bootstrap_not_released`.
**Pick "ignore events until release" instead if** the dashboard showing a stale app list before Home Assistant connects is acceptable. **Pick "keep the config loaded at startup" for the release pass instead if** the config should be fixed from the moment the process starts, accepting that new code could then run on old config.
**Reversibility:** easy
**Ratified:** Chose re-reading the config without starting anything over ignoring events until release, and re-reading it once more at release over keeping the one loaded at startup, so the dashboard stays current with no second pipeline and the first start never runs new code on old config, accepting a refresh that has no effect on apps until bootstrap and one extra config read.

### D12: When an app's class fails to load, which instances are marked failed?

**Situation:** Today only the first instance is marked `FAILED`, standing in for all of them (`factory.py:88-100`). The others have no entry and show as stopped. Under D1, a pass would see them as missing and try to start them on every save.

**Deciding factor:** a failed instance is always recorded as one.

**Recommendation:** mark every instance it tried to create `FAILED` with the same error. The app's overall status doesn't change. The dashboard shows each instance as failed instead of one failed and the rest stopped.
**Pick "keep one stand-in" instead if** repeated errors on the instance rows would be noise. The pass would then need its own record of which instances were tried.
**Reversibility:** easy
**Ratified:** Chose marking every instance it tried to create over one stand-in, so a failed instance is always recorded as failed and isn't retried on every pass, accepting the same error on several instance rows.

### D13: What happens to each existing piece?

**Situation:** #4527 asks for an explicit keep, change or delete for each `ChangeSet` bucket, the pre-release queue and per-app reimport, and for a ruling on each of #4525's behavioral tests. It also leaves the startup precheck open for review.

**Deciding factor:** one path, with nothing left that only the old one needed.

| Piece | Outcome | Replaced by |
|---|---|---|
| `orphans` | Delete | Tracked but shouldn't run: stop it. This also fixes #4057, because a filtered-out app isn't tracked. A disabled or removed app, or an instance that left the config, still has its debug capture cleared and the row retire queued, as today |
| `new_apps` | Delete | Should run but isn't tracked: start it |
| `reimport_apps`, file changed | Delete | Generation swap (D5) |
| `reimport_apps`, `filename` / `class_name` / `app_dir` / `store_key` changed | Delete | These are inputs (D1): restart that app's instances |
| `reload_apps` | Delete | The config block is an input: restart that instance |
| `metadata_apps` | Change | Tell the dashboard to refetch whenever the manifests differ from before. Reordering instances now counts, so the "sends no refresh" sentence in `docs/pages/core-concepts/apps/configuration.md` changes |
| `APP_LOAD_COMPLETED` event | Keep | Sent once by the bootstrap pass, and by any refreshing pass that changed an app or saw the manifests differ, code-only changes included. A pass that only served start, stop or reload requests doesn't send it, as today. `scheduler_service.py` and `runtime_query_service.py` listen for it |
| Pre-release queue, merge and replay | Delete | D11 |
| `_fold_unblocked_apps_into_changes` | Delete | The `--app` filter is part of "should it run" |
| `should_auto_reconcile` | Delete | D2 |
| Per-app reimport, `force_reload`, the "reuse a sibling's class" rule | Delete | One generation (D5) |
| Per-app locks and `is_action_in_progress` | Delete | One pass at a time (D8), and nothing is refused as busy (D9) |
| Startup precheck's refusal to boot, its setting `allow_startup_if_app_precheck_fails`, and `AppPrecheckFailedError` | Delete | Hassette boots, and a broken app shows as `FAILED`, as on a reload (D14 covers the import itself) |

#4525's scenarios that don't involve the manual action must pass, except the ones below. They are in `tests/integration/test_reload_all.py`, `tests/integration/test_reconcile_candidate_commit.py` and `tests/unit/core/test_app_lifecycle_service_reload_all.py` at commit `632841d7`.

| #4525 scenario | Ruling |
|---|---|
| A syntax error refuses the reload before anything stops, and a syntax error drops only the reload-all | Amended: dropped by #4527. The importing apps fail and the rest run the new code |
| A hand-stopped app whose own file changed restarts | Amended by D3 |
| An invalid config skips only the reload-all | Amended by D10: skips the whole refresh, code changes included |
| Starts of different apps overlap | Amended by D8: they overlap within one pass |
| A disabled app never restarts, even when tracked or edited | Amended by D2: one the user started by hand does |
| What a swap does, tested through the manual action (every app gets a helper edit, apps share one copy of a module, changed module state is discarded, a removed `app_dir` is evicted, stops come before eviction and starts after) | Must pass, with a refreshing pass as the trigger |
| Busy and waiting manual reload-all | Moves to #4498 |

The startup precheck was the one row with a real alternative. It imports every enabled app before Hassette connects, and in production one failure stops the boot with exit code 78. Keeping it treats refusing to boot as a separate choice users can already turn off. Dropping it makes a boot behave like a reload, as AppDaemon does, at the cost of a breaking config change: the setting becomes an unknown key, which stops startup until it's removed.

**Options** (for that row; the others had one answer, and the table shows the ratified outcome):
- **A:** Keep the refusal, its setting and its error.
- **B:** Drop all three, so Hassette boots and the broken app shows as `FAILED`.

| | A | B |
|---|---|---|
| One broken app after a restart | Every app stays down | The others run |
| Boot and reload treat a broken app alike | No | Yes |
| Breaking change | None | A removed setting, and no exit code 78 for app failures |
| What peers do | None found | AppDaemon |

**Recommendation:** A, because refusing to boot isn't part of reloading.
**Pick B instead if** one broken app keeping every other app down after a restart is a problem.
**Reversibility:** easy (internal)
**Ratified:** Chose the listed outcomes, and B (dropping the startup precheck's refusal) over keeping it, so a boot treats a broken app the way a reload does, accepting a breaking removal of `allow_startup_if_app_precheck_fails` and exit code 78 for app failures.

### D14: With the refusal gone, does startup still import the apps early?

**Situation:** The precheck does two jobs. It refuses to boot, which D13 removes. It also imports every enabled app before Hassette connects to Home Assistant and logs each failure in one line. Without the early import, the first import of every app and its libraries happens on the event loop during bootstrap, while Hassette is connected and receiving events, and a broken app isn't reported until Home Assistant is reachable.

**Deciding factor:** a boot problem shows up early, and imports don't stall a connected Hassette.

**Options:**
- **A:** Keep the early import and its log lines, and never refuse.
- **B:** Delete it. Bootstrap imports each app when it starts it.

| | A | B |
|---|---|---|
| Broken app reported while Home Assistant is down | Yes, in the log | No |
| First imports stall the event loop | No, nothing is connected yet | Yes |
| Code kept | `precheck.py`, minus the raise | None |
| What peers do | None found | AppDaemon imports in its normal pass |

Under A, bootstrap reuses the early import unless files changed since (D6), so nothing is imported twice, and an import that failed is recorded once per instance (D12).

**Recommendation:** A, because it keeps the useful half for no new code.
**Pick B instead if** you'd rather have one import path and accept the stall at boot.
**Reversibility:** easy
**Ratified:** Chose keeping the early import without its refusal over deleting it, so broken apps are logged before Home Assistant is reachable and first imports don't stall a connected hassette, accepting that `precheck.py` stays.

### D15: What happens when an app's own hook asks for a start, stop or reload?

**Situation:** `Hassette.app_handler` is public, so an app can await `start_app`, `stop_app` or `reload_app` from `on_initialize` or `on_shutdown`. For another app this works today, because each app has its own lock. Under D8 and D9 the request waits for the next pass, which waits for this one, which waits for the hook. The hook hangs until its timeout and the app fails without saying why. No docs page shows an app using `app_handler`.

**Deciding factor:** the app's author can tell what went wrong.

**Options:**
- **A:** Raise a clear error at once, for calls from a hook only.
- **B:** Queue the action and return without a result.
- **C:** Document the hang and add no code.
- **D:** A, and also refuse a stop or reload an app asks for on itself from a handler or job.

| | A | B | C | D |
|---|---|---|---|---|
| What the app's author sees | An error saying why | Nothing, and no result | A timeout after 20 seconds | An error saying why |
| The action happens | No | Yes, after the pass | Yes, after the app has failed | No |
| Self-stop from a handler or job (today it sticks in `stopping`) | Completes | Completes | Completes | Refused |
| Fits "never refuse" (D9) | One exception | Yes | Yes | Two exceptions |
| New code | A small check | The same check and a no-result path | None | Two checks |
| What peers do | Unknown | AppDaemon's calls return no result; timing not checked | Unknown | None found; AppDaemon apps can stop themselves |

Under A, the error covers any call made on behalf of a hook that is still running, in any app the running pass is starting or stopping. That includes `AppSync` hooks, which run in a thread and reach the event loop through a new task, and tasks the hook starts. It stops applying when the hook returns, so a background task started in `on_initialize` can make the call later. The error is raised where the request is made, because the pass runs in a different task.

The same call from a handler or job is accepted, because no pass waits on those. That includes an app stopping or reloading itself: the pass finishes the action, and the calling handler is cancelled when its app stops. Today that call cancels its own stop partway and leaves the instance in `stopping`, so the changelog lists this as a fix. A supported way for an app to stop itself is #5157.

**Recommendation:** A, because it is a small check next to one that already exists, for a request that can't succeed by waiting.
**Pick B instead if** apps should be able to start or stop others during their own startup. **Pick C instead if** no code should be carried for a call the docs never show. **Pick D instead if** an app stopping itself should be blocked until #5157 adds the supported way.
**Reversibility:** easy
**Ratified:** Chose raising a clear error for calls from a hook over queueing without a result, documenting the hang, or refusing self-stops too, so the app's author sees why the call can't work and an app can still stop itself until #5157, accepting one narrow exception to D9's "never refuse" and that a handler stopping its own app is still cancelled partway.

## Assumed

- **App code is matched by file, not module name.** A module counts when its resolved file is inside `apps.directory` or a manifest's `app_dir`, has no `APP_SCAN_EXCLUDE_DIRS` name in its path relative to that directory (the scan in `discovery.py` matches the absolute path, so don't reuse its check), and isn't under `sys.prefix`, `sys.base_prefix` or hassette's own package. Ratified as D3 of closed PR #4525's design (`design/specs/162-app-reload-all/design.md` at commit `632841d7`, not this branch's spec 162; fetch `refs/pull/4525/head` if it's missing); the directory list is in `src/hassette/app/discovery.py:27`.
- **Evict-and-reimport gives every importer the new code.** Probed in `design/research/2026-11-27-helper-module-reload/research.md` ("Probe"). An evicted module also needs its parent package's attribute removed (same file, Option A, step 2) and its cached bytecode deleted (`remove_cached_bytecode` in `src/hassette/app/module_setup.py`).
- **Module top-level code runs again on each swap.** Handlers, threads or registrations made at import time repeat, and the old ones aren't cleaned up. Accepted in the same D3 of PR #4525's design. The docs must say so.
- **A pull that spans two watcher events causes two passes and ends on the settled files.** This matches watchfiles, uvicorn and pyscript (`design/research/2026-11-28-reload-all-guarantees/prior-art.md`, P3c). The user docs must say so.
- **Reordering or repeating values in a list setting counts as a config change, and reordering an app's `config` blocks restarts nothing.** An instance's config block is compared exactly, and instances are matched by name. Evidence: #5163, which fixed this in `change_detector.py`; its list-order and repeated-value cases in `tests/unit/core/test_app_change_detector.py` carry over to the pass. Its case for reordered `config` blocks still expects no restart, but now expects a dashboard refetch (D13).
- **The watcher only drives reloads with `dev_mode` or `allow_reload_in_prod`.** Evidence: `src/hassette/core/app_lifecycle/handler.py:86`.
- **An instance flagged needs-restart is refused, never recreated.** Evidence: `AppRegistry.refusal_reason` (`registry.py:277`).
- **Process exit takes no lock and stops apps itself.** `AppHandler`'s serve task is cancelled before its apps stop, and `shutdown_instance` shields a teardown already under way. Evidence: `handler.py:135-147`, `instances.py` `shutdown_all`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- D15's check is a context variable set around each hook a pass runs (`src/hassette/core/hook_runs.py`), not a record of which apps the pass is acting on: tasks and `AppSync` threads inherit it, and it switches off when the hook returns.
- The records behind D1 and D2 live in `desired_state.py`, held by `AppRegistry` as `intents`: `registry.py` passed the 800-line limit.
- An instance no pass created (the app under test in `AppTestHarness`) is left alone unless a request names it, because the registry holds no manifest or inputs for it to be compared with.
- The harness waits for the first pass before a test starts. That pass now reads the config and app files, so it ends later than bootstrap did.
- A failed import remembers what every app file held when it failed, so another app's reload can't hide the fix from the next refresh (D6's third rule).
- `AppRegistry.is_blocked` also covers a disabled app outside the `--app` filter, so a hand start can't get around it (D2, "beats every record").
- If the code swap itself raises, the apps still start on what is loaded and the next refresh tries again.
- `AppAdmissionMode` is gone: only bootstrap waited for the release, and the pass does that now.
- A `CancelledError` an app's own startup raises, when nothing cancelled the pass, counts as that app failing. Passed on, it would end the serve task and with it the process.
- The "newer code on disk" note is added to failed starts and reloads too, not only successes: D7's import error against older helpers is where it matters most.
- A web action caught by shutdown answers 500 `internal_error` with a message saying so.
- D6's third rule covers imports of an app's own file, and what that file imports as it loads. A helper imported inside a hook isn't covered: saving its fix restarts nothing, and Start recovers the app. The docs say so (ship-time challenge).
- An action that has to wait for a running pass logs one INFO line, naming any apps that are starting or stopping, on top of the Posture's one line per pass (ship-time challenge).
- `CommandExecutor.execute` clears D15's marker, because a handler or job that a hook sets off inherits it but no pass waits for it.
- Every config change queues the row retire, not only one that stopped something, so an instance that wasn't running is cleaned up too (D13).
- D11's re-read at release drops anything an embedding program assigned to the config after building it, as a file-watcher reload always has. The upgrade notes say to pass settings to the constructor.
- An apps directory inside `sys.prefix` or `sys.base_prefix` counts as app code, which narrows the first assumption: `python -m venv .` makes the project directory the environment, and automatic reloads would otherwise never see an edit. `site-packages` below it is still excluded by name.
- Two exceptions are new: `AppActionFromHookError` (D15) and `AppActionsClosedError` (D8, a request at or after shutdown).

## Addendum

**2026-12-30:**
- **D13, `APP_LOAD_COMPLETED`:** a pass that only served start, stop or reload requests now sends it too, when it changed an app. The dashboard refetches on it, and without it an app's page kept showing the handlers and jobs from before the action.
- **D2, reloads:** a reload no longer starts an instance that isn't tracked, whether or not it was stopped by hand. Only a start does. The Reload button already left such an instance out of its count, so starting it was a surprise. A tracked failed instance is still tried again.
