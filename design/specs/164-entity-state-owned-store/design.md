# Design: App-declared entity state moves to hassette-state.db

**Date:** 2026-12-01
**Status:** built
**Mode:** sketch
**Issues:** #4295
**Prior art:** design/research/2026-12-01-sqlite-store-hardening-prior-art/prior-art.md, design/research/2026-11-19-persistence-model/research.md, design/research/2026-12-01-owned-state-write-serialization/prior-art.md

## Summary

App-declared buttons, switches, sensors and binary sensors (spec 157) are stored in the `integration_entities` table of `hassette.db`, along with the last value and attributes of each stateful one. `hassette.db` holds observed data, and every documented way to recover it is to delete the file: corruption, a too-new schema, or a rollback across a migration. Each of those also resets the values apps declared. `hassette.db` also runs `synchronous=NORMAL` (`src/hassette/core/database_service.py:538`), so a power cut can roll back a switch value that HA has already shown, because spec 157 D10 commits before it publishes.

This change moves that state into a new owned-state file, `hassette-state.db`. The file holds one JSON document per `(app_key, instance_name)` and refuses in place like the app cache does since #4294 (spec 163): a corrupt or too-new file is never deleted, moved or recreated, and only instances that declare entities go `FAILED`.

- **What moves.** `src/hassette/core/integration_store.py` keeps all the SQL and gets a new backend. `IntegrationService` (`src/hassette/core/integration_service.py`) makes three store calls: the startup load, `persist_instance_set` and `persist_state`. The `Integration` handles, the declarations, the web API, `/ws` and the HA-facing protocol are unchanged.
- **Where each new piece lives.**
  - **An entity-state store class** in `src/hassette/core/integration_store.py`, beside the SQL it runs. It owns:
    - the `hassette-state.db` connection: open, D2's check, its own pragma set (D3) and DDL, the startup load, and close
    - its write-queue instance (D1)
    - the refusal state: the file-level refusal (D4) and the set of refused instance keys (D7)

    Its write methods raise `StoreRefusedError` for a refused file or instance, so the refusal check sits in the store rather than in `IntegrationService`. `IntegrationService` creates the store in `on_initialize` and closes it in shutdown and cleanup. Closing drains the store's queue with a timeout before closing the connection.
  - **An instance's set becomes empty** when a commit has no declarations while the instance has stored entities (`integration.py:561`). The store deletes the instance's row rather than writing `{"entities": []}`, which matches today's replace-set: it deletes every row of an instance that declares nothing.
  - **`IntegrationService`'s storage hooks** stay the harness seam: `run_write` (now submits to the store's queue), the startup load (replacing `prune_and_load`, with no prune), `persist_instance_set` and `persist_state`. `HarnessIntegrationService` (`src/hassette/testing/_harness_resources.py`) overrides the same hooks and never creates a store, so the harness never opens a file and never refuses.
  - **The write-queue class**, extracted from `DatabaseWriteQueueMixin` and kept in `src/hassette/core/database_write_queue.py`. `DatabaseService` and the entity store each own an instance (D1).
  - **The corruption classifier and the open-time file check**, moved to `src/hassette/utils/aiosqlite_utils.py` and shared with `AsyncCache` (D2).
  - **`StoreRefusedError` becomes store-aware** (`src/hassette/exceptions/storage.py`). Today its message says "cache database" and its suggestions say "delete it to start this app's cache empty". It gains the kind of file and an optional instance:
    - its message names the file, plus the `(app_key, instance_name)` for a D7 refusal. A D7 refusal reuses the `"corrupt"` reason, with `found` and `supported` left unset
    - its suggestions for `hassette-state.db` say that deleting the file resets every declared value, or point to the one-instance reset in troubleshooting

    The cache's message and suggestions stay as they are.
- **One INFO line on open.** It gives the file's path, whether the file was created or opened, and how many documents and entities loaded, so a reset caused by a lost file can be told apart from a normal start. A refusal logs its ERROR instead (D4, D7).
- **The startup prune is removed** (spec 155 D13, amended 2026-12-01). The documents of instances that are no longer in config are kept, and come back if the instance returns (D8).
- **Existing values are reset once, not copied.** Migration `031.sql` drops `integration_entities` from `hassette.db`. At the first start, apps set their switch and sensor values again.
- **Docs:**
  - `docs/pages/core-concepts/apps/integration-entities.md`: says where values live and what deleting `hassette-state.db` resets.
  - `docs/pages/core-concepts/internals/service-details.md`: the `integration_entities` row leaves the `hassette.db` table list.
  - `design/specs/155-hacs-app-entities/design.md` (`**Status:** ratified`, so it is edited in place): D13's 2026-12-01 amendment changes "kept, not loaded or published" to "kept and not published", to match D8.
  - `docs/pages/troubleshooting.md`: the "Safe to delete" paragraph goes back to telemetry history only. A new entry covers a refused `hassette-state.db` (D4) or a refused instance document (D7). Stop Hassette first, since deleting the file while it runs does nothing visible: the open connection keeps writing to the unlinked file. To reset every value, delete `hassette-state.db`, `hassette-state.db-wal` and `hassette-state.db-shm` together. To reset one instance, run a one-line `sqlite3 hassette-state.db "DELETE FROM entities WHERE app_key = '...' AND instance_name = '...'"`. A refused document belonging to an instance no longer in config logs its ERROR at every start until it is removed. The pair comes from D7's ERROR line.
- **Spec 157 Addendum:** a dated entry records the move. The spec's body is frozen (`**Status:** built`).

**Out of scope:**
- the overrides table (#3285)
- snapshot and backup of the owned files (#4297). Until #4297 lands, add-on backups include `hassette-state.db` and its `-wal`/`-shm` as a live copy with no snapshot, because the add-on's `backup_exclude` and `backup_pre` cover only `hassette.db` (`hassette-addon/hassette/config.yaml:40-46`). A backup taken while a write or checkpoint is running can restore as a torn file, which D4 then refuses as `corrupt`. `cache.db` has the same exposure today, and this change accepts it.
- moving a bad `hassette.db` aside (#4298)
- the in-app reset of a refused store (#4542)
- any tombstone purge
- the store-status registry and health surfacing (trimmed in the persistence brief's 2026-12-01 "Scope trim")

## Posture

- **Failure handling:** loud failure. A refused file logs one ERROR line and sends every instance that declares entities to `FAILED` with a reason naming the file. There is no retry and no fallback to an empty store. Inside a document that parses, a record or value that doesn't parse falls back as it does today: a declaration that doesn't parse is skipped with a WARNING, and a value that doesn't parse is restored as the default state with a WARNING. Both are rewritten at the instance's next commit. This mirrors spec 163.
- **Compatibility:** break freely. Existing stored values are reset once, not copied, per the AC and the brief's trim. `integration_store`, the `IntegrationService` storage hooks and `HarnessIntegrationService` change shape with no shims. The app-facing entity API, the web API, `/ws` and the HA wire protocol are unchanged.
- **Scope:** the issue's AC, plus the write-queue extraction D1 requires, which refactors `DatabaseService`'s queue internals and is pinned by its existing tests. The out-of-scope list in Summary stands.
- **Rollout:** ships outright. Migration `031.sql` drops the old table. The one-time reset is announced through the PR (D10). There is no flag.
- **Hardening:** project defaults. The one exception is the `synchronous` level of `hassette-state.db`, which is D3.
- **Altitude:** build. One issue, built in one session. D1's queue extraction pushes it toward the large end of medium.

## Decisions

### D1: How are `hassette-state.db` writes serialized?

**Situation:** Today every entity write runs as a job on `DatabaseService`'s single write worker (`IntegrationService.run_write` → `database_service.submit()`, `src/hassette/core/integration_service.py:134-136`). The worker task owns each job, which gives entity writes three guarantees:

- A started job runs to completion even if its caller is cancelled, so spec 157 D10's sequence (commit, then memory, then revision bump and publish) can't be torn.
- `submit()` bounds the wait for a job to start (`write_submit_timeout_seconds`).
- Shutdown drains queued writes with a timeout.

These come from `src/hassette/core/database_write_queue.py`. Its worker functions take the service, and its `submit`/`enqueue`/drain methods live on `DatabaseWriteQueueMixin`, which keeps the queue's state on `DatabaseService`. About 26 references in `core/` outside that module reach the state: the heartbeat, wedge detection and counters.

`hassette-state.db` needs its own connection. Whether it also needs its own serializer was re-evaluated after the sketch challenge. An earlier choice, a lock taken in the caller's task, lost all three guarantees. Every peer gives each durable file its own serializer, and none routes two files through one writer (`design/research/2026-12-01-owned-state-write-serialization/prior-art.md`, P1). A worker that owns the whole job is what prevents the tear (P2).

**Deciding factor:** keep every guarantee entity writes have today, with each file isolated from the other, and with one write-queue implementation.

| | A: Extract the write queue into a standalone class; `DatabaseService` and the entity store each own an instance | B: A minimal store-owned worker (an `asyncio.Queue` plus one task; `close()` drains with a timeout) | C: Reuse `DatabaseService`'s queue; jobs write to the new file's connection | D: A lock in the caller's task (the first draft's choice) |
|---|---|---|---|---|
| Cancellation-safe job (no tear) | Yes | Yes | Yes | No: a cancel between commit and memory update leaves them disagreeing |
| Bounded wait to start | Yes, the same `submit()` | No | Yes | No |
| Shutdown drain without discarding | Yes | Yes | Yes | No |
| Isolation from telemetry load and wedges | Yes | Yes | No: an `enqueue()` storm can time out a `set()`, and a stall on either file reads as a `DatabaseService` wedge | Yes |
| Write-queue implementations | One | Two (a partial copy) | One | One plus a lock |
| Cost | A refactor of `DatabaseWriteQueueMixin` into a class `DatabaseService` composes, pinned by the existing write-queue tests | About 40 new lines | No new code | A lock in `run_write` |
| #3285 reuse | Opens its own instance, or shares the entity store's | A second copy, or shares the store | Same coupling | Same lock |
| What peers do | HA recorder: a dedicated worker per database file, with hassette's bounded start and non-discarding drain | HA recorder's shape without the bounds | No peer shares one writer across files | HA `Store`, which is only safe because it updates memory before the write |

**Recommendation:** A, because it keeps all three guarantees with per-file isolation, as every peer has, and leaves one tested queue implementation instead of two.
**Pick B instead if** this PR must leave `DatabaseService` untouched, and you accept a second, smaller worker with no start bound.
**Pick C instead if** you accept entity writes sharing fate with telemetry, in exchange for no new code.
**Reversibility:** easy (the store's instance can be swapped for another serializer without changing the file)
**Ratified:** Chose extracting the write queue into a standalone class, with one instance owned by `DatabaseService` and one by the entity store, over a minimal store-owned worker, reusing `DatabaseService`'s queue, or a caller-task lock, to keep cancellation safety, the bounded start and the drain with per-file isolation and one implementation, accepting a refactor of the telemetry queue's internals in this PR. Re-ratified 2026-12-01 after the sketch challenge; it replaces the earlier caller-task lock. Also accepted at the ship-time challenge: a `hassette-state.db` write that has started has no time bound and nothing watches it for a stall, so a hung fsync blocks `set()` and entity commits with no store-side log line. `hassette.db`'s heartbeat watches only its own queue; in the default layout both files share a disk, so a whole-disk stall still trips it. No peer surveyed bounds or watches a stalled fsync per job.

### D2: How is the open-time check shared with `AsyncCache`?

**Situation:** #4294 put the refusal logic in `src/hassette/cache/wrapper.py`. `is_corruption()` masks the SQLite extended code down to CORRUPT or NOTADB, and `AsyncCache._check_file()` reads `user_version`, refuses a file above its supported version, then reads one row of its table. `StoreRefusedError` is in `src/hassette/exceptions/storage.py`. The new store needs the same classification and check, with a different table and a different supported version. Shared SQLite helpers already live in `src/hassette/utils/aiosqlite_utils.py` (`connect_daemon`, `close_connection_pair`, `SQLITE_BUSY_TIMEOUT_MS`).

**Deciding factor:** one classifier, so the two owned stores can't disagree on what "corrupt" means.

| | A: Move `is_corruption` and a parameterized `check_file(conn, path, table, supported_version)` into `utils/aiosqlite_utils.py`; both stores call them | B: Copy the check into `integration_store.py` | C: Import `AsyncCache`'s helpers from `cache/wrapper.py` |
|---|---|---|---|
| One definition | Yes | No: two classifiers that can drift | Yes |
| Dependency direction | core and cache both depend on utils, as they do today | None new | core depends on the app cache's module, which the brief calls one client of a shared layer, not the layer |
| Diff to the cache | Moves about 30 lines out of `wrapper.py`; `AsyncCache` calls the shared function | None | Makes `_check_file` reusable or public |
| Duplicate-code gate | Clean | Likely trips the `duplicate-code` check | Clean |
| What peers do | Android and Firefox each keep one classifier for every store they own (prior-art Q1) | — | — |

**Recommendation:** A, because it gives one classifier in the module that already holds the shared SQLite helpers, and `cache/` and `core/` both reach it without depending on each other.
**Pick C instead if** you'd rather not touch #4294's code in this PR.
**Reversibility:** easy
**Ratified:** Chose moving `is_corruption` and a parameterized `check_file` into `utils/aiosqlite_utils.py` over copying or importing from `cache/wrapper.py`, to keep one corruption classifier for both owned stores, accepting a small move of #4294's code. Also accepted at the ship-time challenge: the flow around the shared helpers (connect, check, configure, classify, refuse, close) is still copied in `AsyncCache` and `EntityStore`. Extracting it waits for the third owned store, the overrides table (#3285), which should take the shared flow rather than make a third copy.

### D3: What `synchronous` level does `hassette-state.db` run at?

**Situation:** In WAL mode, `NORMAL` can't corrupt the file, but a power cut or OS crash can roll back the last commits. `FULL` fsyncs the WAL on every commit, so a commit is durable once it returns. An application crash loses nothing at either level. `hassette.db` runs `NORMAL`. #4294 moved `cache.db` from the default `FULL` to an explicit `NORMAL` to match `hassette.db` and most peers (spec 163 sketch challenge, Finding 7).

Entity state differs from the cache in one way. D10 commits a value and then publishes it to HA. Under `NORMAL`, a power cut after the publish can leave HA showing a switch "on" while hassette restores "off" at restart. That is the symptom #4295 cites. A rolled-back sensor value is republished at its next `set()`. A rolled-back switch value is the user's command, and HA won't send it again.

Writes happen on real changes only: an identical `set()` is a no-op (spec 157 D13). That makes switches and declaration commits rare. Numeric sensors (power, temperature, RSSI) change on almost every `set()`, so an instance's live sensors write about as often as the app sets them, and each write rewrites the instance's document (D6).

**Measured (2026-12-01).** The test committed a 10-entity document (2.8 KB) 300 times in WAL mode, twice on each host:

| Host | `FULL` p50 / p99 per commit | `NORMAL` p50 / p99 |
|---|---|---|
| The user's HA OS box (non-rotational SATA SSD, ext4) | 1.25 / 2.3 ms | 0.03 / 0.07 ms |
| jessica-desktop (WSL2 ext4) | 1.45 / 2.1 ms | 0.02 / 0.06 ms |

At `FULL`, ten sensors changing at 1 Hz take about 13 ms of writer time per second, roughly 1%. The write queue would back up only at several hundred changing writes per second. SD-card storage wasn't measured, because no SD-backed host was available, and its fsync latency may be an order of magnitude worse.

**Deciding factor:** whether a committed switch value that HA has already shown can be lost.

| | A: `FULL` | B: `NORMAL`, matching `hassette.db` and `cache.db` |
|---|---|---|
| Committed switch value after a power cut | Kept | Can roll back after HA showed it |
| Cost | One fsync per changed entity write: about 1.3 ms p50 and 2.3 ms p99 on an SSD-backed HA OS host (measured above) | About 0.03 ms per commit |
| Consistency across owned stores | Differs from `cache.db`, which holds app state of similar importance at `NORMAL` | Same as every other hassette file |
| What peers do | HA's recorder uses `FULL` when it commits each event immediately (`commit_interval=0`). HA's `.storage` registries and auth use fsync'd atomic writes. Signal uses `FULL` for message data | HA's recorder uses `NORMAL` when it batches (the default), as do diskcache, Firefox Places, Litestream and the app cache since #4294 |

**Recommendation:** A, because this file exists so that committed values survive, and the D10 commit-then-publish ordering turns a `NORMAL` rollback into a visible HA/hassette disagreement. Peers that commit each write for data they can't lose use `FULL` or fsync, and the measured cost on SSD-backed HA OS is about 1% of the writer at ten 1 Hz sensors.
**Pick B instead if** you'd rather every hassette file make the same durability trade, and accept that a power cut can undo a switch value HA already showed. That is the cache's trade too.
**Reversibility:** easy (one pragma)
**Ratified:** Chose `FULL` over `NORMAL`, so a committed switch value HA has already shown survives a power cut, accepting an fsync per entity write and a different durability trade from `hassette.db` and `cache.db`. Kept after the sketch challenge, over a per-write `FULL`/`NORMAL` split by platform and `NORMAL` with sensor coalescing. The premise that writes are rare is corrected to cover numeric sensors, and the per-commit cost was measured on SSD-backed HA OS. This accepts that SD-card fsync latency is unmeasured. If it proves slow, using `FULL` only for switch and declaration commits is the follow-up. The store's connection runs `FULL` with its own pragma set, never the cache's `WRITE_PRAGMAS` (`src/hassette/cache/_helpers.py`), which sets `NORMAL`, and a test pins `FULL` so a later reuse of the cache's set can't silently undo this.

### D4: Where does a refused `hassette-state.db` land?

**Situation:** `IntegrationService` is a dependency of `AppBootstrapCoordinator` (`.claude/rules/core-startup.md`). If its `on_initialize` raises, the bootstrap wave fails and no app starts, not just the ones that declare entities. The AC wants only entity-declaring instances to go `FAILED`.

An instance commits its declarations once it starts (`Integration._commit_declarations`, `src/hassette/integration/integration.py:550-595`). A commit failure already sends the instance to `FAILED` through the normal app-start failure path. An instance that declares nothing and has nothing stored claims without writing (`integration.py:561`).

**Deciding factor:** only instances that declare entities stop, and the reason is visible.

| | A: The service starts in a refused state: it logs ERROR once, marks itself ready and loads nothing. Each commit raises `StoreRefusedError`, so a declaring instance goes `FAILED` | B: `on_initialize` raises the refusal | C: Open lazily on the first commit, and retry the open on each commit |
|---|---|---|---|
| Who stops | Only instances that declare entities; others run | Every app, because bootstrap never releases | Only declaring instances |
| Signal | One ERROR line at startup, plus each instance's `FAILED` reason naming the file | Startup failure | No startup line; each commit re-opens the file and logs again |
| New state | One field holding the refusal (or none) | None | Open state, plus retry on every commit |
| Matches spec 163 | Yes: per-instance `FAILED` with the file named | No | Partly |
| What peers do | HA: core registries enter recovery mode and integrations whose store fails don't set up; the rest of HA runs. AppDaemon refuses the namespace (`PersistentNamespaceFailed`) | — | — |

**Recommendation:** A, because it is spec 163's per-instance refusal applied to a shared file, with one field of state.
**Pick C instead if** you want a file fixed while hassette runs to be picked up without a restart. #4542's reset action is the planned route for that.
**Reversibility:** easy
**Ratified:** Chose a service that starts in a refused state (ERROR once, ready, commits raise `StoreRefusedError`) over raising from `on_initialize` or a lazy open, so only entity-declaring instances go `FAILED`, accepting that a file fixed while hassette runs needs a restart. Scope widened after the sketch challenge, over routing every open or load failure into a new `unavailable` reason. The startup load of every document (D8) is classified too: a `sqlite3.Error` it raises goes through D2's `is_corruption`, and a corruption code sets the same `corrupt` refused state. Every other open or load error (permissions, I/O, a full disk) propagates as before. This accepts that an ownership or I/O error specific to `hassette-state.db` stops every app.

### D5: What is the stored layout, and how is it versioned?

**Situation:** The persistence brief's option B1 puts one JSON document per instance in `hassette-state.db`, in a table `entities(app_key, instance_name, doc, pruned_at)`. Its `pruned_at` column served the 30-day tombstone, which the 2026-12-01 trim dropped. The brief versions the whole file with `PRAGMA user_version`, a newer file refuses, and declarations are read leniently: unknown fields are ignored, and a new declaration field is not a version bump, because the next commit re-derives it from app code.

Today's row carries these fields: `key`, `platform`, `name`, `default_entity_id`, `initial`, `unit`, `device_class`, `state_class`, `options`, `value`, `attributes`, `entity_category` and `icon`. The value is encoded by `encode_value`, and the attributes are a JSON object (`integration_store.py:67-88`).

**Deciding factor:** the narrowest schema that rarely needs a version bump.

| | A: Table `entities(app_key, instance_name, doc)` with the pair as primary key. `doc` is `{"entities": [record, ...]}`, each record holding today's row fields. `user_version` is 1 and is the only version. Reads ignore unknown fields | B: A, plus a `"version"` key inside each document | C: A, plus a `pruned_at` column kept for a future tombstone |
|---|---|---|---|
| Version bumps | Only when old code would misread or lose data (the brief's rule) | Two version places that must agree | Same as A |
| Refusal check | `user_version` above 1 → `too_new` | Needs a per-document check as well (more refusal paths) | Same as A |
| Unused machinery | None | A per-document version with no reader | A column no code writes |
| What peers do | HA `.storage`: one version per file envelope `{version, minor_version, key, data}`, not per record | — | HA keeps `deleted_entities` tombstones, but the trim dropped ours |

**Recommendation:** A, because one file-level integer is what the brief and HA use, and the trim leaves `pruned_at` with no writer.
**Pick B instead if** you expect documents to be copied between files, where a file-level version wouldn't travel with them.
**Pick C instead if** the tombstone purge is expected soon. It can also be added by a version bump later.
**Reversibility:** hard once released (stored format; changing it needs a version bump and a migration)
**Ratified:** Chose `entities(app_key, instance_name, doc)` with one `{"entities": [...]}` document per instance, `user_version` 1 as the only version and lenient reads, over a per-document version or a kept `pruned_at` column, to keep the owned schema narrow, accepting a version bump and migration if a tombstone returns.

### D6: What does a changed `set()` write?

**Situation:** Today `persist_state` updates one row's `value` and `attributes` (`integration_store.py:225-243`). With one document per instance, a single entity's change has to land inside that instance's document. `IntegrationService` holds every committed entity of the instance in memory (`_entities`), and each job runs to completion on the store's write queue (D1), so memory and the file agree when a job ends.

**Deciding factor:** the simplest write that keeps "committed before published".

| | A: Build the instance's whole document from memory with the one entity's new state, write the row, then update memory | B: Patch the one record in SQL (`json_set` on the array element) | C: Store one row per entity, each holding a JSON record, instead of one document per instance |
|---|---|---|---|
| Code | One serializer, used by both commit and `set()` | Per-record path expressions; the array index has to be looked up | A second shape; the replace-set needs a delete of removed rows again |
| Write size | The whole instance (a handful of entities) | One record | One record |
| Matches the AC | Yes | Yes | No: the AC says one document per instance |
| What peers do | HA `Store` rewrites its whole document on every save | — | — |

**Recommendation:** A, because one serializer covers both writes and an instance's document is small, matching HA's whole-document save.
**Pick B instead if** instances turn out to declare hundreds of entities with frequently changing sensors.
**Reversibility:** easy
**Ratified:** Chose rewriting the instance's whole document from memory over a SQL `json_set` patch or a row per entity, to use one serializer for commit and `set()`, accepting a whole-instance write per changed value.

### D7: What happens when one instance's document doesn't parse at load?

**Situation:** Today each row parses on its own. A row whose declaration doesn't parse is skipped with a WARNING, and the instance's next commit rewrites it as a new entity in its default state (`integration_store.py:115-128`). With a document per instance, the whole document can fail: it isn't JSON, it isn't an object, or it has no `entities` list. That should only happen through a bug or outside editing, since SQLite's commit is atomic. The brief's recovery table says such an instance goes `FAILED` and its row is kept, because recovery code never deletes owned data. A record that fails inside a parseable document keeps today's per-entity fallback (Posture).

**Deciding factor:** never overwrite owned data that a human hasn't chosen to discard.

| | A: Refuse that instance: log ERROR at load naming the file and the `(app_key, instance_name)`, keep the document, and fail its commit with `StoreRefusedError` naming both | B: Log a WARNING, load nothing for the instance, and let its next commit overwrite the document with defaults |
|---|---|---|
| Data kept | Yes, until a human fixes or deletes it | Lost at the next commit |
| New state | A set of refused instance keys beside D4's file-level refusal | None |
| Blast radius | That one instance | That one instance's values |
| Consistency | Same per-instance refusal as D4 and spec 163 | Same as today's per-row skip, scaled up to a whole instance |
| What peers do | AppDaemon refuses a namespace it can't read; HA renames a corrupt store to `.corrupt` and starts empty with a repair issue | Node-RED logs "Invalid JSON" and starts empty |

**Recommendation:** A, because B silently replaces user-commanded switch values with defaults, which the brief's recovery rule forbids, and A reuses D4's refusal.
**Pick B instead if** you consider a whole-document failure impossible enough in practice that a reset is better than a stopped instance.
**Reversibility:** easy
**Ratified:** Chose refusing the one instance (ERROR, document kept, commit raises `StoreRefusedError`) over skipping and overwriting at defaults, so no owned values are discarded without a human choosing it, accepting that the instance stays `FAILED` until the document is fixed or deleted. Also accepted after the sketch challenge: an instance that declares nothing while its stored state is refused claims without reporting the refusal. Its document is kept, and the startup ERROR still names the refusal.

### D8: Which stored documents are loaded at startup?

**Situation:** With the prune gone, the file keeps documents of instances that are no longer in config. The AC, and spec 155 D13's 2026-12-01 amendment, say those values are "not loaded or published" and come back if the instance returns. This ledger reads "not loaded" as not loaded into HA: an absent instance's document may sit in hassette's memory as long as nothing publishes it. Read literally, as not in memory, only option B below fits. An instance can return in two ways: at a restart, or at runtime through a config reload or the file watcher. A commit uses the instance's in-memory committed set as its "previous" state to restore values (`commit_job`, `integration_service.py:180-200`), so an instance whose document isn't in memory starts at defaults. Its commit then overwrites the kept document.

Entities are published per listed instance. `RuntimeQueryService.app_listing` (`src/hassette/core/runtime_query_service.py:352-371`) reads `entities()` for each instance in the app listing, and HA reaches entities only through that listing and `/ws`. Commands are admitted only for an owning, running instance.

**Deciding factor:** a returning instance gets its values back, whichever way it returns.

| | A: Load every document into memory. Unconfigured instances sit there unpublished, because nothing lists them | B: Load only configured instances; read an absent instance's document from the file at its first commit | C: Load only configured instances, with no lazy read |
|---|---|---|---|
| Restart return | Restored | Restored | Restored |
| Runtime return (reload or watcher) | Restored | Restored | Lost: the commit overwrites the kept document with defaults |
| Published while absent | No: listing and command admission are keyed by configured, running instances | No | No |
| Matches the AC's "not loaded" | Only as "not loaded into HA": held in memory unpublished | Literally | Literally |
| New code | None beyond removing the prune | A read path on commit, plus a new harness override | None |
| Memory | All kept documents (small) | Configured only | Configured only |
| What peers do | HA keeps deleted entities in its registry in memory (`deleted_entities`) and restores them on re-add | — | — |

**Recommendation:** A, because it is the only option where both ways of returning restore values with no new code, and an absent instance stays unpublished by the existing listing rules.
**Pick B instead if** stored documents for long-gone instances could grow large enough to matter in memory.
**Reversibility:** easy
**Ratified:** Chose loading every stored document into memory, with absent instances left unpublished by the existing listing and admission rules, over loading configured instances with or without a lazy read, so an instance returning by restart or at runtime gets its values back, accepting memory for documents of instances that left config. Also accepted after the sketch challenge: an instance that returns after any length of absence gets its old values back, with nothing noting their age. The out-of-scope tombstone purge is the fix if that ever matters.

### D9: Where does `hassette-state.db` live, and is the path configurable?

**Situation:** `hassette.db` defaults to `data_dir/hassette.db` and can be moved with `database.path` (`src/hassette/config/models.py:81`, `DatabaseService.resolve_db_path`). App caches live under `data_dir/<cache_key>/cache/` with no path setting.

**Deciding factor:** no setting unless something needs it.

**Recommendation:** `data_dir/hassette-state.db`, with no setting. The add-on and Docker already persist `data_dir`, and the cache has done fine without a path setting.
**Pick a setting instead if** you know of an install that points `database.path` outside `data_dir` (for example, to keep telemetry off an SD card) and wants owned state next to it.
**Reversibility:** easy (adding a setting later is additive)
**Ratified:** Chose `data_dir/hassette-state.db` with no setting over a configurable path, to add no setting nothing needs yet, accepting that an install that moved `hassette.db` keeps owned state in `data_dir`.

### D10: How is the one-time reset announced?

**Situation:** Upgrading drops `integration_entities`, so every declared switch and sensor value resets once, and apps set them again. Rolling back to a release before `031.sql` then fails, because the old code refuses a `hassette.db` that is newer than it (`SchemaVersionError`), which is existing behavior. release-please builds the changelog from the squash-merged PR title, and a `!` title needs exactly one `BREAKING CHANGE:` footer (CLAUDE.md, Changelog).

**Deciding factor:** a user who upgrades learns about the reset before it surprises them.

**Recommendation:** use a `feat!:` PR title with one `BREAKING CHANGE:` footer. The footer names the one-time reset of declared switch and sensor values, the new `hassette-state.db` file, which a user's own backups must now include (Summary, Out of scope, covers how add-on backups treat it until #4297), and that a rollback across this release needs `hassette.db` deleted. #4545 shipped its value-affecting change the same way.
**Pick a plain `feat:` title instead if** you'd rather not mark a breaking release for a one-time value reset with no API change. The reset would then show only in the changelog line's wording.
**Reversibility:** easy until release
**Ratified:** Chose a `feat!:` PR title with one `BREAKING CHANGE:` footer (the reset, the new file for backups, the rollback step) over a plain `feat:`, so upgraders see the reset before it surprises them, accepting a breaking-release marker for a change with no API break. Also accepted after the sketch challenge: `031.sql` drops `integration_entities` on the upgrade boot whether or not `hassette-state.db` opens cleanly, and rolling back across this release requires deleting `hassette.db`, telemetry history included.

## Assumed

- Spec 157 D10's ordering (commit, then memory, then revision bump and publish, all inside one write job) and D9's replace-the-set commit carry over unchanged. Evidence: `IntegrationService.commit_job` and `set_job` (`integration_service.py:180-305`). Only the storage hooks change.
- An app-start commit failure sends the instance to `FAILED` with the exception's message as its reason, through the existing path. Evidence: `Integration._commit_and_settle` re-raises (`integration.py:584-596`). Spec 163 relies on the same path for `StoreRefusedError`.
- `StoreRefusedError` already carries the `"corrupt"` and `"too_new"` reasons, `found` and `supported`, and a `suggestion`. Its wording is cache-specific, and the Summary changes that. Evidence: `src/hassette/exceptions/storage.py:8-67`.
- A missing `hassette-state.db` is a first run: it is created empty at `user_version` 1. Evidence: the persistence brief's "First run vs reset" (`research.md`, Recovery policy).
- `hassette.db`'s next migration number is 031. Evidence: `src/hassette/migrations_sql/030.sql` is the highest, and `DatabaseService.get_expected_head_version` scans the directory.
- The harness keeps entity state in memory only. `HarnessIntegrationService` overrides the storage hooks and writes nothing (`src/hassette/testing/_harness_resources.py:93-120`), so the harness never opens `hassette-state.db`.
- `IntegrationPlatform` is the vocabulary a stored record's `platform` must parse into. Today `030.sql`'s CHECK constraint and `tests/unit/core/test_wire_check_parity.py` pin it against the wire vocabulary. With the table gone, that parity is held only by the enum.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `IntegrationService.depends_on` is now empty: it no longer touches `hassette.db`, so waiting on `DatabaseService` would order startup for nothing.
- The store's `WriteQueue` uses `DatabaseConfig.write_queue_max` and `write_submit_timeout_seconds`, the same settings as `hassette.db`'s queue: a separate pair of settings would be a knob nothing needs (D9's "no setting unless something needs it").
- A stored record keeps its value as `encode_value`'s text inside the JSON document, so `decode_value` and the timestamp/date handling stay the one codec.
- The startup-load hook is named `open_store()`: it creates and opens the store as well as loading, and the harness overrides it to do neither.
- `WriteQueue` log lines for `enqueue()` still say "DB write": only `DatabaseService` enqueues, and every queue line is logged through its owner's logger, which names the owner. The `TimeoutError`s `submit()` raises reach app code without that logger, so they name the queue's `label` instead.
- `open()` reads every document before its first write (journal mode, table, `user_version`), so a file the full load refuses is left byte-for-byte as it was.
- `close_connection_pair()` takes any number of connection attributes, so the store closes its one connection through the same cancellation-safe path as the cache and `DatabaseService`.

## Addendum

**2026-12-02, PR #4549 review.** CodeRabbit's review found two more gaps in the refuse-in-place startup open, so the open was restructured rather than patched again:
- The file check and the read of every document run on their own read-only connection (`mode=ro`), closed before the writable connection opens. A writable connection changed a refused WAL file even with no write of its own: SQLite checkpoints pending WAL frames into the main file when the last writable connection closes. This replaces the Build note's "reads every document before its first write" ordering rule.
- A document that `json.loads` can't decode for either reason (malformed, or nested past Python 3.11's recursion limit, which raises `RecursionError`) refuses only its instance, per D7.
- `WriteQueue.submit()` rejects a job whose `put()` landed on a queue a teardown detached once no worker is left to run it, and a timed-out shutdown drain logs an ERROR naming the queue and the abandoned count. These cover `hassette.db`'s queue too. The drain timeout isn't reported as `INCOMPLETE`: by then the worker is cancelled, and `INCOMPLETE` means work may still be running.
- `AsyncCache` still validates on its writable connection; moving it onto the same read-only check belongs to #3285's shared-flow extraction (D2).
