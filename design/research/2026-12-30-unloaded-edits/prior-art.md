---
topic: "Showing that an edit isn't running yet"
date: 2026-12-30
status: Draft
---

# Prior Art: Showing that an edit isn't running yet

## The Problem

A tool with a separate reload step can restart something and still run the old version. If nothing says so, a successful reload reads as proof that the edit is live.

## How We Do It Today

An app's Reload restarts loaded code and config on purpose (spec 191); Reload changed reads edits. Knowledge of unread edits is split: `ConfigState.unread_files()` feeds only the Config page, `NEWER_CODE_NOTE` is worked out inside one pass, and `pending` holds settings waiting for a restart. App Detail shows none of them.

## Patterns Found

### 1. Say nothing; document it (or avoid it by auto-reloading)

**Used by:** AppDaemon, pyscript, Node-RED (disk edits), Home Assistant (YAML edits), Prometheus (auto-reload off), Grafana datasources, Kubernetes ConfigMaps.

**How it works:**
- AppDaemon: `production_mode: true` skips `check_app_updates()` entirely. The docs say changes are checked "only on restart"; the API reference points to an app-update check, and SIGUSR2 reloads modified code/config. No staleness indicator was found. This is Hassette's situation exactly.
- pyscript: watchdog watches the folder and reloads; `reload` compares file, mtime and app config.
- Node-RED: the runtime does not watch the flows file (no watcher found in `runtime/lib`; forum maintainer-community answer agrees). "Restart Flows" re-reads storage, so restarting does pick up disk edits.
- HA: the YAML tools page offers Check configuration, Restart and per-domain Reload buttons, with no "you have unread edits" state. No mtime check for `configuration.yaml` was found; the exception is YAML Lovelace dashboards, which compare mtime on each load and re-read.

**Strengths:** no machinery, no false positives.
**Weaknesses:** confusion about whether the edit is live. AppDaemon #877 is a user restarting an app and still getting the old module's error (a reload-scope bug, closed; same symptom).
**Example:** https://github.com/grafana/grafana/issues/12878 (maintainer: datasources are configuration, and he does not expect them to reload on file change).
**Read:** AppDaemon `appdaemon/utility_loop.py` (~l.222), `docs/CONFIGURE.rst` l.170, `__main__.py` l.344; pyscript `custom_components/pyscript/__init__.py` (watchdog ~l.177, compare ~l.679); Node-RED `runtime/lib/api/flows.js`, `flows/index.js` l.78; HA `tools-yaml-config.ts`, `components/lovelace/dashboard.py` l.243; Prometheus `cmd/prometheus/main.go` l.1470-1545; Grafana: the issue; Kubernetes: secondary: Stakater docs.

### 2. One per-item "stale" bit, computed by the daemon, read by every surface

**Used by:** systemd, ESPHome device builder, Argo CD.

**How it works:**
- **systemd** exposes `NeedDaemonReload` as a D-Bus property per unit. Computed on demand: global outdated flag, else fragment/source mtime newer than at load, else drop-in list differs or drop-in mtime newer. Cost: a few `stat`s plus a drop-in path scan per query. `systemctl status`, `start`/`restart` and `cat`/`edit` output all read it. It is printed **with the command to run**. On restart it does not refuse: it enqueues the job, then warns "The unit file, source configuration file or drop-ins of X changed on disk. Run 'systemctl daemon-reload'".
- **ESPHome** sets `has_pending_changes` per device: if both the compiled and device-broadcast config hashes are known, pending iff they differ; else no binary means pending; else YAML mtime newer than binary. The frontend shares one predicate (`showPendingChanges`) across card, table, drawer and device page. The "Modified" mark sits with an Install button (or one-click Update). Cost: hashes come from background `--only-generate` runs, plus mDNS observation and a `pending_changes_via_hash` trust flag, which is considerably more machinery.
- **Argo CD** computes desired-vs-live diff per application (`OutOfSync`), cached, using one of several diff strategies.

**Strengths:** no surface can disagree with another; new surfaces get it for free; per-item granularity says what to act on.
**Weaknesses:** false positives are the main failure. mtime flags touch-only and revert edits; systemd #17730 showed a warning that survived `daemon-reload` (drop-in mtime comparison bug), with a companion report #17312. ESPHome added hashing because mtime ticks on whitespace-only edits.
**Example:** https://github.com/systemd/systemd/blob/30acb0a/src/core/unit.c
**Read:** systemd `core/unit.c`, `core/dbus-unit.c`, `systemctl/systemctl-util.c`, `-start-unit.c`, `-edit.c`, `-show.c`; ESPHome `helpers/device_yaml/_loading.py` l.517, `controllers/devices/state_callbacks.py`, frontend `util/device-sync.ts`, `dashboard/device-drawer.ts` ~l.400; Argo: the diff-strategies doc.

### 3. "Needs a full restart" declared by the code that knows, held in one shared state

**Used by:** Home Assistant, PostgreSQL.

**How it works:**
- **HA** `SystemState.home_assistant_restart_sources` is a set of integration domains, set by `async_set_home_assistant_restart_required(hass, domain)` (failed unload, entity enabled with no reloadable config entry, and similar). Nothing is compared with disk. It is subscribed to by the config dashboard (warning alert listing "Requested by: ...", **Restart button in the alert**), by automation triggers and conditions, and can be dismissed by an admin.
- **PostgreSQL** `pg_settings.pending_restart` is per setting. It is set while processing the config file on reload, when a restart-only parameter differs; it is cleared if the value is put back. It therefore says nothing about an edit that was never reloaded. `pg_file_settings` answers the other question by reading the **current** files at query time, with per-entry `applied` and `error` ("setting cannot be changed..."). `pg_ctl reload` prints only "server signaled"; restart-only parameters go to the server log.

**Strengths:** cheap, exact, no false positives from file timestamps; one answer for many consumers.
**Weaknesses:** only as complete as the declarations; in PostgreSQL, silent until someone reloads, and nothing is pushed to the person.
**Example:** https://github.com/home-assistant/core/blob/1be42ca/homeassistant/helpers/system_state.py
**Read:** HA `helpers/system_state.py`, `config_entries.py` ~l.1290/4766, frontend `panels/config/dashboard/ha-config-dashboard.ts` ~l.370-590, `translations/en.json` l.3304; PG `src/backend/utils/misc/guc.c` ~l.450, 3693, `doc/src/sgml/system-views.sgml` ~l.1204, 3883.

### 4. Track the editor's unsent changes, and guard against overwriting

**Used by:** Node-RED.

**How it works:** the editor keeps its own dirty state: per-node change markers (`changed || moved`), the Deploy button enabled only when dirty, and a leave-page warning "You have undeployed changes". Across editors, deploy sends the `rev` (sha256 of flows); a mismatch returns 409 and opens review/merge/overwrite. Other open editors get "The flows on the server have been updated" with a Review button.
**Strengths:** exact, per node, action beside the message.
**Weaknesses:** only covers edits made in the editor. A file edited on disk produces no mark; by inference from the code, a later Deploy overwrites it, since the `rev` compared is the runtime's in-memory one (not tested).
**Example:** https://github.com/node-red/node-red/blob/3d7a7c4/packages/node_modules/%40node-red/editor-client/src/js/ui/deploy.js
**Read:** `editor-client/src/js/ui/deploy.js`, `ui/view.js` ~l.1351, `runtime/lib/api/flows.js` l.75-85, `runtime/lib/storage/index.js` l.80-98.

### 5. Report reload *failure* as a global signal

**Used by:** Prometheus, Home Assistant.

**How it works:** Prometheus sets `prometheus_config_last_reload_successful` and a UI notification when a reload fails, cleared on success. With `--enable-feature=auto-reload-config` it polls a checksum; the checksum is never exposed as "unread edit". HA validates configuration before reload-all/restart and refuses, with a persistent notification for restart.
**Strengths:** covers the dangerous case (you think it applied, it did not).
**Weaknesses:** does not cover "you never asked".
**Read:** Prometheus `cmd/prometheus/main.go` l.1474-1545, 1808-1820; HA `components/homeassistant/services.py` ~l.155-175, 310.

## Anti-Patterns

- **Comparing mtimes against the wrong baseline** yields a warning that the offered fix cannot clear (systemd #17730).
- **One flag answering two questions.** PostgreSQL keeps "needs restart" and "what would the file do" separate; conflating them would make either wrong before a reload.

## Gaps

- NetDaemon: found no file watcher by grepping the clone; its docs describe source-deploy compiling at runtime, but how it reports unread edits was not established. No claim is made.
- nginx, Caddy, Traefik: search results only, nothing opened; no claim is made.
- No experience report was found specifically about AppDaemon production mode causing stale-code confusion.

## Relevance to Us

The closest peers (AppDaemon in production mode, Home Assistant YAML, Node-RED for files edited on disk) say nothing, so silence is normal among peers. systemd and ESPHome keep one marker worked out by the backend and read by every surface, beside the way to apply it. Neither blocks a restart of the old version.

## Recommendation

One backend answer, in the shape of systemd's: computed on read, shown with the control that applies the edit, and repeated after a Start or Reload that didn't read it. Compare app files by content, checking file times first, because time-only comparison causes false warnings (systemd #17730). Keep "needs a restart" a separate fact in the same answer, as PostgreSQL does. Saying nothing and documenting it is the peer-normal alternative.

## Sources

| Source | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/systemd/systemd/blob/30acb0a/src/core/unit.c (`unit_need_daemon_reload`) | code | yes | One per-unit boolean from mtimes and the drop-in list | high |
| https://github.com/systemd/systemd/blob/30acb0a/src/systemctl/systemctl-start-unit.c | code | yes | Start/restart proceeds, then warns | high |
| https://github.com/systemd/systemd/issues/17730 | issue | yes | False "changed on disk" that reload did not clear | high |
| https://github.com/node-red/node-red (deploy.js, red.js, api/flows.js, storage/index.js) | code | yes | Tracks editor-vs-server, not disk-vs-running | high |
| https://discourse.nodered.org/t/updating-flow-json-while-while-node-red-is-running-as-a-service-recommended/80387 | forum | yes | "A running version of node-red does not look at the flows file" | high |
| https://github.com/home-assistant/core (helpers/system_state.py, config_entries.py) | code | yes | Shared "restart required" state, declared by code | high |
| https://github.com/home-assistant/frontend (ha-config-dashboard.ts, tools-yaml-config.ts) | code | yes | Restart banner with button; YAML page has no staleness state | high |
| https://github.com/postgres/postgres (guc.c, system-views.sgml) | code, docs | yes | `pending_restart` and `pg_file_settings` answer different questions | high |
| https://github.com/esphome/device-builder + frontend | code | yes | "Modified" badge from hash, mtime fallback, Install button beside | high |
| https://github.com/AppDaemon/appdaemon (utility_loop.py, CONFIGURE.rst) | code, docs | yes | Production mode stops checking | high |
| https://github.com/AppDaemon/appdaemon/issues/877 | issue | yes | Users confused by cached modules after app reload | medium |
| https://github.com/custom-components/pyscript | code, docs | yes | Watches files and auto-reloads | medium |
| https://github.com/prometheus/prometheus (cmd/prometheus/main.go) | code | yes | Reports failed reloads, not unread edits | medium |
| https://github.com/grafana/grafana/issues/12878 | issue | yes | Datasource file edits need restart; open, "awaiting more evidence" | medium |
| https://docs.stakater.com/reloader/main/concepts/comparisons/reloader-vs-checksum-annotations.html | docs | yes | Kubernetes leaves pods stale by design; add-ons close the gap | low |
| https://argo-cd.readthedocs.io/en/stable/user-guide/diff-strategies/ | docs | yes | OutOfSync is a desired-vs-live diff | low |
