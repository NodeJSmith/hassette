# Design: Snapshot owned-state files in add-on backups

**Date:** 2026-12-02
**Status:** built
**Mode:** sketch
**Issues:** #4297
**Prior art:** design/research/2026-10-16-addon-sqlite-backup-snapshot/prior-art.md

## Summary

The Home Assistant add-on takes hot backups of `/data`. Today `docker/addon/backup_pre.sh` writes a
consistent snapshot of the telemetry database only (`/data/hassette.db` to
`/data/backup/hassette-snapshot.db`, spec 129 D10). The owned-state files (`hassette-state.db` and each app's
`cache.db`) are tarred live, and in WAL mode the main file and `-wal` can be captured at different moments.
The persistence-model brief (`design/research/2026-11-19-persistence-model/research.md`, follow-up 4) and spec
129's 2026-11-19 D10 addendum move the snapshot from the observed file to the owned files. `hassette.db`
leaves add-on backups entirely.

This change:

- **Enumerates owned files** under `data_dir`: `data_dir/hassette-state.db` plus every `cache/cache.db` at any
  depth (a `cache_key` can span several path segments), skipping directories per D5. Snapshot lists the live
  files; restore lists their snapshot paths per D2 (whose live file may be missing). The file names come from
  one definition each: `STATE_DB_FILENAME` (`src/hassette/core/integration_store.py`) and new cache-path
  constants in `src/hassette/cache/`, which `src/hassette/app/app.py`'s cache path is rewritten to use. The
  live-to-snapshot name mapping (D2) is one function in the snapshot module.
- **Snapshots each one** with the existing backup-API mechanics in `src/hassette/core/database_snapshot.py`
  (temp file beside the target, rename, stale-temp cleanup), to the sibling path D2 names. It runs only from `backup_pre`
  (D1).
- **Restores** at add-on start under D3's rule, deleting stale `-wal`/`-shm` first, as today. A failed restore
  of any file halts the add-on start (`addon_halt`, as today); the next start restores whatever is still missing. The restore's
  temp file is fsynced before the rename and its directory after, so a power cut right after a restore can't
  leave an empty file that counts as live and is later snapshotted over the good copy.
- **Changes the CLI** (`src/hassette/core/database_snapshot_cli.py`) from `snapshot|restore <db> <snapshot>`
  to `snapshot|restore <data_dir>`. `backup_pre.sh` and `run.sh` pass `/data`. Both commands print one line per
  owned file with its path and outcome (restore: restored, with the snapshot's modified time so its age shows, live file kept, or no snapshot; snapshot: written,
  or skipped because there is no live file). `backup_pre.sh`'s failure message names the file that failed.
- **Removes the clean-stop snapshot** per D1: `database.shutdown_snapshot_path`
  (`src/hassette/config/models.py`), `DatabaseService.write_shutdown_snapshot()`, `core.shutdown_snapshot_task`
  and its call in `core.py`, the wait for it in `exit_after_run` (`src/hassette/server.py`), and `run.sh`'s
  pin. That includes `DatabaseService.shutdown_snapshot_task` and `log_shutdown_snapshot_outcome`, the
  `try/finally` nest in `Hassette._shutdown_children` that exists only for the snapshot, the docstrings and
  comments that mention it (`core.py`, `database_service.py`, `database_snapshot.py`), the setting's entry in
  `hassette.schema.json` (regenerated), `tests/integration/database/test_database_shutdown_snapshot.py`, the
  `snapshot` scenario in `tests/integration/exit_child.py`, and the snapshot cases in
  `tests/integration/test_exit_after_run.py`, `tests/unit/core/test_server.py` and `test_addon_image.py`. Tests in
  `tests/unit/core/test_core_coverage.py` that also pin "the foundation stage still runs when the stop stage
  raises" and the foundation order are edited to drop the snapshot, not deleted. Done when
  `grep -rniE "shutdown[ _]snapshot|clean[- ]stop snapshot|final database snapshot|time for the (database )?snapshot"`
  over `src/ tests/ docs/ docker/ hassette.schema.json` finds nothing, and a reader has checked the remaining
  `snapshot` hits in `operating/index.md` and `getting-started/addon/operating.md`. Removing a public `DatabaseConfig` field is a breaking change: the PR carries a `BREAKING CHANGE:`
  footer telling Docker and pip users who set `database.shutdown_snapshot_path` that it is gone and now ignored
  (`DatabaseConfig` doesn't reject unknown keys). Deletes the leftover telemetry snapshot per D4.
- **Updates the docs** that describe add-on backups or `database.shutdown_snapshot_path`:
  `docs/pages/getting-started/addon/configuration.md` (including its `database.path` row, which says the backup
  snapshot names that file), `getting-started/addon/operating.md` (including its stop-timeout and clean-stop
  snapshot wording), `getting-started/docker/snippets/docker-compose.yml`'s stop-grace comment,
  `core-concepts/database-telemetry.md` with its `snippets/database-telemetry/db_config.toml`,
  `operating/index.md`, and `troubleshooting.md`'s reset recipes (D3). The add-on operating page says to take
  backups while the add-on is running (D1). Docker's 60 s stop grace period stays as shutdown headroom; only
  the text that justifies it by the snapshot is reworded.

Out of scope: a user-facing snapshot or restore command (the brief's 2026-12-01 scope trim), integrity checks,
other files apps write under `data_dir`, and the hassette-addon repo's `config.yaml`. That repo's
`backup_exclude` change is a follow-up issue there (see Posture: Rollout); its `timeout: 60`, raised from 45 for
the clean-stop snapshot (NodeJSmith/hassette-addon#2), can go back down in the same follow-up.

## Posture

- **Failure handling:** loud. A failed snapshot exits non-zero from `backup_pre`, which drops the add-on from
  that backup with the reason in the add-on log (spec 129 D10, and all four snapshot peers in the prior-art
  brief). Whether a single file's failure fails the whole hook is D6.
- **Compatibility:** break freely (pre-v1). `database.shutdown_snapshot_path` may be removed or renamed. Backups
  taken before this change restore cleanly: they carry the live owned files, so the live files are present and
  restore does nothing.
- **Scope:** minimal. Add-on only, no integrity check, no user-facing command.
- **Rollout:** ships outright. The hassette-addon `config.yaml` exclude change merges only after the hassette
  release containing this ships: excluding the live owned files before the image writes snapshots would drop
  them from backups. The hassette-addon follow-up issue names the minimum add-on `version` (the first
  release containing this change, which `bump-addon` writes to `config.yaml`), and its exclude PR merges only
  once `config.yaml` is at or above it; that issue is where the ordering lives, not CI.
- **Hardening:** project defaults.
- **Altitude:** build; one session builds it.

## Decisions

### D1: Do snapshots run outside `backup_pre` (clean stop, start)?

**Situation:** Supervisor runs `backup_pre` only for a running add-on. A stopped add-on's backup carries
whatever snapshot is already on disk. Spec 129's 2026-10-16 addendum added a clean-stop snapshot for
`hassette.db`: `DatabaseService.write_shutdown_snapshot()` (`src/hassette/core/database_service.py`) writes
`database.shutdown_snapshot_path` last in shutdown (`src/hassette/core/core.py`, after the foundation stage, as
a shielded task that `exit_after_run` in `src/hassette/server.py` waits for), and `run.sh` pins that path. Once
the telemetry snapshot is dropped (D7), that snapshot is dead weight. The question is whether the owned files
get a clean-stop snapshot (and a start snapshot for an add-on killed rather than stopped), or only the
`backup_pre` one, as the peers do. HA's routine backups (nightly, and before an update) run with the add-on up,
so `backup_pre` fires for them either way.

**Deciding factor:** fewest moving parts, given that routine backups all run while the add-on is up.

| | A: Snapshot on clean stop (moved to core with its shielded-task guarantees) and once at start after restore | B: Only `backup_pre` snapshots; remove the clean-stop snapshot |
|---|---|---|
| Stopped add-on's backup (stop, then back up to migrate) | Owned state as of the stop | Owned state as of the last backup taken while running, usually the nightly |
| Add-on never backed up while running on this version, then backed up stopped | Owned state as of its last start | No owned state (live files excluded, no snapshot yet) |
| Moving parts | A bool setting pinned by `run.sh`, the shielded shutdown task and `exit_after_run`'s wait carried over to core, a start call in `run.sh`, and a failure policy for both (they can't share D6's) | Remove `database.shutdown_snapshot_path`, `write_shutdown_snapshot()`, `shutdown_snapshot_task`, the core shutdown call, `exit_after_run`'s wait and their tests; nothing replaces them |
| Shutdown and start time | A copy pass at each, racing Supervisor's 60 s kill at stop | None |
| What peers do | No peer snapshots at stop or start | Pattern 3 peers: Alarm Actions ships the stale snapshot, OpenAmpere ships none |

**Recommendation:** B. Every routine backup runs while the add-on is up, so A's two passes only help someone
backing up a stopped add-on, and they cost a setting, a shielded shutdown task, a start pass and their own
failure policy. The add-on docs say to take backups while the add-on is running and that a stopped add-on's
backup holds the snapshot from its last running backup.
**Pick A instead if** you expect users to stop the add-on before backing it up (for example to migrate) and
want that backup current.
**Reversibility:** easy (adding a clean-stop pass later is additive)
**Ratified:** Chose only `backup_pre` snapshots (clean-stop snapshot and its setting, shielded task and exit wait removed; no start snapshot) over snapshotting on clean stop and at start, to match the peers and drop that machinery, accepting that a stopped add-on's backup carries the snapshot from its last running backup, or no owned state if it was never backed up while running on this version; the add-on docs say to back up while the add-on is running.

### D2: Where do the snapshots live?

**Situation:** the live files will be excluded with patterns like `hassette-state.db*` and `*/cache/cache.db*`.
Supervisor matches each pattern with `PurePath.match` against the full path, anchored at the right
(`supervisor/apps/app.py`, `_is_excluded_by_filter`), so a pattern applies at any depth. A snapshot whose path
also matches is silently left out of the backup. For example, mirroring the tree into
`/data/backup/<cache_key>/cache/cache.db` would match `*/cache/cache.db*`.

**Deciding factor:** no snapshot path can ever match an exclude pattern, and restore needs no path mapping.

| | A: Sibling files with a distinct name: `hassette-state.snapshot.db` beside `hassette-state.db`, `cache.snapshot.db` beside each `cache.db` | B: A mirrored tree under `/data/backup/`, with renamed files (`backup/hassette-state.snapshot.db`, `backup/apps/<cache_key>/cache.snapshot.db`) |
|---|---|---|
| Safe from the exclude patterns | Yes: neither name starts with `hassette-state.db` or `cache.db` | Yes, with the same renames |
| Restore mapping | None: the live file is the snapshot's sibling | Map each snapshot path back to `data_dir/<cache_key>/cache/cache.db`; the walk must skip `backup/` |
| An app's data directory deleted by hand | Its snapshot goes with it | An orphaned snapshot stays and is restored by D3's rule |
| Clutter | One extra file in each cache directory (in `/data`, which add-on users can't browse) | Everything in one directory |
| What peers do | Peers snapshot one file, so they don't face this. Alarm Actions and HomeHoard put the snapshot beside the live DB, and OpenAmpere uses a separate directory | Same |

**Recommendation:** A. It needs no mapping, and deleting a directory deletes its snapshot too.
**Pick B instead if** you want every snapshot in one place for manual inspection.
**Reversibility:** easy before the hassette-addon excludes ship; a later move needs a one-time rename at start
**Ratified:** Chose sibling snapshot files (`hassette-state.snapshot.db`, `cache.snapshot.db` beside each live file) over a mirrored `/data/backup` tree, so no snapshot can match an exclude pattern and restore needs no path mapping, accepting one extra file in each cache directory. Restore recognizes only these two snapshot names (the exact inverse of the mapping), never another `*.snapshot.db` an app keeps in its own data.

### D3: When does start-up restore a snapshot?

**Situation:** `restore_snapshot()` restores when the live DB is missing and a snapshot exists. With one file,
"missing" meant a restore had just happened: Supervisor empties `/data` before extracting, and the backup
excludes the live file. With many files, a single missing file can also mean someone deleted it on purpose.
`docs/pages/troubleshooting.md` gives deleting `hassette-state.db` or a `cache.db` as the way to reset it. In
the add-on, `/data` is private, so only a user with a shell in the container can do that. A file deleted that
way would come back from its snapshot on the next start, because snapshots stay on disk between backups.

**Deciding factor:** every snapshot is restored after a backup restore, including after an interrupted
restore, with no new state.

| | A: Per file: restore each snapshot whose live file is missing | B: All or nothing: restore every snapshot only when no live owned file exists | C: A start marker excluded from backups decides once per set; restore per file while it is absent |
|---|---|---|---|
| After a Supervisor restore | Restores all (every live file is excluded) | Restores all (no live file exists) | Restores all |
| Restore interrupted after file k (disk full, I/O error, power) | The next start restores the rest | The next start sees live files and skips the rest silently; the next backup then snapshots the apps' new empty files over the good snapshots | The next start restores the rest |
| One file deleted to reset it | Comes back from its snapshot unless its `.snapshot.db` is deleted too | Stays deleted, except on an install whose only owned file is `hassette-state.db` (created on every start, `src/hassette/core/integration_service.py`) | Stays deleted |
| A deleted file's snapshot in later backups | Rides along; a later backup restore brings it back | Same | Same |
| New state or mechanism | None (today's rule in a loop) | One check, plus a staging phase to make it resumable | A marker file plus an exclude line in hassette-addon that must ship with the other excludes |
| What peers do | Pattern 3 peers restore when their one file is missing and keep the snapshot | No peer precedent | No peer precedent |

**Recommendation:** A. It resumes after an interrupted restore with no new state and matches the peers. Its
limitation (a hand-deleted file comes back) affects only someone with a shell into the add-on's private
`/data`, it returns data rather than losing it, and it holds under every option through later backups anyway.
The troubleshooting reset recipes for `hassette-state.db` and `cache.db` say to delete the `.snapshot.db`
beside the file too. A snapshot whose live file is missing is never pruned: after an interrupted restore it
is the only copy.
**Pick B instead if** a hand-deleted file must stay deleted across restarts and you accept a staging phase to
make restore resumable. **Pick C instead if** that guarantee must hold on every install and you accept a marker
file whose exclude ships with the others.
**Reversibility:** easy
**Ratified:** Chose per-file restore-if-missing (snapshots kept, never pruned, reset docs say to delete the `.snapshot.db` too) over all-or-nothing or a start marker, so an interrupted restore finishes on the next start with no new state, accepting that a hand-deleted owned file comes back from its snapshot, on restart or after a later backup restore, unless its `.snapshot.db` is deleted with it. Re-ratified after the sketch challenge; its record is in `review-log.jsonl`.

### D4: What happens to the old `/data/backup/hassette-snapshot.db`?

**Situation:** every installed add-on that has taken a backup or stopped cleanly has a copy of its telemetry
DB at `/data/backup/hassette-snapshot.db`. Nothing will write or restore it after this change, but
`backup_exclude` doesn't list it, so every future backup would carry it. It's as large as `hassette.db`.

**Deciding factor:** backups stop carrying a dead copy of the telemetry DB.

| | A: `run.sh` deletes it at start (`rm -f`, plus the directory if empty) | B: Exclude it in hassette-addon's `config.yaml` | C: Leave it |
|---|---|---|---|
| Backups | Free of it from the first start | Free of it once the add-on repo change ships | Carry it forever |
| Disk | Freed | Still used | Still used |
| Code | One migration-only line in `run.sh` that can go after a release or two | One permanent exclude line in another repo | None |
| What peers do | unknown: no peer in the brief has migrated a snapshot layout | unknown | unknown |

**Recommendation:** A. It is migration-only code, which your no-shims preference argues against, but leaving
the file costs every user a telemetry-sized copy in every backup, indefinitely.
**Pick B instead if** you'd rather keep `run.sh` free of migration lines and accept the wasted disk.
**Pick C instead if** add-on installs are few enough that the extra size doesn't matter.
**Reversibility:** easy
**Ratified:** Chose deleting the old snapshot in `run.sh` at start (plus `/data/backup` if empty) over an exclude line or leaving it, so backups stop carrying a dead telemetry-sized copy from the first start, accepting one migration-only line to remove later.

### D5: How does the walk avoid `/data/uv_cache`?

**Situation:** finding every `cache/cache.db` means walking `data_dir`. In the add-on, `/data` also holds uv's
package cache (`UV_CACHE_DIR=/data/uv_cache`, pinned in `run.sh`), which can hold tens of thousands of files.
For scale, a 406k-file uv cache on the dev machine took 1.5 s to walk warm. The add-on's is smaller, but
SD-card storage is slower, and the walk runs on every backup and every start. uv writes the
standard `CACHEDIR.TAG` file at its cache root, the same marker `tar --exclude-caches`, borg and restic honor.

**Deciding factor:** the walk stays fast without the snapshot code knowing about the add-on's layout.

| | A: Walk everything | B: Prune directories holding a `CACHEDIR.TAG` | C: The caller passes directories to skip | D: Prune a `CACHEDIR.TAG` directory only when it is a direct child of `data_dir` |
|---|---|---|---|---|
| Cost in the add-on | Walks the whole uv cache on every backup and start | Skips it | Skips it | Skips it (`/data/uv_cache` is a direct child) |
| Add-on knowledge in hassette code | None | None (a standard marker) | `backup_pre.sh` and `run.sh` each carry the skip list | None (a standard marker) |
| Risk | Time only | An app whose data directory holds a `CACHEDIR.TAG` at any depth above its cache is silently missing from backups (snapshot skipped, live file excluded) | A skip list that drifts from the layout | Only a tag at `data_dir/<first segment of cache_key>/` itself skips an app |
| What peers do | Peers snapshot fixed paths and don't walk | Backup tools (tar, borg, restic) honor the marker at any depth, but only when the user opts in per run | n/a | Same marker, narrower scope |

**Recommendation:** D. It skips uv's cache with one check on a convention backup tools already use, puts no
add-on paths in hassette, and keeps a tool's cache marker deeper in an app's data from silently dropping that
app from backups.
**Pick B instead if** you need to prune a tagged tool cache nested deeper than `data_dir`'s children for speed, and accept that an app cache under such a tag is silently missing from backups. **Pick A instead if** you'd rather pay the walk time than add any pruning rule. **Pick C instead if** you want
the pruning to be explicit at each call site.
**Reversibility:** easy
**Ratified:** Chose pruning a `CACHEDIR.TAG` directory only when it is a direct child of `data_dir` over pruning at any depth, walking everything, or a caller-supplied skip list, so the walk skips uv's cache with no add-on paths in hassette and a tool's cache marker deeper in an app's data can't silently drop it from backups, accepting that a marker directly in an app's top-level data directory still skips it. Narrowed from B after the sketch challenge.

### D6: Does one file's snapshot failure fail the whole hook?

**Situation:** `backup_pre` will snapshot several files. If one raises (an I/O error, or an unreadable file),
the hook can exit non-zero and Supervisor drops the whole add-on from that backup, including `/config` and the
user's apps. Or it can snapshot the rest, leave that file's previous snapshot in place, and report the failure.
A file hassette refuses to open (corrupt or too new) usually still copies, because the backup API copies pages
without interpreting them. Most real failures (disk full, permissions) hit every file alike.

**Deciding factor:** a backup that looks fine never silently holds stale owned state.

| | A: Any failure fails the hook | B: Snapshot the rest, log an ERROR to the add-on log, exit 0 |
|---|---|---|
| Visibility | "Failed apps" on the backup, plus the `automatic_backup_failed` repair issue | An add-on log line only; the backup looks successful |
| What a restore gets | No backup of the add-on from that run; earlier backups are intact | Everything current except that file, which carries its last snapshot |
| A persistently broken file | Every backup of the add-on fails until it's fixed | Backups keep working, with that file stale |
| What peers do | All four snapshot peers exit 1 | No peer |

**Recommendation:** A. It follows the posture and the peers: a backup quietly carrying stale state looks exactly
like one that worked.
**Pick B instead if** one broken app's cache shouldn't cost the add-on its `/config` backup.
**Reversibility:** easy
**Ratified:** Chose failing the whole hook on any file's failure over skipping that file and exiting 0, so a backup never looks fine while holding stale owned state, accepting that one persistently broken file blocks the add-on's backups, `/config` included, until fixed. Also accepted, per the no-integrity-check posture: a corrupt or too-new live file that still copies replaces its last good snapshot at the next backup; hassette already refuses it loudly, and earlier Supervisor backups hold earlier snapshots.

### D7: Is there an add-on option to keep the telemetry DB in backups?

**Situation:** the 2026-11-19 decision says `hassette.db` is excluded "by default", mirroring HA's
`exclude_database` backup option. Offering a choice would mean an add-on option, a conditional telemetry
snapshot in `backup_pre`, and a restore path for it. `backup_exclude` itself is static.

**Deciding factor:** the smallest change; telemetry is observed data that regenerates.

**Recommendation:** no option. `hassette.db` is always excluded and has no snapshot.
**Pick "add an option" instead if** users have asked to keep run history across a restore.
**Reversibility:** easy (adding an option later is non-breaking)
**Ratified:** Chose no option (`hassette.db` always excluded, no telemetry snapshot) over an add-on option, to keep the change smallest, accepting that add-on run history never survives a restore until someone asks for it.

## Assumed

- Backups are consistent per file, not across files, and that is accepted: no write must be atomic across
  `hassette-state.db` and the app caches. Evidence: persistence-model brief, "Cross-store rules and accepted
  limitations", limitation 1 and the authority rules.
- Supervisor's `backup_exclude` patterns match at any depth (`*/cache/cache.db*` matches
  `/data/a/b/cache/cache.db-wal`). Evidence: `~/source/supervisor/supervisor/apps/app.py`
  `_is_excluded_by_filter` calls `full_path.match(pattern)`; checked with Python's `PurePath.match`.
- `data_dir` is `/data` in the add-on. Evidence: `Dockerfile` sets `HASSETTE__DATA_DIR=/data`, and the process
  environment outranks `hassette.toml`.
- An app's cache file is `data_dir/<cache_key>/cache/cache.db`, and `cache_key` may have several segments.
  Evidence: `src/hassette/app/app.py` (`AsyncCache` path), `unsafe_cache_path_reason` in
  `src/hassette/config/classes.py`.
- `backup_pre.sh` runs through `docker exec` with the image's environment, not `run.sh`'s exports, so it uses
  literal paths. `tests/unit/test_addon_image.py` pins them against `run.sh`'s `HASSETTE__DATABASE__*` exports today; after
  this change it pins that both scripts pass the same literal data directory (`/data`) to the CLI. Evidence: `backup_pre.sh` header; `test_addon_image.py`.
- The existing per-file mechanics hold for each owned file: one-step backup API copy, per-writer temp file
  renamed into place, stale temps over an hour old removed, `-wal`/`-shm` deleted before a restored file is
  placed, the snapshot kept after restore. Evidence: `src/hassette/core/database_snapshot.py`; spec 129 D10
  2026-10-16 addendum.
- The hassette-addon `config.yaml` currently excludes `uv_cache` and `hassette.db*` and sets `timeout: 60`.
  Evidence: `~/source/hassette-addon/hassette/config.yaml`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- A failed file doesn't stop the others: `snapshot` and `restore` carry on with the rest and exit 1 at the end. D6's "any failure fails the hook" holds, and the files that could be written stay current.
- `CACHEDIR.TAG` counts only when it starts with the specification's signature line, as `tar --exclude-caches` checks, so a stray file of that name doesn't prune an app's data.
- `exit_after_run` drops its `core` parameter: waiting for the snapshot was its only use.
- The cache path constants live in a new public `src/hassette/cache/paths.py`, not `_helpers.py`, since `App` and the snapshot module both import them from outside the package.
- A present live file always reports `live file kept`; `no snapshot` means neither a live file nor a snapshot exists.
- `snapshot` lists only live files that exist, so it never prints a skipped line in normal runs; `skipped, no live file` remains for a file deleted between listing and copying. With no owned files at all it prints one `nothing to snapshot` line.
- The cache walk fails on a directory it can't list, and existence checks raise on an I/O error instead of reading it as "missing", so a storage fault fails the backup (D6) rather than silently dropping a cache; a directory that vanishes mid-walk is skipped (ship-time challenge).
- A successful `backup_pre` also writes `Wrote the backup snapshots:` and the per-file lines to the add-on log, so the log confirms each backup's snapshot ran (ship-time challenge).
- The modules keep their `database_snapshot` names, which the ledger and both add-on scripts use; the module docstring says they cover owned state, not the telemetry DB.
- The owned-file tests join the per-file tests in `tests/unit/core/test_database_snapshot.py`, so the two share one set of DB helpers.

## Addendum

- 2026-12-02 (#4296, spec 166 D3): the app cache became the app store. Each app's file moved from `<cache_key>/cache/cache.db` to `<store_key>/store/store.db`, so the snapshot this ledger calls `cache.snapshot.db` is now `store.snapshot.db`, found under `store/` directories. hassette-addon#7's exclude pattern is `*/store/store.db*` to match. A backup taken before #4296 holds `cache.snapshot.db`, which the new restore doesn't look for, so it restores as empty app stores.
- 2026-12-03 (#4542, spec 167): the add-on's `data_dir` moved from its private `/data` to `/config/data` in the add-on config folder (an `ENV` in `docker/addon/Dockerfile`; `run.sh` and `backup_pre.sh` read `HASSETTE__DATA_DIR`). The owned files and their snapshots are now reachable through Samba and the editor add-ons, so what this ledger says about `/data` being private and a hand-deleted file only affecting someone with a shell in the container no longer holds. The add-on's `backup_exclude` list is now exact names, mirrored in `tests/unit/core/test_database_snapshot.py` as `ADDON_BACKUP_EXCLUDE` (replacing `ADDON_EXCLUDE_PATTERNS`), and merges into `hassette-addon` before the release rather than after it, and the refusal suggestions tell add-on users that the next start restores the snapshot (the last backup's copy), and that deleting it too starts empty.
