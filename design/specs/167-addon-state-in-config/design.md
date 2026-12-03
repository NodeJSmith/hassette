# Design: Keep the add-on's owned state in its config folder

**Date:** 2026-12-03
**Status:** built
**Mode:** sketch
**Issues:** #4542
**Prior art:** design/research/2026-11-19-persistence-model/research.md

## Summary

Specs 163 and 164 refuse a corrupt or too-new owned-state file in place: the file is left alone and every instance that needs it fails with `StoreRefusedError`. The fix is a human restoring or deleting the file. In the Home Assistant add-on that fix is impossible today, because `data_dir` is the add-on's private `/data`, which Samba, the editors and the terminal add-ons can't reach (`docs/pages/troubleshooting.md`, both refused-file sections). #4542 originally asked for an in-app reset action to work around that. This change removes the cause instead: the add-on's `data_dir` is set to a subfolder of the add-on config folder (`/config` in the container, `app_configs/<repo>_hassette/` from Samba or Studio Code Server), where AppDaemon's add-on also keeps its persistent namespace files (`<config_dir>/namespaces/`, `appdaemon/state.py`). A refused file is then fixed by hand on every install type: stop Hassette, then delete or restore the file and its `-wal`/`-shm` files, plus, in the add-on, its `.snapshot.db` (D6).

In scope: the add-on's `data_dir` (D3), with no move of earlier files (D2); `docker/addon/run.sh`, `docker/addon/backup_pre.sh` and `tests/unit/test_addon_image.py`; the refusal suggestion text in `src/hassette/exceptions/storage.py`; the docs (`docs/pages/troubleshooting.md`'s Store File Refused and Entity State File Refused sections, `docs/pages/getting-started/addon/configuration.md` and `operating.md`); rewriting #4542 (D4); and the pending spec 165 `backup_exclude` follow-up in `NodeJSmith/hassette-addon`. Out of scope: any in-app reset action, any change to how stores are refused, plain Docker and source installs (D3), and the telemetry database and uv cache, which stay in `/data`.

Homes:
- The add-on's `data_dir`: one `ENV` in `docker/addon/Dockerfile` (D3).
- The backup exclusions: `backup_exclude` in `hassette/config.yaml` in `NodeJSmith/hassette-addon`, which Supervisor reads, mirrored by hand in `tests/unit/core/test_database_snapshot.py` (D5).
- `run.sh`'s restore step and `backup_pre.sh` read `${HASSETTE__DATA_DIR}` instead of the `/data` literal. The existing migration-only telemetry snapshot cleanup (`rm -f /data/backup/hassette-snapshot.db …`) stays as it is, still pointing at `/data`.

## Posture

- **Failure handling:** loud failure. A failed startup glue step halts `run.sh` through `addon_halt` with a remedy, as the restore step does. No retries.
- **Compatibility:** plain Docker and source installs are unchanged; earlier add-on files are covered by D2.
- **Scope:** minimal: point the add-on's `data_dir` at the config folder, update the glue, tests, docs and suggestion text, and land spec 165's pending `backup_exclude` follow-up in `hassette-addon`. Refusal behavior stays as specs 163/164 built it; no reset action.
- **Rollout:** ships in the next release. The `hassette-addon` `backup_exclude` change (hassette-addon issue #7) merges before or with the hassette release, not after it as spec 165's Rollout had it: no released image writes owned state (D2), so excluding the live files first drops nothing from any released install's backup, while merging after would leave a window in which backups carry live, possibly torn, owned files that restore keeps over their snapshots (ship-time challenge).
- **Hardening:** project defaults.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: Where in the add-on config folder does `data_dir` go?

**Situation:** The add-on config folder (`/config`) already holds the user's `hassette.toml`, `apps/` and `.web_api_token`. `data_dir` holds `hassette-state.db` and one directory per `store_key` (`my_app/default/store/store.db`, or `household/store/store.db`), so it can't be `/config` itself: a `store_key` would sit beside, or collide with, the user's own folders. The name is user-visible (docs, error messages, Samba), and backups and the add-on image carry it, so it's hard to move again once released.

**Deciding factor:** a user who opens the folder can tell what it is and that it isn't theirs to edit casually, and the docs can name it in one phrase.

| | A: `/config/data` | B: `/config/.storage` (hidden, like HA) | C: `/config/state` |
|---|---|---|---|
| Matches the `data_dir` setting name used in docs and errors | yes | no | no |
| Visible in Samba and Studio Code Server | yes | Studio Code Server shows dotfolders; Samba clients often hide them by default, which hampers the one fix this change exists for | yes |
| Confusable with the private `/data` | a little (the docs say "the `data` folder in your add-on folder") | no | no |
| Signals "managed by Hassette" | weakly | strongly (HA users know not to touch `.storage`) | moderately |
| What peers do | AppDaemon: a plain visible `namespaces/` folder in its config dir (`appdaemon/state.py`, `namespace_path`) | HA core: `.storage/` in its config dir (persistence-model research, peer table) | none known |

**Recommendation:** A, because it matches the setting name every error and doc already uses (`data_dir`), and stays visible in every client, which is the point of the move. AppDaemon also uses a plain visible folder.
**Pick B instead if** you'd rather follow HA and discourage casual edits more than you value one-step visibility in Samba. **Pick C instead if** the `data`/`/data` confusion worries you more than the name mismatch.
**Reversibility:** hard once released (installs, backups and docs carry the path).
**Ratified:** Chose `/config/data` over `/config/.storage` or `/config/state`, to match the `data_dir` name and stay visible in every client, accepting two folders named `data` inside the container (`/data` then holds only telemetry, the uv cache and Supervisor's `options.json`), and that live databases sit where Samba, the editors and git sync can reach them, as AppDaemon's `namespaces/` and HA's `.storage/` do (users who put the folder under git exclude `data/` themselves; `configuration.md` says the folder holds live databases).

### D2: Does anything move earlier owned-state files from `/data`?

**Situation:** `hassette-state.db` (#4549), the add-on's owned-state snapshots (#4566, spec 165) and `store.db` (#4573, spec 166) all landed after `v0.68.0`, the newest release; no tag contains them, and `v0.68.0` writes only the old pickled `<cache_key>/cache/cache.db`, which spec 166 D4 already resets by construction and leaves unread. So the release carrying this change is the first to write owned state, and no released add-on install has any to move. Only installs running unreleased builds from `main` have these files in `/data`.

**Deciding factor:** no migration-only code for a population no release created (pre-v1: clean breaks over migration code).

| | A: No move: owned state starts in `/config/data` | B: One-time `relocate` move from `/data` at start |
|---|---|---|
| Released installs | nothing to move | nothing to move |
| Unreleased `main` builds | their `/data` stores are left behind; the store starts empty | moved |
| Code removed later | none | a CLI command, a `run.sh` step, a commit protocol and its tests |
| What peers do | none known | the AppDaemon add-on moved its data folder once in v0.15.0 (hassio-addons/app-appdaemon release notes), for a released layout |

**Recommendation:** A, because the move would only serve unreleased builds, which the pre-v1 rule doesn't protect.
**Pick B instead if** you know of add-on users running `main` builds whose stores matter.
**Reversibility:** easy.
**Ratified:** Chose no move over a one-time `relocate`, because no release has written owned state to `/data`, accepting that installs running unreleased `main` builds start their stores and entity values empty, and that spec 166's leftover `cache/cache.db` files stay unreachable in the add-on's `/data`, as spec 166 D4 already accepts.

### D3: Where is the add-on's `data_dir` set, and does the plain image's default change?

**Situation:** The plain image's `Dockerfile` sets `HASSETTE__DATA_DIR=/data`, and plain Docker users mount `/data` as a volume they control, so they can already reach their files. The add-on image is its own layer, `docker/addon/Dockerfile` (`FROM ${BASE_IMAGE}`), which adds the glue, a HEALTHCHECK and the ENTRYPOINT. An `ENV` there is in the container's own environment, which `run.sh` and `backup_pre.sh` (run by Supervisor with `docker exec`) both inherit.

**Deciding factor:** fix the add-on without moving anyone else's files, with one owner for the add-on's path.

| | A: `ENV HASSETTE__DATA_DIR=/config/data` in `docker/addon/Dockerfile`; scripts read the variable | B: `run.sh` export plus a `backup_pre.sh` literal, tested pairwise | C: Change the plain image's default too |
|---|---|---|---|
| Plain Docker users' files | unchanged | unchanged | moved |
| Places the add-on path is written | one | three (`run.sh` export, restore argument, `backup_pre.sh`) | one |
| `docker exec` sessions see the right path | yes | no (they see the base image's `/data`) | yes |
| What peers do | none known | none known | none known |

**Recommendation:** A, because it reaches the same goal as B with a single owner, using a layer that already exists.
**Pick B instead if** every add-on-pinned setting should live together in `run.sh`. **Pick C instead if** you want one layout everywhere and accept moving plain Docker users' files.
**Reversibility:** easy.
**Ratified:** Chose `ENV HASSETTE__DATA_DIR=/config/data` in `docker/addon/Dockerfile`, with `run.sh`'s restore step and `backup_pre.sh` reading `${HASSETTE__DATA_DIR}`, so the add-on image and its scripts agree on one data path and neither script hardcodes it (the comments in `run.sh` and `backup_pre.sh` that describe the old `/data` literal and the test that matched literals are rewritten to pin that), over a `run.sh` export with a `backup_pre.sh` literal or changing the plain image's default, to fix the add-on without moving plain Docker users' files and give the path one owner, accepting that this one add-on setting lives in the add-on Dockerfile rather than beside the other pins in `run.sh`.

### D4: What happens to #4542?

**Situation:** #4542 asks for an in-app reset action. This change makes that unnecessary by a different route.

**Deciding factor:** the issue history says what was decided and why.

**Recommendation:** retitle and rewrite #4542's body to this change (keep the original ask quoted under a "Superseded approach" line, with the reason: AppDaemon parity, no reset machinery), so the PR closes it. The edit is shown before posting.
**Pick closing #4542 as "not planned" with a new issue instead if** you want the original ask's history kept separate.
**Reversibility:** easy.
**Ratified:** Chose rescoping #4542 to this change (original ask quoted as superseded) over closing it with a new issue, to keep the decision's history in one place, accepting a rewritten issue body.

### D5: Which `backup_exclude` patterns keep live owned files out of backups?

**Situation:** Supervisor matches each `backup_exclude` pattern against the full path of every file in both `/data` and the add-on config folder with `PurePath.match`, which anchors on the right, so a pattern matches at any depth (Assumed). The patterns must exclude `hassette-state.db` and every app's `store.db`, each with `-wal`/`-shm`, and must not exclude any `*.snapshot.db`, which is what the backup carries. A `store_key` can span several path segments, and `PurePath.match`'s `*` matches one segment, so no pattern can anchor on `data/`: it can only match by name. Any name-based pattern also matches a user's own file of that name under `apps/`, which is a new exposure now that owned files share a folder tree with user files.

**Deciding factor:** no backup silently drops a user's file or carries no state, and drift in the patterns is caught by a test, not a restore.

| | A: Exact patterns + a test + document the remaining collision | B: Give owned files names no user would pick (reopens D1 or the store file name) | C: Accept the collision; document it only |
|---|---|---|---|
| User-file collision | narrowed to a user file at exactly `<dir>/store/store.db*` or named `hassette-state.db*`, documented | removed | documented |
| Snapshots never excluded | tested | still needs a test | untested |
| Cost | a pattern list, one test, one docs sentence | reopens a ratified user-visible path | a docs line |
| What peers do | HA's add-on backups leave out the recorder database through an `exclude_database` option (persistence-model research, storage table) | none known | none known |

**Recommendation:** A, because a test makes the any-depth matching visible and pins it, and the remaining collision fits in one docs sentence.
**Pick B instead if** you'd rather remove the collision by construction while the path is unreleased. **Pick C instead if** a user `store/store.db` is too unlikely to be worth a test.
**Reversibility:** easy (patterns and a test).
**Ratified:** Chose exact patterns (`hassette-state.db`, `hassette-state.db-wal`, `hassette-state.db-shm`, `*/store/store.db`, `*/store/store.db-wal`, `*/store/store.db-shm`, kept beside `uv_cache` and `hassette.db*`) held in the `hassette-addon` `config.yaml`, which Supervisor reads, with a hand-kept mirror in `tests/unit/core/test_database_snapshot.py` pinned so that, matched the way Supervisor matches them, they exclude every live owned file and sidecar at any depth and never exclude a snapshot, and one sentence in `docs/pages/getting-started/addon/configuration.md` naming the remaining collision, over renaming owned files or documenting only, to keep live files out of backups without dropping snapshots, accepting that the test mirror and the add-on repo's list (hassette-addon issue #7) are kept in sync by hand, as peers keep theirs hand-written in `config.yaml` (Akkudoktor-EOS, koush/scrypted, OpenCCU; ship-time challenge moved the list out of `src`, which had no reader for it) and that a user file at exactly `<dir>/store/store.db*` or named `hassette-state.db*` is excluded too.

### D6: What does the refusal suggestion in the log tell the user to delete?

**Situation:** Once the add-on's files are reachable, users will delete a refused file by following the `StoreRefusedError` suggestion in the log (`REFUSAL_SUGGESTIONS` in `src/hassette/exceptions/storage.py`). In the add-on, spec 165's start-up restore treats a snapshot with no live file beside it as a backup restore and copies it back (`restore_snapshot` in `src/hassette/core/database_snapshot.py`), so deleting only the live file brings the refused data back. The troubleshooting page already names the snapshot (`docs/pages/troubleshooting.md`, Store File Refused and Entity State File Refused); the suggestion text doesn't, and its two app-store entries omit `-wal`/`-shm` too.

**Deciding factor:** following the log's own suggestion works on every install type.

| | A: Suggestion names the sidecars and the add-on snapshot | B: Restore records its own state so a user deletion isn't read as a backup restore | C: Leave the suggestion; the docs cover it |
|---|---|---|---|
| Following the log works | yes | yes | no for add-on users |
| New state or mechanism | none (text) | a marker or lifecycle rule | none |
| Reopens a ratified decision | no | yes (spec 165's restore) | no |
| What peers do | HA renames a corrupt store and starts empty; it has no snapshot to restore (persistence-model research, peer table) | none known | none known |

**Recommendation:** A, because it fixes the path users actually follow with text in a file already in scope.
**Pick B instead if** users delete owned files for reasons other than a refusal often enough that every instruction needs the caveat. **Pick C instead if** install-specific wording shouldn't be in a framework-wide message.
**Reversibility:** easy.
**Ratified:** Chose having all four whole-file refusal suggestions name the `-wal`/`-shm` files and say that in the Home Assistant add-on the next start restores the `<name>.snapshot.db` (the last backup's copy), so deleting only the live files rolls back to it and deleting it too starts empty (ship-time challenge: the first wording offered only the reset and steered users into deleting their last good copy), over changing spec 165's restore or leaving it to the docs, to make the log's own fix work in the add-on, accepting add-on-specific wording in a framework message.

## Assumed

- Supervisor backs up the add-on config folder as `config` alongside `data`, filters both with the same `backup_exclude` patterns (matched against the full path with `PurePath.match`, so at any depth), and a restore empties and recopies both. Evidence: `home-assistant/supervisor` `supervisor/apps/app.py`, `backup()`, `_is_excluded_by_filter`, `_restore_data` (read 2026-12-03).
- The add-on maps its config folder read-write at `/config`. Evidence: `NodeJSmith/hassette-addon` `hassette/config.yaml` `map: - type: app_config, read_only: false`.
- The add-on's `backup_exclude` today lists only `uv_cache` and `hassette.db*`; excluding the live owned files is spec 165's pending follow-up, hassette-addon issue #7 (open; its body gates it on the first release with #4566 and spec 166, which Rollout now drops). Evidence: `hassette-addon` `config.yaml`; `design/specs/165-addon-owned-state-snapshots/design.md` (Rollout); `design/specs/166-app-store-json-values/design.md` (Assumed, issue #7).
- `backup_pre.sh` runs with the image's environment, not `run.sh`'s exports, so it sees an `ENV` set in the add-on image. Evidence: its header comment; `docker/addon/Dockerfile` (`FROM ${BASE_IMAGE}` layer); `tests/unit/test_addon_image.py`.
- `run.sh` seeds the config folder only when it is empty, so the seed must run before anything creates the `data_dir` subfolder, or a fresh install is never seeded. Evidence: `run.sh` seed step ("only into an empty folder").
- The token file stays where it is: `run.sh` sets `web_api.token_file` to `/config/.web_api_token` explicitly. Evidence: `run.sh` `HASSETTE__WEB_API__TOKEN_FILE`.
- Telemetry and the uv cache stay in `/data` through `run.sh`'s explicit `HASSETTE__DATABASE__PATH` and `UV_CACHE_DIR`. Evidence: `run.sh`.
- The restore and snapshot commands tolerate a `data_dir` that doesn't exist yet (a fresh install before Hassette's first start): the directory walk skips `FileNotFoundError` and a missing state file reads as absent. Evidence: `raise_walk_error` and `stat_or_none` in `src/hassette/core/database_snapshot.py`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] `hassette-addon` `backup_exclude` PR (issue #7) carrying the test's `ADDON_BACKUP_EXCLUDE` list, merged before or with the release (merged as hassette-addon#8)
- [x] Ship-time challenge

**Calls made during the build:**
- The test mirror `ADDON_BACKUP_EXCLUDE` holds the add-on's whole `backup_exclude` list (`uv_cache` and the telemetry `hassette.db*` too), not only the owned-file patterns: `config.yaml` then copies one list verbatim, and a test pins every entry.
- The refusal suggestions name the snapshot files as literals: `hassette.exceptions` can't import `hassette.core`, so a test pins the names against `snapshot_path_for`.
- Docs: a Data Folder section and a `data_dir` row in the owned-settings table on the add-on configuration page, plus an add-on note in the upgrading page's store-rename section, since 0.68's `cache.db` files stay behind in `/data`.
- Specs 165 and 166 are `built`, so their now-stale add-on `/data` statements and the removed `ADDON_EXCLUDE_PATTERNS` name get dated Addendum entries rather than body edits.
