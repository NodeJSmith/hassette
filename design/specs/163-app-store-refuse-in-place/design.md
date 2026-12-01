# Design: App store refuses a corrupt or too-new file instead of deleting it

**Date:** 2026-12-01
**Status:** built
**Mode:** sketch
**Issues:** #4294, #2748
**Prior art:** design/research/2026-12-01-sqlite-store-hardening-prior-art/prior-art.md, design/research/2026-11-19-persistence-model/research.md

## Summary

Each app instance gets its own `AsyncCache` (`src/hassette/cache/wrapper.py`). It is a SQLite file at `data_dir/<cache_key>/cache/cache.db`, built in `App.__init__` (`src/hassette/app/app.py:194-198`) and opened in `App._framework_before_hooks` (`app.py:312-321`). Today `AsyncCache.initialize()` runs `PRAGMA integrity_check` on every open. It treats SQLite error text that looks like corruption as corrupt, then deletes the file and its `-wal`/`-shm` sidecars and recreates it (`wrapper.py:93-128`). That loses state apps rely on, and the delete can hit a file that sibling instances sharing the `cache_key` still have open (#2748). The file also has no schema version, and neither connection path sets `synchronous`, so both run at SQLite's default, `FULL`.

This change makes the store owned state.
- **Refuse.** A file that is corrupt or newer than the code is never deleted, moved or recreated, and hassette writes no schema or data to it (D6). `initialize()` raises a typed refusal error, so every instance using the file goes `FAILED` with a reason naming the file and the problem, and the existing app-start failure path logs it at ERROR.
- **Version gate.** A `PRAGMA user_version` gate checks the file before anything writes to it.
- **Durability trade.** Both connection paths set `synchronous=NORMAL` explicitly, as `hassette.db` does (`src/hassette/core/database_service.py:538`), HA's recorder, diskcache and Firefox. This lowers durability from the previous default, `FULL`, in exchange for fewer fsyncs: WAL with NORMAL can't corrupt the file, but a power cut can now roll back the last commits.
- **Expiry.** Expired rows stay on the existing delete-on-read path. Nothing purges at open (D7).
- **Docs.** The cache docs and troubleshooting describe the refusal and how to resolve it.

Homes:
- The open-time gate, classification and refusal live in `src/hassette/cache/wrapper.py`.
- The schema version constant and the shared pragma set live in `src/hassette/cache/_helpers.py`, beside `SCHEMA_DDL`.
- The refusal exception lives in `src/hassette/exceptions.py`, beside `SchemaVersionError`.
- `src/hassette/cache/sync.py` gains the `synchronous` pragma.
- Docs: `docs/pages/core-concepts/cache/index.md`, `docs/pages/core-concepts/cache/patterns.md`, `docs/pages/troubleshooting.md`.

Out of scope, per the 2026-12-01 trim (`design/research/2026-11-19-persistence-model/research.md`, "Scope trim"):
- the store-status registry, `/health`, the UI banner and `hassette status` reporting
- the orphan check
- the pickle-to-JSON value change and the `self.store` rename (#4296)
- `hassette-state.db` (#4295)
- the in-app reset action (#4542, which reads back what this change records about a refusal)

## Posture

- **Failure handling:** loud failure. A refused file sends its instances to `FAILED` with one ERROR line, with no retry and no fallback to an empty store.
- **Compatibility:** `AsyncCache`/`SyncCache` constructors and the cache package internals may change shape with no shims. The app-facing `self.cache` API (`get`/`set`/`get_or_set`/`delete`/`invalidate`/`clear`/`.sync`) and its TTL rules are unchanged. Existing `cache.db` files must still open with their data intact.
- **Scope:** the issue's acceptance criteria minus the trimmed items: refuse in place, the version gate, an explicit `synchronous` setting, and docs. #4294's per-path registry (D1) and purge at open (D7) are dropped, its "never deleted or rewritten" is narrowed (D6), and the issue's acceptance criteria are amended to match. No status registry, no health or UI surfacing, no JSON values.
- **Rollout:** ships outright. No flag and no release-ordering rule. The PR title and body name the behavior change, including `synchronous` moving from the default `FULL` to `NORMAL` (ship-time challenge, Finding 1), and release-please carries it into the changelog.
- **Hardening:** project defaults, matching peers. The `synchronous` setting is set explicitly to `NORMAL`, the same as `hassette.db` and most peers. That is a durability trade down from SQLite's default `FULL`, not a gain. #4294 asked for `FULL`, and the sketch challenge reversed that (Finding 7, 2026-12-01).
- **Altitude:** build. A single medium issue built in one session.

## Decisions

### D1: Keep one store object per instance, or share one per file through a registry?

**Situation:** Instances that share a `cache_key` each build their own `AsyncCache` on the same file. #2748 happens because one of them can delete that file while the others still hold it open. #4294's AC asks for "exactly one store object per process" per path, shared by every instance and the sync facade, as the fix.

The prior-art survey found that no peer keys a registry by file path. diskcache, sqlitedict, SQLAlchemy and HA's `Store` all let several objects open one file. That's safe for them because none of them ever deletes or recreates the file: SQLite's own locking coordinates the duplicates. With refuse-in-place, nothing in hassette deletes the file either. Each sibling refuses the same bad file on its own, and the #2748 hazard is gone without a registry.

A registry brings decisions of its own:
- how long the shared object lives when a reload builds a new `App` while the old one may still be shutting down
- where each instance's `default_ttl` goes, since TTL is per app class and config (`app.py:196-198`)
- how path keys are normalized
- how tests reset a process-global registry
- how `close()`/`force_close()` from one instance avoid closing a sibling's connections

**Deciding factor:** close #2748 with the fewest moving parts that peers recognize.

| | A: One object per instance, no registry | B: Process-lifetime registry keyed by resolved path, per-instance handle carrying TTL | C: Registry with refcounted close on the last release |
|---|---|---|---|
| Fixes #2748 | Yes: nothing deletes the file, so no instance can pull it out from under another | Yes | Yes |
| New machinery | None | Registry, handle class, path normalization, test-reset hook | All of B plus refcounting across reload overlap, and `force_close` interplay |
| Close and reload semantics | Unchanged: each instance closes its own pair | Instances never close the shared pair. It stays open until process exit, which `App.cleanup()`'s `FAILED`-on-close-error contract (`app.py:323-336`) no longer covers | Double-release risk: the harness closes `app.cache` after `app.shutdown()` already did (`testing/app_harness.py:363`) |
| Connection count | 2 aiosqlite connections per instance, plus a sync connection per call (as today) | 2 per file | 2 per file |
| Meets #4294's AC as written | No. The "one object per path" criterion is dropped as unnecessary once nothing deletes | Yes | Yes |
| What peers do | diskcache, sqlitedict, SQLAlchemy, HA `Store`: duplicates allowed, no registry | Django locmem, Node-RED, AppDaemon: a name-keyed registry for the process lifetime, never path-keyed | `[no source found]`: no peer refcounts |

**Recommendation:** A, because once nothing deletes, the registry solves no remaining failure, and every option that keeps it adds lifetime and TTL decisions peers don't carry.
**Pick B instead if** sibling `busy_timeout` contention shows up in practice, or #4542's reset action turns out to need one object it can swap. Choosing B adds decisions for TTL handles, path keys and test reset.
**Pick C instead if** open file handles for removed `cache_key`s must be released before process exit.
**Reversibility:** easy (B can be added later behind the same `self.cache` surface)
**Ratified:** Chose A over a path-keyed registry (B or C), to fix #2748 by removing the delete with no new lifetime or TTL machinery, accepting that #4294's "one store object per path" criterion is dropped and siblings keep separate connections.

### D2: How does the gate decide a file is corrupt rather than unavailable?

**Situation:** `_is_corruption()` matches three message substrings (`wrapper.py:39-50`). Python 3.11+ (hassette's floor) puts the SQLite extended result code on every `sqlite3.Error` as `sqlite_errorcode`, and aiosqlite passes the original exception through. A random-bytes file raises `DatabaseError` with `SQLITE_NOTADB` (26). A held lock raises `OperationalError` with `SQLITE_BUSY` (5). `OperationalError` is a subclass of `DatabaseError`, so the exception class alone can't separate the two. A misclassification never loses data now, because the file is kept either way. It changes whether the instance gets a clear "corrupt" refusal or an ordinary startup failure.

**Deciding factor:** a stable classifier that never labels a locked, full or unreadable healthy file "corrupt".

| | A: Primary result code: `sqlite_errorcode & 0xFF` in {`SQLITE_CORRUPT`, `SQLITE_NOTADB`} | B: Keep the message substring match | C: Any failure during the open gate counts as corrupt |
|---|---|---|---|
| Stable across SQLite versions and locales | Yes (codes are an API) | No (message text is not an API) | Yes |
| Covers extended corrupt codes (`CORRUPT_INDEX` etc.) | Yes, via the mask | Only while their text says "malformed" | Yes |
| BUSY, LOCKED, FULL, IOERR, CANTOPEN, READONLY, PERM | An ordinary error, not a refusal: the instance fails with the SQLite error and no "corrupt" wording | Same, while the text differs | Mislabeled "corrupt". The user is told the file is bad when the disk is full or locked |
| Code | One small function | Existing | Smallest |
| What peers do | Android (`switch (errcode & 0xff)`), Firefox mozStorage buckets | HA recorder, Signal-Desktop (no codes available in their drivers) | Firefox Places defaults unknown init failures to corrupt, but replaces the file, which is the opposite policy |

**Recommendation:** A, because codes are the stable signal and Python exposes them on every supported version.
**Pick B instead if** a supported runtime turns out to strip `sqlite_errorcode`.
**Pick C instead if** a confusing reason text for a locked or full disk is acceptable and the simplest code matters more.
**Reversibility:** easy
**Ratified:** Chose A over message matching or treating any gate failure as corrupt, to classify by a stable code that never labels a locked or full disk "corrupt", accepting that non-corrupt open failures surface as ordinary startup errors.

### D3: What check runs at open?

**Situation:** `initialize()` runs `PRAGMA integrity_check` on every start (`wrapper.py:150-154`). sqlite.org puts that at O(N log N) in total rows, and it reads the whole file. The 2026-12-01 trim says "no `integrity_check` on open: a file that won't open as SQLite counts as corrupt". The prior-art survey found that no peer runs a full check on every open. HA's recorder runs only a `SELECT` on each core table. Firefox runs `integrity_check` during idle maintenance, and Signal runs it only after an error is classified as corruption. NOTADB is not raised by `connect()` itself. It surfaces on the first statement that reads the file.

**Deciding factor:** catch the failures that make the file unusable without a start cost that grows with stored data.

| | A: Cheap probe: read `user_version`, then `SELECT 1 FROM cache_entries LIMIT 1` when the table exists | B: Keep `integrity_check` on every open | C: `quick_check` on every open |
|---|---|---|---|
| Catches header or schema damage (NOTADB, malformed schema) | Yes | Yes | Yes |
| Catches damage deep in a table or index | No: surfaces later as an error on the `get`/`set` that touches it | Yes | Partly (skips index-content and UNIQUE checks) |
| Start cost | O(1) | O(N log N), every start, every instance | O(N), every start, every instance |
| Matches the trim | Yes | No | No |
| What peers do | HA recorder (`basic_sanity_check`), Firefox Places at open | No peer found | No peer found on every open |

**Recommendation:** A, because it is what HA does and what the trim asked for, and deep damage still surfaces as an error rather than silent loss.
**Pick B instead if** a corrupt file reaching `get`/`set` (an exception inside app code, not a refusal at start) is worse than the start cost.
**Pick C instead if** you want most of B's coverage at linear cost.
**Reversibility:** easy
**Ratified:** Chose A over a full or quick check on every open, to catch unusable files at O(1) start cost as HA does, accepting that damage deep in a table surfaces later as a raw `sqlite3.DatabaseError` on the `get`/`set` that touches it. The troubleshooting page names that "malformed" error, the file path (`data_dir/<cache_key>/cache/cache.db`), and the same resolution as a refusal (sketch challenge, Finding 3). It also accepts that a non-hassette SQLite file at a cache path passes the probe and gets a `cache_entries` table added, which only a misconfigured `cache_key` (such as an old diskcache class-name directory) reaches (Finding 6).

### D4: What does the `user_version` gate accept, and does it stamp files?

**Situation:** `cache.db` has no version today, so every existing file reads `user_version = 0`. The persistence-model brief assigns 0 to today's pickle format and 1 to #4296's JSON format. Android and Signal treat 0 as fresh or unstamped, and they, along with HA's recorder, refuse a newer version without touching the file. No peer distinguishes a legacy unstamped file from an empty one.

**Deciding factor:** the smallest gate that lets #4296 bump the version without a rewrite here.

**Recommendation:** the supported version is a constant `0` in `cache/_helpers.py`. The gate refuses any file whose `user_version` is greater than that constant, with `too_new: found N, supported 0`. It never stamps: fresh and existing files both stay at 0, which is today's format. #4296 raises the constant to 1 and stamps when it changes the format.
**Pick "stamp now" instead if** a version-0 file must be told apart from a version-0 file written by older code. Nothing reads that difference.
**Reversibility:** easy
**Ratified:** Chose a supported-version constant of 0 with no stamping over stamping now, to keep the gate minimal and let #4296 own the first stamp, accepting that an empty file and a legacy file are indistinguishable (nothing needs the difference). It also hands #4296 two constraints this change can't enforce. Downgrading below this change after #4296 ships makes old code delete each row it fails to unpickle (logged at WARNING), so #4296's release notes must say so. #4296's migration must stamp `user_version` in the same transaction as its value rewrite (sketch challenge, Finding 5).

### D5: What does a refusal raise, and what does it carry?

**Situation:** A refused `initialize()` must send its instance to `FAILED` with a reason naming the file and the problem (`corrupt`, or `too_new: found N, supported M`). It must also log ERROR. The app-start path already logs a failing `initialize()` at ERROR ("Failed to start app ...", with a short traceback) and records the exception as the instance's failure cause (`core/app_lifecycle_instances.py:127-141`). `HassetteError` renders a `suggestion` on its own line (`exceptions.py:58-70`). #4542's reset action needs to find the refused file later without parsing message text. `SchemaVersionError` is the existing too-new refusal for `hassette.db`, but its docstring ties it to `DatabaseService` ending the process.

**Deciding factor:** one exception type that tells the user how to get out and that code can read back.

| | A: New `StoreRefusedError(HassetteError)` with `path`, `reason` (`corrupt`/`too_new`), `found`/`supported` for too-new, and a `suggestion` | B: Reuse `SchemaVersionError` for too-new, plus a new error for corrupt | C: A plain `sqlite3.DatabaseError`/`RuntimeError` with a formatted message |
|---|---|---|---|
| Reason names the file and the problem | Yes | Yes | Yes |
| Tells the user how to resolve it | Yes: the suggestion says to restore a backup or delete the file to accept a reset | Only for the new error | No |
| #4542 can read the refused path back | Yes, from the attributes | Split across two types | Only by parsing text |
| ERROR log | The existing app-start failure log; no second line from the cache | Same | Same |
| What peers do | Signal `DBVersionFromFutureError`, AppDaemon `PersistentNamespaceFailed` (typed, one per failure kind) | HA logs too-new and corrupt through different paths | sqlitedict and diskcache raise raw SQLite errors |

**Recommendation:** A, because one typed error carries everything the instance's reason, the user, and #4542 need, and the existing start-failure log already provides the ERROR line.
**Pick B instead if** `hassette.db` and app stores should share one too-new type for a future status registry.
**Pick C instead if** #4542 is dropped.
**Reversibility:** easy (pre-v1, internal-facing type)
**Ratified:** Chose A over reusing `SchemaVersionError` or a plain message, to give the reason, the user's fix, and #4542 one typed source, accepting a new exception type alongside `SchemaVersionError`. The suggestion says the file was left as-is, and that to fix it by hand the user stops Hassette, then restores the file from a backup or deletes it. It doesn't tell a running user to delete a file a sibling may hold open. #4542 later points it at the in-app reset (sketch challenge, Finding 4).

### D6: How does the gate guarantee it never writes to a file it refuses?

**Situation:** Several steps in today's open path can write to the file before any check runs:
- `PRAGMA journal_mode = WAL` rewrites the header when the file isn't already in WAL mode
- the `CREATE TABLE IF NOT EXISTS` in `SCHEMA_DDL`

The AC says a refused file is "never deleted or rewritten". NOTADB only surfaces on the first statement that reads the file.

**Deciding factor:** a refused file is byte-for-byte untouched, enforced by structure rather than by statement order.

| | A: Gate on a separate read-only connection (`file:<path>?mode=ro` URI) before opening the write/read pair | B: Open the pair as today, but run the version and probe reads before any writing pragma or DDL |
|---|---|---|
| A refused file can't be written | Structurally: the connection can't write | Only while the statement order holds |
| Missing file (first run) | The gate checks `db_path.exists()` first and skips to normal creation; it does not infer "missing" from CANTOPEN, which also means a permissions problem | Created as today |
| Extra cost | One short-lived connection per open | None |
| Sidecars | A read-only open of a WAL file creates `-wal`/`-shm` if absent; the database file's bytes stay unchanged (probed on Python 3.14) | Same |
| What peers do | `[no source found]` for a read-only gate connection | HA recorder and Signal: read checks first on the normal connection |

**Recommendation:** A, because "never rewritten" is the AC this change exists for, and a read-only connection makes a regression impossible rather than unlikely.
**Pick B instead if** the extra connection per open matters, or `mode=ro` behaves badly on a supported platform.
**Reversibility:** easy
**Ratified:** Chose B over a read-only gate connection, to follow HA and Signal's read-checks-first order on the normal connection with no extra connection, accepting that the refused file is not byte-for-byte untouched. SQLite's own WAL recovery and the checkpoint on close may fold a leftover `-wal` into it, as they would for HA and Signal. The guarantee is narrower: a refused file is never deleted, moved or recreated, and hassette runs no schema or data write (DDL, `INSERT`/`DELETE`) against it. The version and probe reads run before the `journal_mode` pragma and the DDL, so `_open_connections` (`wrapper.py:138`), which sets WAL first today, is reordered. A test pins that the refused file still exists with its rows readable and no `cache_entries` table added. (Narrowed 2026-12-01 after the sketch challenge showed that WAL close checkpoints into the file.)

### D7: Purge expired rows at open?

**Situation:** The AC asks for expired TTL rows to be purged when the store opens. Today expired rows are deleted only when `get()` reads them (`wrapper.py:203-205`), so a key never read again stays on disk. No peer purges at open. diskcache culls a bounded batch on each write, Django culls on write past a size cap, and HA, Node-RED and AppDaemon have no TTL. One `DELETE FROM cache_entries WHERE expires_at IS NOT NULL AND expires_at < ?` is a full scan without an index, which is cheap at app-store sizes.

**Deciding factor:** meet the AC with one statement and no new machinery.

**Recommendation:** run that `DELETE` once, after the gate passes, on the write connection. It logs at DEBUG with the row count. No index and no on-write culling are added.
**Pick "drop it" instead if** you'd rather follow peers and rely on the lazy delete on read. That leaves the AC unmet and stale rows on disk until read.
**Reversibility:** easy
**Ratified:** Chose dropping the purge over a `DELETE` at open, to follow peers (none purge at open) and add nothing to the open path, accepting that expired rows nobody reads again stay on disk; #4294's purge criterion is removed.

## Assumed

- **A refusal leaves no open connections.** `initialize()` already closes both connections, suppressing close errors, before re-raising an open-path error, and the refusal keeps that step. `_write`/`_read` are `None` after a refusal, so `App.cleanup()`'s `cache.close()` is a no-op. Evidence: `src/hassette/cache/wrapper.py:110-116`, `src/hassette/utils/aiosqlite_utils.py:121-127`.
- **The app-start path already provides the `FAILED` instance and the ERROR line.** An exception from `App._framework_before_hooks` fails `initialize()`. `AppLifecycleService.initialize_instance` then logs "Failed to start app ..." at ERROR and shuts the instance down with that exception as its cause, leaving it `FAILED`. Evidence: `src/hassette/resources/base.py:595-597`, `src/hassette/core/app_lifecycle_instances.py:127-141`.
- **`HassetteError.__str__` appends `suggestion` on its own line**, so the refusal's resolution text reaches the log and the reason. Evidence: `src/hassette/exceptions.py:58-70`.
- **Python's `sqlite3.Error` exposes `sqlite_errorcode` (the extended code) and `sqlite_errorname` on 3.11+, and aiosqlite passes the original exception through.** Evidence: CPython `Modules/_sqlite/util.c`, `Doc/library/sqlite3.rst` (3.11), aiosqlite `core.py` L60-76, and probes on 3.12 and 3.14 (prior-art brief, SQLite Q1).
- **Existing `cache.db` files are at `user_version = 0`**, because nothing has ever set it. Evidence: no `user_version` reference under `src/hassette/cache/`.
- **#2748 needs only the delete removed.** No other code path unlinks or recreates a `cache.db`. Evidence: `delete_db_files` is called from `cache/wrapper.py`, `core/database_service.py` and `core/database_snapshot.py` only. The latter two handle `hassette.db` and its snapshot.
- **Spec 013 already records that the cache is durable**, in its 2026-11-19 Addendum, so no spec edit is needed. Evidence: `design/specs/013-resource-cache-redesign/design.md:399-403`.
- **No UI change is needed.** The apps page and `hassette status app` already show an instance's `FAILED` reason. Evidence: #4294 body ("the apps page and `hassette status app` already show"), `.claude/rules/design-completeness.md` (no new field or status).
- **The tests that encode delete-on-corrupt get rewritten to pin refusal.** Evidence: `tests/unit/cache/test_async_cache.py:392-507`. That covers the corrupt-file, retry and second-failure cases.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `StoreRefusedError` lives in `src/hassette/exceptions/storage.py`, not `exceptions.py`: that file sat at the 800-line `file-sizes` gate, so the branch first splits it into a package (#3914, pure move, same `hassette.exceptions` import path). User's choice over a label override or a cache-package home.
- The split had silently disabled `test_round_trip_samples_cover_every_custom_init` (it filtered on `__module__ == "hassette.exceptions"`); it now matches any submodule, and `StoreRefusedError` has round-trip samples.
- The corruption classification wraps the whole open sequence, not only the probe reads: a corruption code from any step of `_setup()` is a refusal. A file that passes the reads but fails the WAL pragma or DDL with CORRUPT/NOTADB is just as unusable.
- The read connection opens after the checks, pragmas and DDL, so a refused file never gets a second connection.
- The `too_new` suggestion also tells the user to upgrade Hassette, since that keeps the data; the `corrupt` one keeps D5's wording.
- The refusal message keeps D5's `corrupt` / `too_new: found N, supported M` tokens; the troubleshooting page quotes them.
- Troubleshooting says a Home Assistant backup of the add-on restores its cache files: the add-on's `backup_exclude` drops only `hassette.db*` and `uv_cache`.

## Addendum
