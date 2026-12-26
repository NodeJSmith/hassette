---
topic: "Storing a user's stop, and converging running apps to the state on disk"
date: 2026-12-26
status: Draft
---

# Prior Art: Desired-State App Reconcile

## The Problem

Hassette applies app changes from a before/after diff of each file-watcher event, and works out "the user stopped this" from a missing registry entry (#4527). This survey asks how comparable projects record a deliberate stop, how they decide that a running unit is out of date, and how manual actions and a reconcile pass share the units. Module reload, syntax prechecks and watcher batching are in `design/research/2026-11-28-reload-all-guarantees/prior-art.md`.

Code was read at the commits pinned in the links, and nothing was run. "By code reading" marks an edge case inferred from control flow.

## How We Do It Today

- **Stop intent:** none stored. A stop removes the registry entry, and `should_auto_reconcile` treats a missing entry as "not running, start it if autostart". Editing a hand-stopped autostart app's file or config starts it again.
- **Out of date:** `AppChangeDetector` diffs two config snapshots plus the event's changed paths. Nothing on a running instance is compared, so a lost or refused diff isn't found again.
- **Serialization:** a lock around watcher events plus one lock per app key. A second web action on a busy app is answered 409.
- **Failed apps:** retried when their file or config changes, or on a manual reload.

## Patterns Found

### A. Stop intent

#### A1. In-memory flag on the live record
- **Used by:** AppDaemon, supervisord.
- **How it works:**
  - AppDaemon: `ManagedObject.manually_stopped` is set by `terminate_app(delete=False)` (the `app/stop` path) and keeps the object in `self.objects`, so the "not in objects, so start it" repopulation skips it. It clears on a successful `start_app`, or when the object is deleted and recreated (`_stop_apps` uses `delete=True`): config edit to that app (it stays in `valid_apps`, so a changed config is classed as reload), a change to a module it depends on, or a reload of an app it depends on (by code reading of `term_sort`, which pulls in all dependents, then adds indirect stops back to `init`). The `reload` service (`RELOAD_APPS`) selects only `running=True` apps, so a stopped app is left alone unless it depends on a reloaded one. Not persisted. Per app (one instance per app). `disable: true` in YAML is the separate persisted form; `app/disable` edits the file. A manual `start` deliberately ignores `disable`.
  - The flag is new: it is absent from tag 4.5.16 and present in 4.6.0 (tagged 2026-12-20). Treat it as unproven.
  - supervisord: STOPPED is a process state; autostart only fires when `not self.laststart`, so a stopped program stays down for that supervisord lifetime. Not persisted: a restart applies `autostart` again. `update` removes and re-adds a group whose config changed, which also reapplies `autostart`; unchanged groups are untouched. Per process.
- **Strengths:** no storage; restart of the host is a natural "forget".
- **Weaknesses:** every object-recreating path silently clears it. By code reading in AppDaemon: a `restart` whose `start_app` fails leaves `manually_stopped=True` (restart goes through `stop_app(delete=False)`), so a failure reads as a user stop; and a `stop` that lands while `initialize()` is still awaiting is overwritten, because success sets `manually_stopped=False` unconditionally.
- **Example:** https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/app_management.py#L443-L600
- **Read:** AppDaemon `app_management.py`, `models/internal/app_management.py`; supervisor `process.py`, `supervisorctl.py`, `supervisord.py`.

#### A2. Durable "don't run" flag in the runtime's own state file
- **Used by:** Docker (`unless-stopped`), pm2, Node-RED (`runtimeFlowState`), Home Assistant (`disabled_by`, automation off via RestoreEntity).
- **How it works:**
  - Docker: an API stop/kill sets `HasBeenManuallyStopped` and checkpoints it, except when the daemon itself is shutting down. An explicit start clears it. Only `unless-stopped` honors it; `always` restarts anyway at daemon start. Per container.
  - pm2: `stopped` is the process status; `pm2 save` writes it and `resurrect` recreates the record without launching. Without a save, the dump is stale. `pm2 stop` also disables the file watch for that process, so code edits do not revive it. `pm2 start <ecosystem file>` restarts stopped entries. Per process instance.
  - Node-RED: the stop of the whole runtime is written to settings as `runtimeFlowState` and checked on every `start()`, so a deploy while stopped saves flows and starts nothing. Only an explicit `start` flips it. Whole runtime, not per flow; per flow or node there is only `disabled` in the flow file (a config edit). The endpoint is off by default (`runtimeState.enabled: false`).
  - HA config entries: `disabled_by` (with who disabled it) is persisted in the entry; reload of a disabled entry unloads and stops there. Only re-enabling clears it. A plain unload is not sticky.
  - HA automations: `turn_off` is restored from the last state, both after restart and when a reload recreates a changed automation (removal saves the state). `initial_state` in YAML overrides the restore every time. Keyed by entity_id.
- **Strengths:** survives restarts and code or config edits; only an explicit enable/start undoes it. HA's enum records who stopped it, which keeps user intent separate from integration or system disables.
- **Weaknesses:** a forgotten stop keeps a unit off indefinitely; needs a visible indication. pm2 shows the cost of an explicit save step.
- **Example:** https://github.com/moby/moby/blob/60aed13a8b0e4a2a80865df57b4ffd6facb7958a/daemon/kill.go#L96
- **Read:** moby `kill.go`, `start.go`, `restartmanager.go`, `daemon.go`; pm2 `God.js`, `ActionMethods.js`, `API.js`, `Client.js`; Node-RED `flows/index.js`, `api/flows.js`, `settings.js`; HA `config_entries.py`, `automation/entity.py`.

#### A3. Stop intent stored as external desired state
- **Used by:** NetDaemon.
- **How it works:** each app gets `input_boolean.netdaemon_<id>` in HA, created `on` if missing. Off unloads; on loads. HA persists it, so it survives NetDaemon restarts. A load failure sets an in-memory Error state and does **not** turn the boolean off, so "failed" and "user disabled" stay distinct: the boolean is intent, the runtime state is outcome. Helpers for apps that no longer exist are deleted at startup (not in development).
- **Strengths:** one record, user-visible and automatable, no runtime storage.
- **Weaknesses:** depends on HA being reachable. By code reading: the `state_changed` subscription is set up after all apps have loaded, so a toggle for an already-loaded app during startup is missed; `_isErrorState` is never reset, so an app that later loads successfully still reports Error.
- **Example:** https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3/src/Runtime/NetDaemon.Runtime/Internal/AppStateRepository.cs
- **Read:** NetDaemon `AppStateRepository.cs`, `AppStateManager.cs`, `Application.cs`, `NetDaemonRuntime.cs`.

#### A4. No stop verb (accepted limitation)
- **Used by:** pyscript; supervisord for persisted disable; Kubernetes (no imperative stop: intent is the spec).
- **How it works:** pyscript's `load_scripts` offers no per-app stop. An app is turned off by removing its config or commenting out the file (`#` prefix skipped). supervisord has had a persisted `disable` request open (#591) with workarounds, and #214 (stopped program restarted by `update`) is still open.
- **Strengths:** disk is the only desired state; nothing to reconcile with it.
- **Weaknesses:** users want "stop until I say so" and build it themselves.
- **Example:** https://github.com/Supervisor/supervisor/issues/591
- **Read:** pyscript `__init__.py`; supervisor issues #214, #591. Kubernetes: `secondary:` general API model, no file read for this claim.

### B. Converging

#### B1. Level-triggered pass plus a change diff (hybrid)
- **Used by:** AppDaemon.
- **How it works:** about every `utility_delay` (1s), under the class-level `check_updates_lock`, the pass re-reads file mtimes. "Out of date" is a delta: changed config files are re-read and `model_dump()` compared to the previously loaded config; changed Python files map through the import graph to affected apps. Nothing is stamped on the running object. Separately, a level check adds every enabled app that has no object and is not `compile_error`. Order: import, stop, create and start, all inside the lock, with `initialize()` awaited **one app at a time** and no timeout, so a slow hook delays later apps and all later passes.
- **Manual actions during a pass:** `stop` runs at once, without the lock, and cancels pending start reservations; the pass re-checks `manually_stopped` before each start. `start`/`restart` of an app that already has an object run at once without the lock (a comment notes that an initializer held by the scanner may start another app); without an object they wait for the lock to create it. `reload` waits for the lock. Nothing is rejected as busy.
- **Retries:** a failed `initialize()` leaves the object with `running=False`; it is not retried until its config or module changes (the `reload` service skips it too, by code reading). Import/create failure is marked `compile_error` and excluded until a change. Apps blocked by an unavailable dependency or plugin go into `deferred_app_starts` and are retried every pass.
- **Strengths:** no hot retry loop, yet missing apps self-heal.
- **Weaknesses:** delta detection means a missed or half-processed change is not re-derived; manual-action races need reservations, snapshots and several extra sets (`deferred_app_starts`, `cancelled_app_start_seeds`, `stale_namespace_apps`).
- **Example:** https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/app_management.py#L1093-L1195
- **Read:** as A1, plus `utility_loop.py`.

#### B2. Compare the applied input stored on the running unit
- **Used by:** pyscript, HA automation reload, Kubernetes kubelet.
- **How it works:** pyscript holds each context's `FileSource` (path, text, mtime) and `app_config`; reload stops and reloads those that differ, plus importers of changed modules. HA automation reload keeps an entity when name and `raw_config` equal the new block, and replaces the rest. The kubelet compares a hash of the desired container (name and image only) with the hash on the running container.
- **Manual actions / serialization:** HA's `ReloadServiceHelper` allows one reload at a time; callers that arrive meanwhile merge their targets and wait for the next round, because the running one may have read a stale file. pyscript has no lock around reload that I found (grep for `Lock` in `__init__.py` and `global_ctx.py`).
- **Retries:** pyscript does not store a context whose load raised, so **every** later reload retries it. kubelet restarts failed containers with backoff.
- **Startup hooks:** HA attaches triggers and does not wait for action runs; pyscript awaits top-level script execution per file but starts triggers as tasks; kubelet runs one worker per pod.
- **Strengths:** idempotent; a repeat pass is a no-op; unchanged units keep running and keep their runtime state (including "off").
- **Weaknesses:** the comparison has to cover every input (HA ignores anything outside the block; pyscript needs a separate import walk).
- **Example:** https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/components/automation/util.py#L291-L300
- **Read:** pyscript `__init__.py` (L341-357, L542-800), `global_ctx.py`; HA `automation/util.py`, `automation/services.py`, `helpers/service.py`; k8s `kuberuntime_manager.go`, `container/helpers.go`.

#### B3. Explicit apply of a before/after diff
- **Used by:** supervisord, Node-RED.
- **How it works:** supervisord `reloadConfig` returns added/changed/removed by comparing new group configs with the `config` object held by each running group; `supervisorctl update` then issues stop/remove/add calls from the **client**, so the sequence is not atomic. Node-RED `setFlows` diffs active vs new flow config, stops affected nodes, starts them. Nothing runs without the command or deploy.
- **Serialization:** supervisord is a single-threaded poll loop. Node-RED wraps deploy/add/update/delete in one `async-mutex`; runtime `setState` stop/start is not under it.
- **Retries:** supervisord's transition loop retries BACKOFF up to `startretries`, then FATAL, which it never retries; a manual start or a config change does. `stop` on a FATAL process returns NOT_RUNNING. `autorestart` covers only EXITED.
- **Startup:** supervisord never blocks on startup (state machine, `startsecs`). Node-RED awaits each flow's `start` in sequence, and the deploy returns before start finishes.
- **Strengths:** simple and predictable; user decides when changes apply.
- **Weaknesses:** drift persists until someone applies it; `update` overrides manual stops.
- **Example:** https://github.com/Supervisor/supervisor/blob/abc60468ea4b78c446cf3a194f6fccb83d90f670/supervisor/supervisord.py#L98-L111
- **Read:** supervisor `supervisord.py`, `supervisorctl.py`, `rpcinterface.py`, `options.py`, `process.py`; Node-RED `flows/index.js`, `api/flows.js`.

#### B4. Per-unit lock or worker, records intent and coalesces
- **Used by:** HA config entries, Kubernetes (workqueue, pod workers), Docker (per-container lock).
- **How it works:** HA serializes per entry with `setup_lock`; entries set up concurrently; reload cancels any pending retry before taking the lock; `async_set_disabled_by` writes intent first, then reloads, and reload re-reads `disabled_by` after unload. Kubernetes' queue keeps one pending mark per key: an add during processing re-queues the key once afterwards, and no key runs twice at once. Pod workers overwrite `pendingUpdate` with the latest desired state and cancel the in-flight sync when termination begins.
- **Retries:** HA retries only `ConfigEntryNotReady`, with exponential backoff capped at 10 minutes; other setup errors wait for a reload or restart. controller-runtime requeues errors rate-limited, except terminal errors, and forgets the key on success.
- **Strengths:** a slow unit delays only itself; manual action is "write intent, then trigger", so no race between command and pass.
- **Weaknesses:** cross-unit ordering (dependencies) needs separate handling.
- **Example:** https://github.com/kubernetes/client-go/blob/cd977426cd2cf215e1437a2976dbba3e62e8ed29/util/workqueue/queue.go#L246
- **Read:** HA `config_entries.py`; k8s `pod_workers.go`, `queue.go`, controller-runtime `controller.go`; moby `start.go`/`stop.go` (lock calls only, by grep).

NetDaemon sits outside B: it has no code or config reload; app toggles call load/unload directly from the event subscription with no lock, and startup awaits each app's `InitializeAsync` serially (a warning after 5s, no cancel). By code reading, two quick toggles could overlap. Source: https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3/src/AppModel/NetDaemon.AppModel/Internal/Application.cs

## Comparison

| Project | Stop stored in | Cleared by | Survives host restart | Out-of-date test | Serialization | Manual action during a pass | Failed units retried |
|---|---|---|---|---|---|---|---|
| AppDaemon | memory flag per app; `disable:` in YAML | successful start; that app's config/code edit; dependency reload. Not reload service (unless dependent) | flag no; `disable` yes | mtime, then config/import-graph delta | one global lock; serial `initialize()` inside it | stop immediate + cancels pending start; start immediate if object exists, else waits | on config/code change; dependency/plugin-blocked every pass |
| pyscript | none | n/a | n/a | source + app_config stored on context | none found | n/a (only reload) | every reload |
| NetDaemon | HA `input_boolean` per app | turning it on | yes | none (no reload) | none | toggle acts directly | on toggle or restart |
| Node-RED | `runtimeFlowState` (runtime); `disabled` (flow file) | explicit start / re-enable | yes | before/after diff on deploy | mutex on flow edits; not on stop/start | queued for deploys only | on next deploy |
| HA config entry | `disabled_by` in storage | re-enable | yes | none; reload is explicit | per-entry lock | waits on that entry's lock | NotReady with backoff only |
| HA automation | last state (RestoreEntity) | turn_on; `initial_state` overrides | yes (7-day expiry on stored states) | name + `raw_config` equality | one reload at a time, coalesced | turn_off not under the helper | on reload after config change |
| supervisord | STOPPED state in memory | start; `update` of a changed group; daemon restart | no | new vs applied config equality | single thread; `update` is client-side steps | runs between ticks | BACKOFF to limit, then FATAL: never |
| Docker | `HasBeenManuallyStopped`, checkpointed | explicit start | yes (`unless-stopped`) | none | per-container lock | waits on lock | restart policy with backoff |
| pm2 | `stopped` status; dump file | start/restart, ecosystem start | only if `pm2 save` | none (explicit reload) | not examined | not examined | autorestart until `errored` |
| Kubernetes | spec | editing spec | yes | hash of spec on container | per key / per pod | writes spec; queue coalesces | backoff, continuously |

## Anti-Patterns

- One flag doing both "user stopped this" and "a stop step ran" (AppDaemon restart-then-fail).
- Clearing intent as a side effect of object recreation, so which edits revive a unit depends on the dependency graph (AppDaemon).
- A global lock held across unbounded user startup code (AppDaemon).
- `update` semantics that restart a stopped unit (supervisord #214, open since 2013).

## Cross-project observations for the design

- Where stop intent is durable, only an explicit start/enable clears it; edits and reload-all do not (Docker, HA, NetDaemon, Node-RED runtime stop). Where it is in memory, edits to the unit tend to clear it (AppDaemon, supervisord), and supervisord users report this as a bug.
- None of the projects read auto-retries a failed unit on every tick. They retry on input change, on explicit action, or with backoff.

## Gaps

- pm2 command serialization and Docker's full start/stop locking were not traced.
- HA script reload's keep-unchanged logic was not located (grep of `components/script/__init__.py` only); claims above are for automations.
- No AppDaemon issue or PR describing the intent behind `manually_stopped` turned up (`gh search issues`/`gh pr list` for "manually stopped"); the introducing commit is 033ead43, merged via PR #2653.

## Relevance to Us

- **Comparing against what the running instance was built from** (pyscript, HA automation reload, kubelet) replaces the before/after diff, the pre-release queue and its merge step. An `App` already holds its manifest.
- **Stop intent needs its own field.** The projects that infer it from object lifetime have races or complaints: AppDaemon's failed restart reads as a user stop, and supervisord's `update` restarts stopped programs (#214, open since 2013).
- **"Every pass is safe to repeat" must not mean "every pass retries failures".** A pass that sees FAILED as "not running, so start it" would retry on every save. A failed instance has to remember the inputs it failed on.
- **Holding one lock across app startup is AppDaemon's weak point.** Hassette's startup hooks are bounded by a timeout, but one slow app would still delay every action.
- **Merging requests that arrive during a pass** (HA's `ReloadServiceHelper`, the Kubernetes queue) is small and covers the split `git pull`.

## Recommendation

Store the applied inputs on each tracked instance, and compare them in one pass that is safe to repeat (pattern B2). Store the user's start or stop as its own record that only a user action changes, and write it before the pass runs (A2 for its rules, B4 for its order). Retry a failed instance only when its inputs change or someone asks. Whether the stop survives a process restart is a product choice: durable stores do it, AppDaemon and supervisord don't.

## Sources

All opened (**Opened: yes**) unless stated.

| # | URL | Type | Takeaway | Relevance |
|---|---|---|---|---|
| S1 | https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/app_management.py | code | `manually_stopped` flag, `check_app_updates` pass, `manage_services` | both |
| S2 | https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/models/internal/app_management.py | code | `ManagedObject`, `term_sort`, `start_sort` | both |
| S3 | https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/appdaemon/utility_loop.py#L224 | code | pass runs from the utility loop unless `production_mode` | converge |
| S4 | https://github.com/AppDaemon/appdaemon/blob/c00e13200c03d93bf5760e84c27fc5599ff0e2af/docs/HISTORY.md | changelog | newest entries include "Stop running apps ... when their configuration is disabled" | dating |
| S5 | https://github.com/custom-components/pyscript/blob/bea0c39e725f7cb960c55646d8ee3fb3376de32f/custom_components/pyscript/__init__.py | code | `load_scripts` diffs source + app config held on each context | converge |
| S6 | https://github.com/custom-components/pyscript/blob/bea0c39e725f7cb960c55646d8ee3fb3376de32f/custom_components/pyscript/global_ctx.py | code | `stop()`, `load_file` (failed load is not stored) | both |
| S7 | https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3/src/Runtime/NetDaemon.Runtime/Internal/AppStateRepository.cs | code | enable state is an HA `input_boolean` | stop |
| S8 | https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3/src/Runtime/NetDaemon.Runtime/Internal/AppStateManager.cs | code | toggle subscription, error does not flip the boolean | stop |
| S9 | https://github.com/net-daemon/netdaemon/blob/dfc0b29d1187ea48fe665db7a7a4b9befdd373d3/src/AppModel/NetDaemon.AppModel/Internal/Application.cs (and `AppModelContext.cs`, `NetDaemonRuntime.cs`) | code | per-app load/unload, serial startup, no lock | both |
| S10 | https://netdaemon.xyz/docs/user/advanced/application_lifecycle/ | docs | disabled app "will not be started again unless NetDaemon is restarted or the app is enabled again" | stop |
| S11 | https://github.com/node-red/node-red/blob/3d7a7c4b7432a52189bce4fc53fbdd8b8e281252/packages/node_modules/@node-red/runtime/lib/flows/index.js | code | before/after diff, `runtimeFlowState`, `disabled` flows | both |
| S12 | https://github.com/node-red/node-red/blob/3d7a7c4b7432a52189bce4fc53fbdd8b8e281252/packages/node_modules/@node-red/runtime/lib/api/flows.js | code | mutex on deploy/add/update/delete; `setState` not under it | converge |
| S13 | https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/config_entries.py | code | `disabled_by`, `setup_lock`, reload, setup retry | both |
| S14 | https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/components/automation/entity.py#L420-L456 | code | restore-state vs `initial_state` precedence | stop |
| S15 | https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/components/automation/util.py#L236-L305 | code | reload keeps entities whose name and `raw_config` match | converge |
| S16 | https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/helpers/service.py#L1120-L1200 | code | `ReloadServiceHelper` serializes and coalesces reloads | converge |
| S17 | https://github.com/home-assistant/core/blob/1ce107a3acc0a160c57ab9aeef23542bb72c66ae/homeassistant/helpers/restore_state.py | code (constants and remove hook only) | state saved on entity removal; periodic dump, 7-day expiry | stop |
| S18 | https://github.com/Supervisor/supervisor/blob/abc60468ea4b78c446cf3a194f6fccb83d90f670/supervisor/process.py#L656 (and `supervisord.py`, `supervisorctl.py`, `rpcinterface.py`, `options.py`) | code | state machine; `update` = diff then stop/remove/add | both |
| S19 | https://github.com/Supervisor/supervisor/issues/214 | issue, open | `update` restarts a manually stopped program whose config changed; requested opt-out not added | stop, limitation |
| S20 | https://github.com/Supervisor/supervisor/issues/591 | issue, open | persisted `disable`/`enable` requested; comments report a maintainer declining as confusing (second-hand quote); symlink-directory workaround | stop, limitation |
| S21 | https://github.com/moby/moby/blob/60aed13a8b0e4a2a80865df57b4ffd6facb7958a/daemon/kill.go#L96 (and `start.go`, `monitor.go`, `daemon.go`, `internal/restartmanager/restartmanager.go`, `restart.go`) | code | `HasBeenManuallyStopped` checkpointed | stop |
| S22 | https://github.com/Unitech/pm2/blob/0ee4aa2955066f704cf76eba284affe35e61f508/lib/God.js#L105-L125 (and `God/ActionMethods.js`, `API.js`, `API/Startup.js`, `Client.js`, `Watcher.js`) | code | `stopped` status in dump; stop also stops watch | stop |
| S23 | https://github.com/kubernetes/kubernetes/blob/83ac48fc3a61a6e5a05246f1b1f73147d353c33c/pkg/kubelet/kuberuntime/kuberuntime_manager.go#L689 (and `container/helpers.go`, `pod_workers.go#L785`) | code | hash of applied spec on the running container; per-pod worker | converge |
| S24 | https://github.com/kubernetes/client-go/blob/cd977426cd2cf215e1437a2976dbba3e62e8ed29/util/workqueue/queue.go#L246 | code | dirty/processing sets | converge |
| S25 | https://github.com/kubernetes-sigs/controller-runtime/blob/2d47743cb31c055d319b7d84e71babc85a0b52e6/pkg/internal/controller/controller.go | code | rate-limited requeue on error | converge |
