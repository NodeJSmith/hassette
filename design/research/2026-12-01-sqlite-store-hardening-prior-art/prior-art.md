---
topic: "Hardening a per-app SQLite KV store: sharing, settings, purge, corruption detection, open checks, user_version, synchronous"
date: 2026-12-01
status: Draft
---

# Prior Art: SQLite store hardening (gaps left by the persistence-model brief)

## The Problem

#4294 hardens hassette's per-`cache_key` SQLite store (`AsyncCache`) as owned state. The persistence-model brief (`design/research/2026-11-19-persistence-model/research.md`) settled the policy: a corrupt or too-new file is left in place and the instances using it refuse to start. It left the mechanics to the issue. This survey covers those mechanics:

1. Whether to share one store object per file path, and if so, how it is owned and released
2. How per-consumer settings such as TTL work when consumers share a store
3. When expired TTL rows get purged
4. How to tell corruption from transient errors
5. Whether to run integrity checks at open
6. `user_version` conventions
7. `synchronous=FULL` versus `NORMAL` under WAL

## How We Do It Today

- **One store object per instance.** `App.__init__` builds an `AsyncCache(db_path, default_ttl)` per instance (`src/hassette/app/app.py:194-198`), so instances that share a `cache_key` get separate objects on one file.
- **Connections.** Each object opens an aiosqlite write/read pair in WAL mode. `.sync` is a `SyncCache` that opens a fresh `sqlite3` connection per call (`cache/sync.py:47-51`). Neither path sets `synchronous`, so it falls to the build default.
- **Initialization.** `initialize()` creates the schema and runs `PRAGMA integrity_check` on every open (`cache/wrapper.py:133,150-154`). It classifies corruption by matching message text (`_CORRUPTION_INDICATORS`, `wrapper.py:39-50`), then deletes the file and its sidecars and retries (`wrapper.py:110-125`). That delete is #2748: it unlinks a file that sibling instances have open.
- **No version, lazy expiry.** There is no `user_version`. Expired rows are deleted lazily when `get()` reads them.
- **`hassette.db` contrast.** `hassette.db` gates on `PRAGMA user_version` through `migration_runner.py` and raises `SchemaVersionError` (`exceptions.py:111`) on a too-new file. It runs WAL with `NORMAL`.

## Patterns Found

The first group of questions covers sharing, settings and purging. The second covers corruption, checks, versions and durability.


### Sharing Q1. One store object per path

**Pattern 1a. Convention only: one object per resource, no registry, library tolerates duplicates.**
- **Used by**: SQLAlchemy engines, diskcache `Cache`, sqlitedict, aiosqlite, HA `Store`.
- **How it works**: Docs say "create one Engine per URL, globally"; nothing deduplicates. diskcache states "Two Cache objects may also reference the same directory from separate threads or processes", and each `Cache` holds a per-thread sqlite3 connection (`diskcache/core.py:609-625`), so duplicates are safe by design because the file is only ever touched through SQLite's own locking. sqlitedict opens a fresh thread and connection per instance. HA's `Store` is built per key by each integration, and `_StoreManager` (`storage.py:89-99`) is only a preload cache, not a registry of Store objects.
- **Strengths**: no lifecycle questions (nobody owns close).
- **Weaknesses**: only works when nothing in the object is destructive. None of these libraries delete or recreate the DB file on corruption, which is exactly the thing that breaks hassette. I found no peer with a duplicate-instance problem like this one because none does delete-on-corrupt.
- **Example**: https://docs.sqlalchemy.org/en/21/core/connections.html ; https://github.com/grantjenks/python-diskcache/blob/master/docs/tutorial.rst (line ~76).
- **Read**: `python-diskcache/diskcache/core.py:609-625`, `docs/tutorial.rst:72-80`; `sqlitedict/sqlitedict.py:148-240`; `core/homeassistant/helpers/storage.py:89-130`; SQLAlchemy docs (secondary: search highlights of the two doc pages).

**Pattern 1b. Process-wide registry keyed by name, process-lifetime, no refcount.**
- **Used by**: Django locmem (`_caches = {}` keyed by LOCATION), Node-RED context `stores` map keyed by store name, AppDaemon `self.state[namespace]` for persistent namespaces, HA `hass.data` singletons (`@singleton(key)`).
- **How it works**: Django locmem: `_caches.setdefault(name, OrderedDict())` in `__init__`, so every backend instance with the same LOCATION shares the dict, expiry map and lock (`locmem.py:12-24`). Entries are never released. Node-RED opens each configured store at startup and closes them all in `close()` (`index.js:143, 631-635`); a store is not closed because a node goes away. AppDaemon: `add_persistent_namespace` returns early with "already initialized" if a `PersistentDict` exists under that name (`state.py:185-197`), so the first creator wins and later callers share it. HA `singleton` wraps a factory with a `hass.data[key]` check, and the async variant stores a future first so simultaneous callers wait on one construction (`singleton.py:44-80`).
- **Strengths**: simple, no refcount bugs; the key is a plain string chosen by the user, so no path normalization question arises.
- **Weaknesses**: file handles stay open for the process. AppDaemon's removal path (`remove_persistent_namespace`, `state.py:219-236`) closes the shared object and unlinks its files with no check for other users, so one app can pull the store out from under another. Django never drops entries (fine for in-memory, not for file handles).
- **Example**: https://github.com/django/django/blob/main/django/core/cache/backends/locmem.py ; https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/state.py ; https://github.com/node-red/node-red/blob/master/packages/node_modules/@node-red/runtime/lib/nodes/context/index.js
- **Read**: `django/django/core/cache/backends/locmem.py:12-24`; `node-red/.../context/index.js:60, 120, 143, 192-202, 631-650`; `appdaemon/appdaemon/state.py:118-236`; `core/homeassistant/helpers/singleton.py`.

**Pattern 1c. Per-alias/per-thread handler that builds the backend lazily and closes all on a lifecycle signal.**
- **Used by**: Django `caches` (`CacheHandler`, `BaseConnectionHandler`).
- **How it works**: `caches[alias]` creates the backend once per alias per thread/async-context (`utils/connection.py:35-90`, `Local(thread_critical)`), and `close_caches` runs on `request_finished` calling `close_all()` (`cache/__init__.py:61-67`). Ownership sits with the handler, not with consumers; consumers never close.
- **Strengths**: consumers cannot close each other's connections; one owner and one close point.
- **Weaknesses**: it is keyed by alias from settings, not by path, so there is no path-normalization lesson here.
- **Example**: https://github.com/django/django/blob/main/django/core/cache/__init__.py
- **Read**: `django/django/core/cache/__init__.py:39-67`, `django/django/utils/connection.py:35-90`.

**Normalization of the key.** No project I read normalizes by `Path.resolve`, symlinks or case: Django/Node-RED/AppDaemon key by a configured name, diskcache applies only `expanduser`/`expandvars` to the directory string (`core.py:~437-440`), SQLAlchemy keys nothing. `[no source found]` for any registry keyed by filesystem path with resolve/case handling.

**Reset in tests.** `[no source found]` for a documented registry-reset hook in any of these. Django's locmem registry is module-global; its tests call `cache.clear()` rather than resetting `_caches` (not opened in the Django test suite, so this is unverified). HA tests build a fresh `hass` per test, so `hass.data` singletons are reset by throwing away the container (secondary: HA test fixture design, not opened).

**Teardown and rebuild while another consumer is live (reload).** No peer implements refcounting. Observed behavior instead: Node-RED never closes a store on node redeploy (store lifetime = runtime); AppDaemon closes and deletes on explicit namespace removal and does not check other users (a documented-by-code hazard, not a documented limitation); HA/diskcache/SQLAlchemy leave this to the caller. Refcounted release-on-last-consumer: `[no source found]` in any of the projects read.

### Sharing Q2. Per-consumer settings over a shared object

**Pattern 2a. Default-in-handle, override-per-call (sentinel).**
- **Used by**: aiocache, Django cache.
- **How it works**: aiocache `Cache(namespace=, ttl=)` holds defaults on the handle; every method takes `ttl=SENTINEL` and `_get_ttl` returns the handle default when the sentinel is passed (`base.py:525-526`). Django backends get `TIMEOUT`, `KEY_PREFIX`, `VERSION` from per-alias params (`backends/base.py` `__init__`: `timeout = params.get("timeout", params.get("TIMEOUT", 300))`), and `set(..., timeout=DEFAULT_TIMEOUT)` resolves through `get_backend_timeout` (`base.py:87-97`). Two aliases pointing at the same LOCATION share data (locmem registry) but keep their own TIMEOUT.
- **Strengths**: the shared store stays settings-free; each consumer's view is a thin object. A new consumer cannot change another's TTL.
- **Weaknesses**: aiocache's `ttl=None` is ambiguous with "no ttl" vs "use default", hence the SENTINEL; Django needs a distinct `DEFAULT_TIMEOUT` sentinel because `None` means "never expires" and `0` means "expire now".
- **Example**: https://github.com/aio-libs/aiocache/blob/master/aiocache/base.py ; https://github.com/django/django/blob/main/django/core/cache/backends/base.py
- **Read**: `aiocache/aiocache/base.py:105-130, 155-180, 525-526`; `django/django/core/cache/backends/base.py:60-97`.

**Pattern 2b. Settings are per call only; the cache object has none.**
- **Used by**: diskcache (`set(key, value, expire=None)`), though `Cache` has store-wide settings (cull_limit, eviction_policy) persisted in a Settings table in the file.
- **How it works**: `expire` is a per-call argument; `expire_time = None if expire is None else now + expire` (`core.py:771`). Store-wide settings are written to the DB (`core.py:~628-640` re-applies them per connection), so they are shared by every opener, which is the opposite of per-consumer.
- **Strengths**: nothing to share or wrap.
- **Weaknesses**: callers repeat the TTL at every call site.
- **Example**: https://github.com/grantjenks/python-diskcache/blob/master/diskcache/core.py
- **Read**: `python-diskcache/diskcache/core.py:749-775, 609-640`.

**Pattern 2c. Namespace/key prefix as the per-consumer view.**
- **Used by**: aiocache `namespace`, Django `KEY_PREFIX`, Node-RED scope-per-store, HA one `Store` per `key`.
- **How it works**: consumers get separate key spaces in shared storage via a prefix or scope; their settings live on the view.
- **Strengths/Weaknesses**: not relevant to hassette's per-`cache_key` file, but confirms the view-over-shared-backend shape.
- **Example**: https://github.com/aio-libs/aiocache/blob/master/aiocache/base.py (`build_key` with namespace).
- **Read**: `aiocache/aiocache/base.py:105-129, 176`; `node-red/.../localfilesystem.js` (scope keyed writes, lines 354-368).

### Sharing Q3. Purging expired rows

**Pattern 3a. Purge on write, bounded batch (diskcache).**
- **Used by**: diskcache.
- **How it works**: every `set`/`add`/`incr`-style write ends with `self._cull(now, sql, cleanup)` (`core.py:810, 1014, 1062, 1076`). `_cull` deletes up to `cull_limit` (default 10, `core.py:53`) expired rows ordered by `expire_time`, then evicts by policy only if size exceeds the limit (`core.py:877-925`). A partial index on `expire_time WHERE expire_time IS NOT NULL` (`core.py:533-534`) keeps it cheap. `get` deliberately does not evict: comment at `core.py:784` says "Cache.get does not evict expired keys to avoid writes during lookups"; expired rows are filtered out of reads. Explicit `Cache.expire()` deletes in batches of 100 and is for callers to schedule (`core.py:2074-2100`).
- **Strengths**: no open-time cost, reads never write, bounded work per write.
- **Weaknesses**: a store that is written rarely keeps stale rows; it relies on `expire()` or later writes.
- **Example**: https://github.com/grantjenks/python-diskcache/blob/master/diskcache/core.py
- **Read**: `python-diskcache/diskcache/core.py:53, 533-534, 780-790, 877-925, 2074-2100`.

**Pattern 3b. Probabilistic cull on write (Django DB cache).**
- **Used by**: Django `DatabaseCache`.
- **How it works**: on each set, with probability `CULL_PROBABILITY` (default 0.1, `db.py:39-41`) it runs `SELECT COUNT(*)`; only if the count exceeds `MAX_ENTRIES` does it call `_cull`, which first deletes all rows with `expires < now`, then, if still over, deletes `1/CULL_FREQUENCY` of the rest (`db.py:135-139, 265-295`). `CULL_FREQUENCY == 0` clears the whole table. Reads also delete the expired keys they happen to touch (`get_many`: `_base_delete_many(expired_keys)`, `db.py:90-105`). Django does not purge at startup; there is also a documented `createcachetable` command but no scheduled purge.
- **Strengths**: amortized, no extra thread, count query is skipped 90% of the time.
- **Weaknesses**: cull is tied to a size cap, so an under-cap table keeps expired rows indefinitely; probabilistic means non-deterministic tests.
- **Example**: https://github.com/django/django/blob/main/django/core/cache/backends/db.py
- **Read**: `django/django/core/cache/backends/db.py:39-41, 90-105, 119-145, 265-295`.

**Pattern 3c. Per-key timer, in memory only (aiocache memory backend).**
- **Used by**: aiocache `SimpleMemoryBackend`.
- **How it works**: `loop.call_later(ttl, self.__delete, key)` per key, handle kept in `_handlers` and cancelled on overwrite/delete (`memory.py:37, 51-77, 107-113`). Nothing to purge at open since nothing persists.
- **Strengths**: exact expiry.
- **Weaknesses**: not applicable to persisted data; one timer per key.
- **Example**: https://github.com/aio-libs/aiocache/blob/master/aiocache/backends/memory.py
- **Read**: `aiocache/aiocache/backends/memory.py:30-80`.

**Pattern 3d. No TTL at all.**
- **Used by**: Node-RED context stores (grep for `ttl|expire` in `context/*.js` found nothing), AppDaemon persistent namespaces (grep in `state.py` found nothing), sqlitedict, HA `Store`. Persistence there is write-back with a flush interval (Node-RED `flushInterval` default 30 s, `localfilesystem.js:199-202`; AppDaemon hybrid writeback saved periodically, `state.py:940-947`), not expiry.
- **Read**: greps over the two paths above plus `sqlitedict/sqlitedict.py`.

**Purge at open.** `[no source found]` in any project read. None purges when opening the store: diskcache, Django and aiocache all purge on write or timer; Node-RED/AppDaemon have no TTL. Purge-at-open is unusual among these peers. Cost data for it: `[no source found]`; diskcache's partial index on `expire_time` (`core.py:533`) is the evidence that an indexed `DELETE ... WHERE expire_time < now` is considered cheap enough to run on every write batch.



### SQLite Q1. Classifying corruption vs transient errors

**Python/aiosqlite mechanics (confirmed)**
- `sqlite3.Error` carries `sqlite_errorcode` and `sqlite_errorname` from Python 3.11. Hassette targets 3.11+, so the attributes are always present.
- The attribute is the extended code (`sqlite3_extended_errcode`), so a naive `== SQLITE_CORRUPT` misses `CORRUPT_INDEX` (779), `CORRUPT_SEQUENCE` (523), and `CORRUPT_VTAB` (267). Mask with `& 0xFF` to get the primary code (sqlite.org rescode, "least significant 8 bits").
- Exception class alone is not enough. CPython maps `SQLITE_CORRUPT` and every unlisted code, including `NOTADB`, to `DatabaseError`. `BUSY`, `LOCKED`, `IOERR`, `FULL`, `CANTOPEN`, `READONLY`, and `PERM` map to `OperationalError`. `DatabaseError` is a superclass of `OperationalError`, so `except sqlite3.DatabaseError` also catches the transient ones. This is why HA adds a string check.
- aiosqlite passes the original exception object through the future unchanged (probe printed `sqlite3 DatabaseError 26 SQLITE_NOTADB`), so code attributes survive the await.
- A NOTADB file is not detected by `sqlite3.connect()`. The error appears on the first statement that reads the file (probe: raised on `select ... sqlite_master`).

#### Pattern A: Primary-code classifier (mask `& 0xFF`)
- **Used by**: Android SQLite (platform), Firefox mozStorage (telemetry buckets).
- **How it works**: Android takes `errcode & 0xff` and maps CORRUPT and NOTADB to `SQLiteDatabaseCorruptException`. IOERR, FULL, BUSY, LOCKED, READONLY, CANTOPEN, and PERM each map to their own non-corrupt exception. Firefox puts CORRUPT and NOTADB in "corrupt", PERM, CANTOPEN, LOCKED, and READONLY in "access", IOERR in "diskio", FULL in "diskspace", and BUSY in "busy".
- **Strengths**: Stable across SQLite versions and locales. Extended codes are handled by the mask. Both treat NOTADB as corruption.
- **Weaknesses**: Needs the code attribute. Both are native code, where the code is always at hand. An unrecognized code needs a decision (Android's default is a generic exception).
- **Example**: https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/jni/android_database_SQLiteCommon.cpp (L164-170)
- **Read**: S/android_common.cpp L164-215; S/ff_conn.cpp L1040-1090.

#### Pattern B: Substring match on the exception message
- **Used by**: Home Assistant recorder, Signal-Desktop.
- **How it works**: HA checks `isinstance(cause, sqlite3.DatabaseError)` and `"malformed" in str(cause) or "not a database" in str(cause)`. Signal checks `SQLITE_CORRUPT`, `database disk image is malformed`, and `file is not a database`. Signal's JS driver may not expose codes.
- **Strengths**: Works on any driver and Python version. Trivial.
- **Weaknesses**: Message text is not an API. HA's comment says its purpose is to avoid moving away a DB that is only locked, because "sqlite does not give us a named exception for this". That is true of the exception class, but not of the code attribute (3.11+). It cannot see extended corrupt codes whose text differs (e.g. `CORRUPT_INDEX` text is the same "malformed" message today, but that is not guaranteed). The text is English only, and NOTADB appears in prose.
- **Example**: https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/core.py (`_handle_database_error`)
- **Read**: S/ha_core.py L1233-1250; S/sig_errors.ts L1-30.

#### Pattern C: Explicit "not corruption" list, so transient errors never trigger destructive handling
- **Used by**: Firefox Places.
- **How it works**: During schema init, `BUSY`, `FILE_IS_LOCKED`, `NO_DEVICE_SPACE`, and `OUT_OF_MEMORY` get one retry, then are reported as LOCKED, and the file is kept. Any other init failure is treated as corruption. The comment says "Some errors may not indicate a database corruption, for those cases we just bail out without throwing away a possibly valid places.sqlite."
- **Strengths**: Encodes the asymmetry: wrongly calling a healthy file corrupt costs the user's data, so the doubtful cases keep the file.
- **Weaknesses**: Firefox defaults the unknown case to corrupt (the opposite of what a refuse-and-keep policy needs; hassette keeps the file either way, so the cost of a false positive is only a refusal to start).
- **Example**: https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/places/Database.cpp (around L660-690)
- **Read**: S/ff_places.cpp L636-700.

#### Pattern D: Move aside with `.corrupt.<timestamp>` (other policy; here for contrast)
- **Used by**: Home Assistant recorder (also Firefox: backup and replace; Android default handler: delete).
- **How it works**: HA renames `db`, `db-wal`, and `db-shm` to `*.corrupt.<iso>` (the `SQLITE3_POSTFIXES` loop) and starts fresh. It also raises a Repairs issue listing the kept files.
- **Strengths/Weaknesses**: Contrasts with hassette's decided policy of leaving the file in place and refusing to start. Not a recommendation. Note HA itself treats a too-new schema the opposite way: it logs and returns without touching the file (Pattern in Q3).
- **Read**: S/ha_util.py L396-434, L436-505.

**Peers with nothing here**: AppDaemon (shelve) raises `PersistentNamespaceFailed` on any open failure and keeps the file. NetDaemon, Node-RED, and pyscript have no SQLite store. [no source found] for any peer using code-based classification in Python.

### SQLite Q2. Integrity checks on open

**Cost per sqlite.org**: `quick_check` is O(N), `integrity_check` is O(N log N), N being total rows. `quick_check` is "the same except it does not verify UNIQUE constraints and does not verify that index content matches table content". `integrity_check` also checks misformatted records, missing pages, freelist, and out-of-sequence entries. It reports at most 100 errors by default. Neither checks foreign keys.

**Correction to the brief's assumption**: HA does not run `quick_check`, even after an unclean shutdown. `run_checks_on_open_db` runs `basic_sanity_check` (a `SELECT` on each of a handful of tables, with `LIMIT 1` except `recorder_runs` and `schema_changes`) and `last_run_was_recently_clean`. The unclean-shutdown result only produces a warning log. Detection of corruption rests on the SELECTs raising `sqlite3.DatabaseError`. (`quick_check` and `integrity_check` appear nowhere in `util.py`, `core.py`, or `migration.py`; grep over all three.)

#### Pattern E: Cheap open-time probe (read real tables), no PRAGMA check
- **Used by**: Home Assistant recorder; Firefox Places (reads schema, page size, and `user_version` at open).
- **How it works**: HA selects from each important table and treats any `DatabaseError` as corrupt. Firefox treats a bad page size or a failed `InitSchema` as corrupt.
- **Strengths**: O(1) in DB size. Catches the file-header and schema-page damage (NOTADB, malformed schema) that stops the DB being used.
- **Weaknesses**: Does not find corruption deep in a table or index until a query touches it.
- **Example**: https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/util.py (`basic_sanity_check`)
- **Read**: S/ha_util.py L354-372, L373-410; S/ff_places.cpp L1095-1105.

#### Pattern F: Full check on demand or on idle, never on the open path
- **Used by**: Firefox Places, diskcache.
- **How it works**: Firefox runs `PRAGMA integrity_check` from `maintenanceOnIdle`. If it fails, it sets `places.database.replaceDatabaseOnStartup` so the replacement happens on the next startup. diskcache exposes `Cache.check()`, which runs `integrity_check` and emits warnings, only when the caller invokes it.
- **Strengths**: Open latency does not grow with DB size.
- **Weaknesses**: Corruption can sit unnoticed until the next maintenance run.
- **Example**: https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/places/PlacesDBUtils.sys.mjs (`checkIntegrity`)
- **Read**: S/ff_dbutils.mjs L30-40, L99-125, L1436-1450; python-diskcache `core.py` L1890-1925 (cloned in S/python-diskcache).

#### Pattern G: Check only after an error classified as corruption
- **Used by**: Signal-Desktop.
- **How it works**: `mainWorker.node.ts` catches the failed call, classifies it with `parseSqliteError`, and if Corrupted or Logic calls `runCorruptionChecks` (`integrity_check` plus the FTS5 `integrity-check`). If it recovers and the request was a plain read or write, it retries the request once.
- **Strengths**: Zero cost on the healthy path. The expensive check runs when there is a reason.
- **Weaknesses**: Needs a good error classifier (see Q1). Depends on message text in Signal's case.
- **Example**: https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/mainWorker.node.ts (L147-166)
- **Read**: S/sig_worker.ts L140-170; S/sig_server.ts L8213-8260.

**"They don't bother"**: Django (grep over the whole sqlite3 backend directory is empty), beets (`beets/dbcore/*.py` grep is empty), Datasette, and sqlitedict do nothing at open. [no source found] for any project here that runs `integrity_check` or `quick_check` on every open. The closest is hassette's current behavior.

### SQLite Q3. `PRAGMA user_version` conventions

#### Pattern H: `user_version == 0` means fresh/uninitialized; create then stamp
- **Used by**: Android `SQLiteOpenHelper`, Firefox Places (`databaseInitialized = currentSchemaVersion > 0`), Signal-Desktop (0 runs every migration from the start).
- **How it works**: Android: `version == 0` runs `onCreate` and then `db.setVersion(mNewVersion)`, all inside one transaction. Firefox: version 0 creates the schema, otherwise it migrates stepwise. Signal: each migration `db.pragma('user_version = N')` after it runs, and a final `user_version = MAX_VERSION`.
- **Strengths**: No separate "is this file new" detection. Legacy unstamped files and genuinely empty files take one path, so the code must be idempotent (Signal uses `IF NOT EXISTS`-style migrations).
- **Weaknesses**: A legacy file that already has your tables but `user_version = 0` is indistinguishable from an empty file. Android would call `onCreate` on it. Handling it means `CREATE TABLE IF NOT EXISTS` or inspecting `sqlite_master`.
- **Example**: https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/java/android/database/sqlite/SQLiteOpenHelper.java (L385-420)
- **Read**: S/android_helper.java L385-420; S/sig_mig.ts L1738-1800; S/ff_places.cpp L1186-1196.

#### Pattern I: Refuse a newer version, leave the file alone
- **Used by**: Signal-Desktop (`DBVersionFromFutureError`), Android (`onDowngrade` throws by default), Home Assistant recorder (its own `schema_changes` table).
- **How it works**: Signal throws before running anything: "User version is N but the expected maximum version is M". Android: `if (version > mNewVersion) onDowngrade(...)`, and the default implementation throws `SQLiteException("Can't downgrade database from version X to Y")` inside the transaction, so nothing is stamped. HA: `if schema_status.current_version > SCHEMA_VERSION` logs "newer ... either upgrade Home Assistant Core or restore the database from a backup compatible with this version" and returns, and the recorder doesn't start.
- **Strengths**: This is the policy hassette already decided. All three leave the file untouched and tell the user how to get out (upgrade, or restore a backup).
- **Weaknesses**: A downgrade has no automated path. Android apps that override `onDowngrade` to wipe the DB lose data (a documented hazard, not read from code here).
- **Example**: https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/migrations/index.node.ts (L1765-1770); https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/core.py (L785-794)
- **Read**: S/sig_mig.ts L1765-1770; S/android_helper.java L546-548; S/ha_core.py L785-794.

#### Pattern J: Downgrade only resets the number (Firefox)
- **Used by**: Firefox Places.
- **How it works**: The code comment says "The only thing we will do for downgrades is setting back the schema version, so that next upgrades will run again the migration step." It never refuses.
- **Strengths**: Users can roll back a browser.
- **Weaknesses**: Old code reads data written under a newer schema. Firefox accepts that because every Places schema change is additive in practice, and it can replace the DB on failure. Not suitable if a refusal policy is wanted.
- **Read**: S/ff_places.cpp L1210-1220.

#### Pattern K: Migration table instead of `user_version`
- **Used by**: Home Assistant (`schema_changes`), sqlite-utils (`_sqlite_migrations`), Django (`django_migrations`).
- **How it works**: Versions or applied names live in a table. sqlite-utils filters `already_applied` against known names and never compares, so a DB newer than the code is silently accepted. HA and Signal do compare and refuse.
- **Strengths**: Records history (HA keeps initial and current version, so downgrade can be seen).
- **Weaknesses**: A second source of truth next to the header. A KV file with a single `user_version` is simpler; no check is possible before opening a table.
- **Read**: S/ha_migration.py L222-262; sqlite-utils `migrations.py` L20-140.

**"They don't bother"**: Datasette (only `schema_version` for caching), beets, and Django never stamp `user_version`. sqlite.org says SQLite itself never uses it (pragma.html L2139-2143), so the app owns the semantics. [no source found] for a project that stamps fresh files and treats a pre-existing unstamped file with the right tables differently from an empty one.

### SQLite Q4. `synchronous=FULL` vs `NORMAL` in WAL

**sqlite.org** (pragma.html L1839-1880, wal.html L263-312):
- FULL in WAL is ACID, including durable, and syncs the WAL on every commit.
- NORMAL in WAL "is always consistent" and "does lose durability. A transaction committed in WAL mode with synchronous=NORMAL might roll back following a power loss or system crash". Durable across application crashes regardless of setting. It syncs only at checkpoint. sqlite.org: NORMAL gives "the best balance ... for most applications ... that is not important for most applications".
- EXTRA is the same as FULL in WAL.
- No overhead figure for FULL appears on those pages. [no source found] for a published per-commit cost; it depends on fsync latency of the device.

#### Pattern L: WAL + NORMAL
- **Used by**: python-diskcache (default `sqlite_synchronous: 1`), Home Assistant (when `commit_interval` is non-zero, which is the default), Firefox Places (WAL branch; comment says "since we use synchronous = NORMAL, an fsync happens only at checkpoint time"), Litestream (recommended in Tips), hassette's own telemetry DB.
- **How it works**: `PRAGMA synchronous=NORMAL` after `journal_mode=WAL`. HA comment: "The synchronous=NORMAL setting is a good choice for most applications running in WAL mode." Firefox caps WAL at ~2 MB (`DATABASE_MAX_WAL_BYTES`) so a crash loses little.
- **Strengths**: Fast. Cannot corrupt.
- **Weaknesses**: Last commits can vanish on power loss or OS crash. Firefox and HA accept that for history and states. Litestream notes durability is already weakened by async replication.
- **Example**: https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/util.py (L790-798)
- **Read**: S/ha_util.py L783-800; S/ff_places.cpp L76-90; python-diskcache `core.py` L56-58; S/litestream_tips.txt L132-141.

#### Pattern M: WAL + FULL
- **Used by**: Signal-Desktop (`switchToWAL`: `journal_mode = WAL`, `synchronous = FULL`), HA recorder when `commit_interval` is 0, Firefox Places in its non-WAL branch (`JOURNAL_TRUNCATE` + FULL, "to ensure maximum data integrity, even in case of crashes or unclean shutdowns").
- **How it works**: HA ties the choice to how often it commits: FULL only when every event commits immediately, NORMAL when it batches. Signal sets FULL unconditionally for message data.
- **Strengths**: Committed transactions survive power loss.
- **Weaknesses**: An fsync per commit. HA avoids it by batching, not by relaxing durability on the hot path.
- **Example**: https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/Server.node.ts (L956-959)
- **Read**: S/sig_server.ts L955-960; S/ha_util.py L790-798; S/ff_places.cpp L305-320.

#### Pattern N: Leave the SQLite default
- **Used by**: Django (no `synchronous` pragma anywhere in the backend; SQLite defaults to FULL unless compiled otherwise, and the default journal mode is DELETE).
- **Weaknesses**: Not a recommendation for WAL: once WAL is enabled the default FULL still applies.
- **Read**: grep over S/django/django/db/backends/sqlite3/ returned no hits.

#### Anti-pattern: `synchronous=OFF`
- **Used by**: sqlitedict (always, line 485, with default journal `DELETE`). sqlite.org: OFF "might become corrupted" if the OS crashes or power fails. Firefox sets OFF only when an env var named `ALLOW_PLACES_DATABASE_TO_LOSE_DATA_AND_BECOME_CORRUPT` is set.
- **Read**: sqlitedict `sqlitedict.py` L476-488; S/ff_places.cpp L288-300.


## Anti-Patterns


- **Closing or deleting a shared file from one owner without checking others.** Seen in code, not documented as a known issue: AppDaemon `remove_persistent_namespace` (`state.py:219-236`). It is the shape of hassette's current corruption bug.
- **Using `None` as both "no TTL" and "use the default".** aiocache needs SENTINEL (`base.py:525`), Django needs `DEFAULT_TIMEOUT`; a `ttl: float | None = None` default that means "inherit" collides with "never expires".
- **Reads that delete.** diskcache avoids writes on `get` explicitly (`core.py:784`); Django's `get_many` does delete expired rows it reads, which would take a write lock on a read path.

- **Treating every `sqlite3.DatabaseError` as corruption.** `OperationalError` (BUSY, LOCKED, FULL, IOERR, CANTOPEN, READONLY, PERM) is a subclass, so `except DatabaseError` also catches transient and environmental failures. HA and Firefox both add an extra guard for this reason.
- **Comparing `sqlite_errorcode == SQLITE_CORRUPT` without masking.** The attribute is the extended code, so CORRUPT_INDEX (779) and friends are missed.
- **Defaulting an unknown failure to "corrupt" and replacing the file** (Firefox, Android default handler). A refuse-and-keep policy does not need this default; unknown codes should surface as unclassified errors, not corrupt.
- **`synchronous=OFF` as a library default** (sqlitedict).



## Relevance to Us

- **Peers don't need the one-object-per-path registry.** It's the AC with the most machinery, and no peer builds one keyed by path. diskcache, sqlitedict, SQLAlchemy and HA's `Store` let several objects open one file, and that's safe for them because none of them deletes or recreates the file. Their duplicates only coordinate through SQLite's own locking. #2748 is caused by the delete, not by the duplicate objects. Once the refusal policy removes the delete, sibling objects on one file behave like diskcache's. The registry would add a lifetime problem across reloads, per-consumer TTL handles, a path-normalization rule and a test-reset hook. No peer carries any of those, and refcounted release has no precedent (`[no source found]`). What duplicates still cost is extra connections and `busy_timeout` contention between siblings. Today's design already has that, and nobody has reported it.
- **Peers don't purge expired rows at open.** diskcache culls a bounded batch on each write, Django culls on write past a size cap, and HA, Node-RED and AppDaemon have no TTL at all. A single `DELETE ... WHERE expires_at < now` at open is still cheap at hassette's sizes. It's a full scan, since there's no index on `expires_at`, and it costs a write at startup. Today's lazy delete on `get()` already keeps reads correct.
- **Python 3.11+ makes code-based classification easy.** `sqlite_errorcode & 0xFF` in `{SQLITE_CORRUPT, SQLITE_NOTADB}` is the Android and Firefox classifier. It replaces string matching and keeps BUSY, LOCKED, FULL, IOERR, CANTOPEN, READONLY and PERM from being read as corrupt. hassette keeps the file either way, so a misclassification only means the wrong reason text or a refusal that a retry would have avoided. It never means lost data.
- **No peer runs a full check on every open.** HA, the most relevant peer, runs only a cheap `SELECT` probe. The persistence-model brief assumed otherwise, and this survey corrects it. hassette's per-open `integrity_check` costs O(N log N) on every start. A probe on `cache_entries` catches header damage (NOTADB) and schema-page damage, the failures that make a file unusable.
- **`user_version` 0 conventionally means fresh or unstamped.** Android and Signal both read it that way, and both refuse a newer version without touching the file, as do HA and the refusal policy. Nobody tells a legacy unstamped file apart from an empty one. For #4294, today's format is version 0, so the gate is "refuse `user_version > 0`" and needs no stamping. #4296 then stamps 1 when it changes the format.
- **`FULL` is the durable choice, and peers with must-not-lose data use it.** Signal runs FULL unconditionally for message data. HA uses FULL only when it commits every event immediately, and uses NORMAL when it batches. The cache commits on every `set()`, so FULL means an fsync per `set()`. No published cost figure exists for that.

## Recommendation

1. **Drop the per-path registry.** Fix #2748 by removing the delete: each instance keeps its own store object, and each one independently refuses a bad file. This contradicts #4294's AC ("exactly one store object per process"), so it's the user's call. It also removes the shared-lifetime, TTL-handle, path-key and test-reset decisions. *Keep the registry instead if* sibling contention or a cross-instance invariant (for example, the reset action in #4542 needing one object to swap) turns out to need it. In that case, follow Django and Node-RED (Pattern 1b/1c): one owner keeps it open for the process lifetime with no refcounting, and per-consumer TTL lives on a thin handle with a sentinel default (Pattern 2a).
2. **Classify corruption by primary code**, CORRUPT or NOTADB after `& 0xFF`. Anything else re-raises as an ordinary error and leaves the file untouched.
3. **Replace `integrity_check` with a cheap probe** at open: read `user_version`, then `SELECT 1 FROM cache_entries LIMIT 1`. This matches HA and the 2026-12-01 trim.
4. **Make the `user_version` gate "refuse anything greater than 0"** for this issue, with no stamping. #4296 stamps 1.
5. **Set `synchronous=FULL`** on both connection paths, as the AC asks and Signal does. Name the per-`set()` fsync cost and the missing measurement as an accepted gap.
6. **Purge at open:** either keep the AC's single `DELETE` at open, which is cheap, or drop it and rely on the lazy delete on read. Peers lean toward on-write or never, so this is a minor call.

## Gaps

Sharing, settings and purge research:


- NetDaemon: grepped `src/` for persist/storage/SaveData/IDataRepository, found only `IAppStateManager` (enable/disable). No per-app KV store found.
- pyscript: read via docs highlights only; it exposes `state.persist()` through HA restore-state and no SQLite store. Source not opened.
- Celery result backends, beets, Datasette, peewee: not opened. A project not read is not evidence either way.
- No project documents a registry reset hook for tests or a refcounted release. Django's own test-suite handling of `_caches` was not opened.
- HA `Store`: I did not find whether two `Store` objects with the same key in one `hass` are detected or warned about; `storage.py` has no such registry in the lines I read (89-130, grep of the rest).

SQLite research:

- **Real-world corrupt-code distribution**: no source says how often `NOTADB`, `CORRUPT`, and `CORRUPT_*` extended codes occur in practice. Only NOTADB was reproduced here (probe on a random-bytes file). I could not construct a CORRUPT_INDEX or CORRUPT_SEQUENCE file in this session, so I did not check which extended codes CPython surfaces for them. They are derived from sqlite.org's list plus the CPython `raise_exception` source (extended code stored as `sqlite_errorcode`).
- **Cost of FULL vs NORMAL in WAL**: no published figure found on sqlite.org, HA docs, Litestream, or Signal. Only the mechanism (an fsync per commit vs at checkpoint) is documented. A measurement on hassette's target storage (HAOS SD/SSD) would be needed.
- **Django, beets, Datasette**: confirmed only by grep for pragmas and error handling in the relevant directories; I did not read their error paths beyond that.
- **pyscript**: `gh search code` returned no SQLite hits; I did not clone and read it further.
- **Android downgrade hazard** (apps overriding `onDowngrade` to wipe): not read from code or docs here; omitted from conclusions.
- **Exa**: not used; primary sources were fetched directly. No fallback to WebSearch was needed.

## Sources

Sharing, settings and purge (`Opened` no = not opened):


- https://github.com/grantjenks/python-diskcache — `diskcache/core.py`, `diskcache/fanout.py`, `docs/tutorial.rst` — code. **Opened** yes. Key: no process-wide registry; "Two Cache objects may reference the same directory"; per-thread sqlite connection; `expire=` is per call; cull on write. Relevance: closest SQLite-KV-with-TTL peer.
- https://github.com/RaRe-Technologies/sqlitedict — `sqlitedict.py` — code. **Opened** yes (grep for registry/instance tracking: none found). Key: every `SqliteDict(path)` builds its own thread+connection; no sharing, no TTL. Relevance: shows "just let each consumer open its own" as the baseline.
- https://github.com/django/django — `django/core/cache/__init__.py`, `django/utils/connection.py`, `backends/db.py`, `backends/locmem.py`, `backends/base.py` — code. **Opened** yes. Key: per-alias handler (thread-local) builds one backend object per alias; locmem keeps a module-level registry keyed by LOCATION; DB backend culls probabilistically on write. Relevance: registry, per-alias TIMEOUT, culling.
- https://github.com/aio-libs/aiocache — `aiocache/base.py`, `aiocache/backends/memory.py` — code. **Opened** yes. Key: `Cache(ttl=, namespace=)` default per object, per-call `ttl=` override via SENTINEL; memory backend expires with `loop.call_later` per key. Relevance: per-consumer defaults over a backend.
- https://github.com/home-assistant/core — `homeassistant/helpers/storage.py`, `singleton.py`, `restore_state.py` — code. **Opened** yes. Key: `Store(hass, version, key)` is one object per key by convention, no registry keyed by key; process singletons live in `hass.data` via `@singleton`. Relevance: the framework hassette plugs into.
- https://github.com/AppDaemon/appdaemon — `appdaemon/state.py` (lines 118-240) — code. **Opened** yes. Key: persistent namespaces are a dict keyed by namespace name; second add returns early; removal closes and unlinks the file. Relevance: nearest peer for a shared-by-name persistent store.
- https://github.com/node-red/node-red — `packages/node_modules/@node-red/runtime/lib/nodes/context/index.js`, `localfilesystem.js` — code. **Opened** yes. Key: module-level `stores` map keyed by store name, opened at start, closed at runtime shutdown; scopes are keys inside one store; no TTL. Relevance: registry with process-lifetime ownership.
- https://github.com/net-daemon/netdaemon — grep of `src/` for persist/storage/SaveData. **Opened** partially (search only). Key: nothing found; `IAppStateManager` is app enable/disable, not a KV store. Relevance: none (gap).
- https://hacs-pyscript.readthedocs.io/en/latest/reference.html — docs. **Opened** via search highlights only. Key: only `state.persist()` for `pyscript.*` entities (HA restore-state), no per-app KV or SQLite. Relevance: none for these questions.
- https://docs.sqlalchemy.org/en/21/core/connections.html and https://docs.sqlalchemy.org/en/21/core/engines.html — docs. **Opened** via search highlights. Key: "once per particular database URL, held globally for the lifetime of a single application process". `sqlalchemy/lib/sqlalchemy/dialects/sqlite/pysqlite.py:673` and `aiosqlite.py:340` — code, **Opened** yes: file DBs get a queue pool, `:memory:` gets StaticPool/SingletonThreadPool. Relevance: engine-per-URL convention; the library does not enforce it.
- https://github.com/omnilib/aiosqlite — `aiosqlite/core.py` — code. **Opened** yes (connection/thread structure only). Key: one worker thread per `Connection`, `close()` stops it; no registry. Relevance: confirms hassette's own layer has to own sharing.


SQLite internals and peers:


| Source | URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|---|
| HA recorder `util.py` | https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/util.py | code | yes (S/ha_util.py L318-435, L740-800) | Open-time check is `SELECT` per table (`basic_sanity_check`), not `quick_check`/`integrity_check`. Corrupt file is renamed to `.corrupt.<iso>` including `-wal` and `-shm`. `synchronous` is NORMAL if `commit_interval` else FULL. | Direct peer; the closest to hassette's situation |
| HA recorder `core.py` | https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/core.py | code | yes (S/ha_core.py L775-795, L1233-1250, L1315-1325, L1505-1520) | Runtime corruption is detected by substring match on `"malformed"`/`"not a database"` in `err.__cause__` (a `sqlite3.DatabaseError`). The comment says the match avoids moving away a DB that is merely locked. A schema newer than the code logs an error and the recorder refuses to start without touching the file. | Direct peer; shows both the string-match smell and the refuse-newer policy |
| HA recorder `migration.py` | https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/migration.py | code | yes (S/ha_migration.py L222-345) | Version lives in the `schema_changes` table, not `user_version`. | Peer for Q3 |
| CPython `Modules/_sqlite/util.c` | https://github.com/python/cpython/blob/main/Modules/_sqlite/util.c | code | yes (S/cpy_util.c L34-153) | Exception class is chosen from the primary code (`sqlite3_errcode`). `sqlite_errorcode` is set from `sqlite3_extended_errcode`, so it holds the extended code. | Q1 core |
| CPython `sqlite3.rst` | https://github.com/python/cpython/blob/main/Doc/library/sqlite3.rst (L1893-1907) | docs | yes | `sqlite_errorcode` and `sqlite_errorname` were added in 3.11. | Q1 |
| aiosqlite `core.py` | https://github.com/omnilib/aiosqlite/blob/main/aiosqlite/core.py (L60-76) | code | yes (S/aiosqlite) | The worker thread catches `BaseException` and calls `future.set_exception(e)`, so the original exception object passes through. | Q1 |
| Local probe (3.12.3/sqlite 3.45.1 and the worktree's 3.14.5/sqlite 3.53.1) | S/probe.py | command output | yes | Random-bytes file: `DatabaseError 26 SQLITE_NOTADB 'file is not a database'` (also through aiosqlite, same class and attrs). Held write lock: `OperationalError 5 SQLITE_BUSY 'database is locked'`. | Q1 |
| sqlite.org result codes | https://sqlite.org/rescode.html | docs | yes (S/rescode.txt) | The primary code is the low 8 bits of an extended code. Corrupt extended codes: `CORRUPT_INDEX` 779, `CORRUPT_SEQUENCE` 523, `CORRUPT_VTAB` 267. `IOERR_CORRUPTFS` is 8458, which is IOERR, not CORRUPT. `NOTADB` (26) means "file does not appear to be an SQLite database". | Q1 |
| Firefox `storage/mozStorageConnection.cpp` | https://github.com/mozilla-firefox/firefox/blob/main/storage/mozStorageConnection.cpp (L1005-1090) | code | yes (S/ff_conn.cpp) | Telemetry buckets by primary code: CORRUPT+NOTADB = "corrupt"; PERM, CANTOPEN, LOCKED, READONLY = "access"; IOERR, NOLFS = "diskio"; FULL, TOOBIG = "diskspace"; BUSY = "busy". | Q1 |
| Firefox Places `Database.cpp` | https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/places/Database.cpp | code | yes (S/ff_places.cpp L288-325, L636-700, L905-935, L1186-1226) | On `NS_ERROR_FILE_CORRUPTED` it backs up, replaces, and tries to clone tables. BUSY, LOCKED, NO_DEVICE_SPACE, and OOM are explicitly NOT treated as corruption (retry once, then report LOCKED, file kept). Schema is `user_version > 0` for "initialized". Downgrade only resets the version. Journal mode is WAL with `synchronous` as set by `SetupDurability`. | Q1, Q2, Q3, Q4 |
| Firefox `PlacesDBUtils.sys.mjs` | https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/places/PlacesDBUtils.sys.mjs (L30-40, L99-125, L1436-1450) | code | yes (S/ff_dbutils.mjs) | `PRAGMA integrity_check` runs in idle maintenance (`maintenanceOnIdle`), never at open. On failure it sets a pref so the DB is replaced on next startup. | Q2 |
| Signal-Desktop `ts/sql/errors.std.ts` | https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/errors.std.ts | code | yes (S/sig_errors.ts) | Classifies by message substring: `SQLITE_CORRUPT`, `database disk image is malformed`, `file is not a database`. | Q1 |
| Signal-Desktop `mainWorker.node.ts` | https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/mainWorker.node.ts (L147-166) | code | yes (S/sig_worker.ts) | `runCorruptionChecks` (which runs `integrity_check` plus an FTS5 integrity check) fires only after a call fails with a Corrupted/Logic-classified error. | Q2 |
| Signal-Desktop `Server.node.ts` | https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/Server.node.ts (L955-960, L8213-8260) | code | yes (S/sig_server.ts) | WAL plus `synchronous = FULL`. | Q4 |
| Signal-Desktop `migrations/index.node.ts` | https://github.com/signalapp/Signal-Desktop/blob/main/ts/sql/migrations/index.node.ts (L1738-1800) | code | yes (S/sig_mig.ts) | `user_version > MAX_VERSION` throws `DBVersionFromFutureError`. Unstamped (0) runs every migration. Each migration stamps `user_version`. | Q3 |
| Android `SQLiteOpenHelper.java` | https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/java/android/database/sqlite/SQLiteOpenHelper.java (L385-420, L546) | code | yes (S/android_helper.java) | `version == 0` means fresh, so `onCreate` runs and then `setVersion`. `version > new` calls `onDowngrade`, which throws "Can't downgrade database" by default. | Q3 |
| Android `android_database_SQLiteCommon.cpp` | https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/jni/android_database_SQLiteCommon.cpp (L164-215) | code | yes (S/android_common.cpp) | `switch (errcode & 0xff)`: CORRUPT and NOTADB (with the comment "treat unsupported file format as corruption also") map to `SQLiteDatabaseCorruptException`. IOERR, FULL, BUSY, LOCKED, READONLY, CANTOPEN, and PERM each get their own non-corrupt class. | Q1: canonical code-based classifier |
| Android `DefaultDatabaseErrorHandler` | https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/java/android/database/DefaultDatabaseErrorHandler.java | code | yes (partial read) | Default on corruption is to delete the file. Apps can override. | Q1 (contrast with leave-in-place) |
| sqlite.org PRAGMA | https://sqlite.org/pragma.html | docs | yes (S/pragma.txt L1126-1165, L1602-1612, L1815-1895, L2134-2145) | `quick_check` is O(N), `integrity_check` is O(N log N), with N being the total row count. `quick_check` skips UNIQUE and index-content checks. `user_version` is an app-owned integer at header offset 60. WAL + NORMAL "is always consistent" but "might roll back following a power loss"; FULL is durable in WAL. | Q2, Q3, Q4 |
| sqlite.org WAL | https://sqlite.org/wal.html (L263-312) | docs | yes | With FULL the WAL is synced on every commit. With NORMAL only checkpoints sync. | Q4 |
| python-diskcache `core.py` | https://github.com/grantjenks/python-diskcache/blob/master/diskcache/core.py (L56-58, L1890-1925) | code | yes | Default `sqlite_journal_mode='wal'`, `sqlite_synchronous=1` (NORMAL). `check()` runs `integrity_check` only when the user calls it. No "corrupt" handling anywhere (grep for `corrupt` returns nothing). | Q2, Q4 |
| sqlitedict | https://github.com/piskvorky/sqlitedict/blob/master/sqlitedict.py (L481-485) | code | yes | Default `journal_mode=DELETE`, always `PRAGMA synchronous=OFF`. | Q4 anti-example |
| Django sqlite3 backend | https://github.com/django/django/tree/main/django/db/backends/sqlite3 | code | yes (grep) | `grep -rn "synchronous\|user_version\|quick_check\|integrity_check\|journal_mode"` over that directory returns nothing. Django leaves SQLite defaults and tracks schema in the `django_migrations` table. | Q2, Q3, Q4 "they don't bother" |
| sqlite-utils `migrations.py` | https://github.com/simonw/sqlite-utils/blob/main/sqlite_utils/migrations.py | code | yes (L20-140) | Table `_sqlite_migrations`. Applied migrations are a set used as a filter, so a DB that is ahead of the code is silently accepted. | Q3 |
| Datasette | https://github.com/simonw/datasette | code | yes (gh search `user_version`, no hits in `datasette/`) | Uses `PRAGMA schema_version` only for cache invalidation (`database.py:_schema_version`). No user_version stamping and no corruption handling found. | Q3 "they don't bother" |
| beets `dbcore/db.py` | https://github.com/beetbox/beets/tree/master/beets/dbcore | code | yes (grep) | `grep -rn "user_version\|quick_check\|integrity_check\|synchronous\|journal_mode\|DatabaseError"` over `beets/dbcore/*.py` returns nothing. Schema is reconciled by inspecting columns. | Q2, Q3 "they don't bother" |
| AppDaemon `state.py`, `utils/state.py` | https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/state.py (L203-215) | code | yes | Persistence is `shelve` (dbm), not SQLite. A failure to open raises `PersistentNamespaceFailed` and does not wipe the file. | Peer: fail loudly, leave in place |
| NetDaemon, Node-RED | https://github.com/net-daemon/netdaemon, https://github.com/node-red/node-red | code | yes (grep) | `grep -rIl -i sqlite` over source finds no production SQLite use. No peer SQLite policy exists. | Peers with no relevant behavior |
| pyscript | https://github.com/custom-components/pyscript | code search | partial (`gh search code "sqlite"` returned nothing) | Persistence goes through HA RestoreState, so no SQLite of its own. | Peer with no relevant behavior |
| Litestream tips | https://litestream.io/tips/ (the "Synchronous PRAGMA" section) | docs | yes (S/litestream_tips.txt) | Recommends `PRAGMA synchronous = NORMAL` in WAL: fsync only at checkpoint, "safe as the WAL file is append only", trading durability for speed without corruption risk. | Q4 |
| hassette prior research | design/research/2026-10-16-addon-sqlite-backup-snapshot/prior-art.md L11, design/research/2026-02-16-sqlite-command-pattern/prereq-05-schema-design.md L256 | docs | skimmed | Hassette's telemetry DB already runs WAL + NORMAL. Nothing on corruption classification or user_version. | Context only |
