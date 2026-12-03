---
topic: "How HA add-ons anchor backup_exclude and whether they guard against collisions"
date: 2026-12-03
status: Draft
---

# Prior Art: Anchoring `backup_exclude` in Home Assistant add-ons

## The Problem

Spec 167 moves hassette's `data_dir` into the add-on's `addon_config` folder, next to user files. The add-on's `backup_exclude` list (`uv_cache`, `hassette.db*`, `hassette-state.db*`, `*/store/store.db*`) keeps live SQLite files out of backups so restore uses the snapshots. Three review rounds on PR #4583 kept landing on that list. Bare names match a user's file of the same name at any depth. Securetar prunes a matched directory's whole subtree, so bare `uv_cache` would also drop an owned app store under `data/<app>/uv_cache/store/`, including its snapshot. And the list is hand-mirrored across two repos. The question: do comparable add-ons guard against any of this, and how?

## How We Do It Today

The list lives in `NodeJSmith/hassette-addon` `hassette/config.yaml` (merged in hassette-addon#8) and is mirrored in `tests/unit/core/test_database_snapshot.py` (`ADDON_BACKUP_EXCLUDE`). The mirror checks each file's own path only, so it can't see directory pruning. `UV_CACHE_DIR=/data/uv_cache` (`docker/addon/run.sh`), at the root of the private data folder. D5 in `design/specs/167-addon-state-in-config/design.md` accepted the user-file collision for exactly-named files and documented it.

## Supervisor matching semantics

Code: `supervisor/apps/app.py:1791-1810` (the add-on backup code now lives under `supervisor/apps/`, "app" is the renamed "add-on").

```python
def _is_excluded_by_filter(self, origin_path: Path, arcname: str, item_arcpath: PurePath) -> bool:
    """Filter out files from backup based on filters provided by app developer.

    This tests the dev provided filters against the full path of the file as
    Supervisor sees them using match. This is done for legacy reasons, testing
    against the relative path makes more sense and may be changed in the future.
    """
    full_path = origin_path / item_arcpath.relative_to(arcname)
    for exclude in self.backup_exclude:
        if not full_path.match(exclude):
            continue
        return True
    return False
```

Call sites (`app.py:1856-1873`): data folder and config folder each get their own `atomic_contents_add`, same filter, same patterns:

```python
atomic_contents_add(backup, self.path_data,
    file_filter=partial(self._is_excluded_by_filter, self.path_data, "data"), arcname="data")
if app_config_used and self.path_config.is_dir():
    atomic_contents_add(backup, self.path_config,
        file_filter=partial(self._is_excluded_by_filter, self.path_config, "config"), arcname="config")
```

Facts, each from code:
- **Matcher is `pathlib.PurePath.match`** (not fnmatch on a string, not a regex). It is right-anchored for a relative pattern: the pattern's segments must match the last N segments of the path. An absolute pattern must match the whole path. `*` does not cross `/`; `**` behaves like `*` in `match` (I confirmed on Python 3.13 and 3.14 that `**/uv_cache` matches `.../x/uv_cache`; it acts as one segment, and `**` support was requested in closed PR home-assistant/supervisor#3042, closed unmerged: "can't get it to work without an external dependency").
- **The matched string is the full path as Supervisor sees it**, not the in-archive path or the path relative to the folder. The docstring says so and calls it "legacy".
- **Host-path shapes.** `SUPERVISOR_DATA = Path("/data")` (`const.py:36`), `APPS_DATA = apps/data` (`config.py:44`), `APP_CONFIGS = app_configs` (`config.py:59`). So inside Supervisor:
  - private data folder: `/data/apps/data/<slug>/...` (e.g. `/data/apps/data/a1b2c3d4_hassette/uv_cache`)
  - addon_config folder: `/data/app_configs/<slug>/...` (e.g. `/data/app_configs/a1b2c3d4_hassette/hassette/uv_cache`)
  - The root item of each folder is also tested (`atomic_contents_add` calls `file_filter(PurePath(arcname))` first, which maps to the folder path itself).
- **The config folder is only backed up if the add-on maps it** (`app_config_used`, `app.py:983-988`: `MappingType.APP_CONFIG` or `ADDON_CONFIG` in `map_volumes`) **and the dir exists.** The same patterns apply to both folders.
- **Directory pruning** (`securetar/__init__.py`, `atomic_contents_add`/`_atomic_contents_add`): for each directory item, `if file_filter(item_arcpath): continue` runs before recursing, so a matched directory is skipped with its entire subtree.

Verified by running the real securetar function with the real filter shape on a temp tree (`sim.py` in this directory; Python 3.14):
- tree: `app_configs/abc_hassette/{hassette.db, apps/ok.py, apps/uv_cache/mine.py, hassette/uv_cache/}`, patterns `["uv_cache", "hassette.db"]`
- archive contents: `config, config/apps, config/apps/ok.py, config/hassette`. The user's `apps/uv_cache/mine.py` and `hassette/uv_cache` are both gone, and a user file named `hassette.db` at the config root is gone too.

**Anchoring, what actually works** (all outputs from `PurePath.match` on 3.12/3.13/3.14; slug `abc_hassette`):

| pattern | data `/data/apps/data/abc_hassette/uv_cache` | config `/data/app_configs/abc_hassette/uv_cache` | config `.../abc_hassette/apps/uv_cache` |
|---|---|---|---|
| `uv_cache` | match | match | match |
| `*_hassette/uv_cache` | match | **match** | no match |
| `/data/apps/data/*/uv_cache` (absolute) | match | no match | no match |
| `/data/app_configs/*/hassette/uv_cache` (absolute) | no | no (wrong dir) | no |
| `apps/data/*/uv_cache` | match | no | no |
| `*/store/store.db` | match (`<slug>/store/store.db`; needs any one parent segment) | match | n/a: also matches any `.../<dir>/store/store.db` at any depth in config |

So:
- **Yes, an absolute pattern works** (`/data/apps/data/*/uv_cache`), because the matched string is the absolute Supervisor-side path. It pins a pattern to the private data folder only; `/data/app_configs/*/<sub>/...` pins to the config folder only. Distinct root segments (`apps/data` vs `app_configs`) are what make this possible. Relative multi-segment suffixes (`apps/data/*/uv_cache`) work the same way.
- A slug-suffix anchor like `*_hassette/uv_cache` anchors to depth directly under the slug directory, but it matches in **both** folders (the slug dir name is the same in `apps/data/` and `app_configs/`). It stops deep nested collisions (`apps/uv_cache` no longer matches) but not a user dir at the config root named `uv_cache`.
- The slug prefix differs per install (`local_hassette` for a local add-on, `<8-hex-repo-hash>_hassette` for a repo add-on), so `*_hassette` covers both while hard-coding the hash would not.
- Caveat: the absolute form depends on Supervisor's internal mount point (`/data`) being stable; the docstring calls full-path matching "legacy" and says it "may be changed in the future" to the relative path. An absolute or `apps/data/...` pattern would silently stop matching if that change lands. (`*_<slug>/x`-style suffix patterns would also break under a relative-path change.) The test in Supervisor pins current behaviour only for bare and `*/x` shapes (`tests/backups/test_manager.py:2603-2630`, patterns `["test1", "*/test2"]`).
- Compared with a relative root: under today's matching, a bare pattern `x` only sees the last segment, so a pattern like `store/store.db` also matches `<anything>/store/store.db` at any depth.


## Patterns Found

### Pattern 1: Bare names and `*/name`, no guard against collisions
**Used by:** hassio-addons/app-node-red (`node_modules`, maps addon_config), techartdev/OpenClawHomeAssistant (`.cache`, `__pycache__`, ...; addon_config), WolframRavenwolf/hermes-ha-addon (`.cache`, `.npm`; addon_config), music-assistant (`cache.db`, ...), alexbelgium/portainer (`backups`), klein0r/iobroker (`iobroker/node_modules`, `.cache`; addon_config), home-assistant/apps piper (`*/uv-cache`, `*/downloads`; maps `share` only), home-assistant/apps deconz (`*/otau`).
**How it works:** pattern names the artifact, relying on right-anchored `PurePath.match`; it applies in every depth of both folders.
**Strengths:** one line, matches wherever the add-on's tool puts the artifact; works for deep unpredictable paths (`node_modules` inside user flows).
**Weaknesses:** a user file or directory with the same name anywhere in the config folder is dropped from backup, and a matched directory loses its whole subtree (verified in `sim.py`). Silent.
**Example:** https://github.com/hassio-addons/app-node-red/blob/main/node-red/config.yaml (`"node_modules"` next to `addon_config:rw`)
**Read:** app-node-red `node-red/config.yaml` (raw via gh, opened); OpenClaw `openclaw_assistant/config.yaml` (opened); hermes `hermes_agent/config.yaml` (opened); music-assistant `music_assistant/config.yaml` (opened); alexbelgium `portainer/config.yaml` (opened); iobroker `iobroker/config.yaml` (opened); piper and deconz `config.yaml` (opened).

### Pattern 2: Wildcard globs on cache/log dirs (`**/cache/**`, `*/logs/*`)
**Used by:** hassio-addons repository (jellyfin, calibre-web, freshrss, file-explorer, plex), alexbelgium (emby, jellyfin, immich, navidrome, plex, tdarr, bazarr), petersendev (sonarr, radarr, audiobookshelf), nginx-proxy-manager variants.
**How it works:** `**` is treated like `*` by `PurePath.match` (one segment), so `**/cache/**` is effectively `*/cache/*`. Excluding `X/*` excludes children but keeps the (empty) dir; `X/` (trailing slash is dropped by pathlib) excludes the dir.
**Strengths:** familiar glob look; matches the common names.
**Weaknesses:** cargo-cult `**` semantics that the matcher doesn't implement (PR #3042 never merged); `cache` dirs belonging to the user get caught the same as bare names; patterns go stale as upstream layouts change (alexbelgium #3120).
**Example:** https://github.com/alexbelgium/hassio-addons/blob/master/jellyfin/config.yaml
**Read:** alexbelgium jellyfin/plex/navidrome config.yaml (opened); hassio-addons/repository jellyfin config.yaml (opened); petersendev sonarr config.json (opened).

### Pattern 3: Multi-segment relative path (partial anchor)
**Used by:** WolframRavenwolf/hermes (`.hermes/hermes-agent/venv`, `lsp/node_modules`), klein0r/iobroker (`iobroker/node_modules`), KevinTaron/Rbillon59 n8n (`n8n/.n8n/crash.journal`), Navidrome-adjacent `data/artwork/...`, adguard (`*/adguard/data/querylog.*`), music-assistant (`collage_images/*`), timescaledb (`data/postgres/**`).
**How it works:** extra parent segments narrow the right-anchored match, so a collision now requires the same parent dirs.
**Strengths:** much lower collision probability; no dependence on the Supervisor mount path.
**Weaknesses:** still right-anchored, so `foo/.hermes/hermes-agent/venv` also matches; does not distinguish data from config folder.
**Example:** https://github.com/WolframRavenwolf/hermes-ha-addon/blob/main/hermes_agent/config.yaml#L17
**Read:** hermes config.yaml (opened); iobroker config.yaml (opened); KevinTaron n8n config.json (opened); adguard-home config.yaml (opened).

### Pattern 4: Slug-suffix anchor
**Used by:** heytcass/claude-terminal (`*_claude_terminal/.cache`, `*_claude_terminal/home/.claude/cache`). Only one found among ~100 surveyed.
**How it works:** `*_<slug-name>/` pins the path under the add-on's own slug dir (the repo hash prefix is wildcarded), so only the exact tree below the slug root matches.
**Strengths:** anchors to the slug root; covers local and repo-installed slugs. This is the idea the brief proposed (`*_hassette/uv_cache`).
**Weaknesses:** matches in both data and config folders (same slug dir name); a user file at that exact path under the config root is still excluded; assumes the slug suffix is stable.
**Example:** https://github.com/heytcass/home-assistant-addons/blob/main/claude-terminal/config.yaml#L79
**Read:** claude-terminal `config.yaml` (opened, with the author's comment block above the list).

### Pattern 5: Absolute Supervisor-side paths
**Used by:** MaxWinterstein/awtrix (`"/data/www/*"`), fredrikbaberg (`/data/klipper`, `/data/app`, `/data/web`), llamafilm/tesla-http-proxy (`/data/gnugpg`, `/data/password-store`), pssc/bliss (`/data/music`), ha-china (`/data`, `/data/tts`).
**How it works:** authors write container-side paths (`/data/...`). **Likely not working as intended**: the matched string is `/data/apps/data/<slug>/...`, not `/data/<x>`, so `/data/www/*` matches nothing (absolute pattern must match the full path). I showed this with PurePath.match semantics; I did not confirm these add-ons' behaviour in practice. These add-ons appear to mistake the container view for Supervisor's view.
**Strengths:** none verified.
**Weaknesses:** silent no-op excludes.
**Example:** https://github.com/llamafilm/tesla-http-proxy-addon (config.yaml, `/data/gnugpg`)
**Read:** `config.yaml`/`config.json` of awtrix, tesla_http_proxy, tsd, ai_hub_tts, bliss (opened); the no-op conclusion rests on `app.py:1801` + PurePath semantics (own run), not on those projects' behaviour.

### Pattern 6: Don't map `addon_config` / keep excludable state in `/data`
**Used by:** music-assistant, piper (share only), OpenCCU (`type: data`), arcane. With no config mapping, Supervisor doesn't back up the config folder at all (`app_config_used` false), so excludes only ever see the private `/data/apps/data/<slug>` tree, which the add-on owns.
**Strengths:** the collision surface is limited to files the add-on itself created.
**Weaknesses:** the user cannot hand-edit or see the files; not available when the goal is a user-visible folder (the hassette reason for moving).
**Read:** `app.py:983-988` and `:1866`; music-assistant/piper config.yaml map sections (opened).

## Anti-Patterns

- **Container-side `/data/...` patterns** (Pattern 5): no-op under full-path matching.
- **`**` expecting recursive semantics** (Pattern 2): not implemented; only works as one segment.
- **Excluding by upstream-layout name with no review** (alexbelgium #3120): list silently rots as upstream moves files.

## Gaps

- No Supervisor developer doc explains anchoring; the single sentence in `configuration.md` is all there is.
- No issue or bug report found where a user complained that `backup_exclude` dropped *their* file by name collision (searched `gh search issues "backup_exclude"` in supervisor and across GitHub; results above are all too-little-excluded or unrelated). I cannot show that peers have hit this; absence of reports is weak evidence of low incidence, since a dropped file is only noticed on restore.
- Zigbee2MQTT, Z-Wave JS UI, Frigate, mariadb configs not located (guessed paths returned nothing); appdaemon/influxdb/vscode have no `backup_exclude`.
- No peer found that documents the collision risk in a README next to its `backup_exclude`. Did not search READMEs exhaustively, only config files and the issue search.
- Git history of the "legacy reasons" docstring wasn't recoverable from the shallow-ish local clone (`git log -S` returned only the latest commit).

## Relevance to Us

- **Accepting the user-file collision is the norm.** Every add-on surveyed (about 100 configs) that maps `addon_config` uses bare or right-anchored names, and none documents or guards the collision. Hassette already goes further than peers: exact names, a mirror test, and a docs sentence (D5). A docs path forward ("rename or move it, or copy it elsewhere") is all that's left for user files.
- **The owned-state loss is ours alone.** Peers exclude rebuildable caches, so a collision costs a user file at most. Hassette's `uv_cache` collision can drop an owned `store.snapshot.db`, which is a data-loss bug, not a trade-off. It comes from one pattern only: `uv_cache` is the only entry that matches a directory, and the file-name entries can't prune a subtree hassette owns.
- **Anchoring that fixes it without new machinery:** `*_hassette/uv_cache` (Pattern 4, the one peer that anchors). It matches the data folder's `uv_cache` and, in the config folder, only a top-level `<config>/uv_cache`. Hassette never writes there, since owned state is under `<config>/data/`. If Supervisor switches to relative-path matching as its docstring warns, the pattern stops matching and the cache is backed up: a bigger backup, never a lost snapshot. Absolute patterns (`/data/apps/data/*/uv_cache`) pin harder but depend on Supervisor's mount layout, which was just renamed (`addons` → `apps`), so they're the fragile option.
- **The mirror test is the one piece of machinery worth extending.** Checking each ancestor directory against the patterns (modelling securetar's pruning) costs two lines and would have caught this finding. Fully modelling full host paths isn't needed if the test uses representative host paths already (`SUPERVISOR_CONFIG_FOLDER`, `SUPERVISOR_DATA_FOLDER`).
- **Hand-sync across two repos is what every peer does** (lists are hand-written in `config.yaml`); no peer generates them. Keep it.
- **D5 option B (renaming owned files) builds more than peers do** and isn't needed for the data-loss case; the slug anchor removes that by itself.

## Recommendation

1. Anchor the one directory pattern: `uv_cache` → `*_hassette/uv_cache`, in hassette-addon (follow-up PR) and the mirror. This removes the owned-snapshot loss, following the one peer that anchors (heytcass/claude-terminal), and fails safe if Supervisor changes matching.
2. Make the mirror model pruning (check the path and every parent), and add a case with an owned store under an instance named `uv_cache`.
3. Accept the remaining exact-name user-file collision, as every peer does, and add the path forward to the Data Folder docs (rename/move the file, or keep a copy outside the add-on folder).
4. Don't reopen D5 option B or add sync tooling; peers carry neither.

Coverage: Zigbee2MQTT, Z-Wave JS UI, Frigate and MariaDB configs weren't found. No bug reports of a user file dropped by collision were found, which is weak evidence because a dropped file only shows on restore.

## Sources

### Reference implementations
- home-assistant/supervisor `supervisor/apps/app.py:1791-1873` — `_is_excluded_by_filter` (full host path, `PurePath.match`), per-folder `atomic_contents_add` calls
- home-assistant/supervisor `supervisor/const.py:36`, `supervisor/config.py:44,59` — host-path layout
- securetar `atomic_contents_add` — filter runs before recursion (directory pruning)
- https://github.com/heytcass/home-assistant-addons/blob/main/claude-terminal/config.yaml — slug-anchored patterns
- https://github.com/hassio-addons/app-node-red/blob/main/node-red/config.yaml — bare `node_modules` beside `addon_config:rw`
- https://github.com/WolframRavenwolf/hermes-ha-addon/blob/main/hermes_agent/config.yaml — multi-segment relative patterns
- https://github.com/alexbelgium/hassio-addons/blob/master/jellyfin/config.yaml — `**` glob cargo cult
- music-assistant, piper, deconz, iobroker, OpenClaw, portainer config files — bare-name pattern
- https://github.com/llamafilm/tesla-http-proxy-addon — container-side absolute patterns (no-op)

### Documentation and standards
- https://contributors.home-assistant.io/apps/reference/configuration/ — `backup_exclude` "files/paths (with glob support)", nothing on anchoring
- home-assistant/supervisor#3042 — `**` support, closed unmerged

### Earlier briefs
- design/research/2026-10-10-ha-addon-conventions/web-research-config.md — first survey of add-on `backup_exclude`
- design/research/2026-10-16-addon-sqlite-backup-snapshot/prior-art.md — why live SQLite files are excluded and snapshots carried
