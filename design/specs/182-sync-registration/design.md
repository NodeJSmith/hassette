# Design: Synchronous registration

**Date:** 2026-12-20
**Status:** built
**Mode:** sketch
**Issues:** #4909
**Prior art:** design/research/2026-12-20-sync-registration/research.md

## Summary

Bus, Scheduler and Integration registration (34 public methods, listed in the research brief's "The guarded surface") are plain `def`s that return a coroutine wrapped in `RegistrationHandle` (`src/hassette/utils/await_guard.py`). They have to be awaited because the telemetry row upsert (`CommandExecutor.register_listener` / `register_job`, `src/hassette/core/command_executor.py:543-564`) runs before they return. A forgotten `await` silently drops the registration. The forgotten-await guard catches that, and it also guards the 7 Home Assistant write methods on `Api`. The await window inside registration has also produced a recurring race-bug class: #2829, #4214, #4804, the routing-gap ERROR, Integration's `_phase` re-check, and EntityTime's re-read.

This change makes those methods synchronous. Each returns its `Subscription` / `Job` / integration handle with `db_id` set before return (D1; the one exception is a write with no queue, D6). Each puts its row's writes on the `hassette.db` `WriteQueue` in call order through a path that never drops (D2, D3). The 7 `Api` write methods stay awaited as plain `async def`, and the forgotten-await guard is deleted (D5). `wait_for` stays `async`. The execution-mode guard's release path becomes synchronous (D9), and replace uses its caller-sparing variant (D7).

Where each new piece lives:
- **Id state (D12):** one `RegistrationIds` object, owned by `CommandExecutor`, holding D1's map and counters and D8's seen-id set. `CommandExecutor` already owns the registration writes and the repository and is ready before any registration (see Assumed). It loads the object at startup and runs D6's no-queue check at the allocation step.
- **The never-drop, ordered write path (D2):** `WriteQueue` (`src/hassette/core/database_write_queue.py`), the single owner of write ordering for one DB file.
- **The missing-row counter (D8):** a new `PipelineCounter` member (`src/hassette/core/pipeline_counters.py`). The seen-id set it pairs with is on `RegistrationIds` (D12), passed to the drop path as one dependency.
- **The `released` flag (D9):** `ExecutionModeGuard` (`src/hassette/execution_mode.py`).
- **Calling registration on the loop from a thread (D11):** a callable-taking sibling of `TaskBucket.run_sync` (`src/hassette/task_bucket/task_bucket.py:272-311`), HA's `run_callback_threadsafe` shape. The sync facades (`bus/sync.py`, `scheduler/sync.py`, integration's facade) and their codegen (`codegen/src/hassette_codegen/sync_facade/`) switch to it.
- **The write-queue drain helper for tests (D10):** `tests/support`, for this repo's real-database tests only.
- **The harness double:** `HarnessCommandExecutor` (`src/hassette/testing/_harness_resources.py:198-255`). Its `register_listener` / `register_job` become synchronous mocks whose ids come from the double's own unloaded `RegistrationIds` (same key, same id), and their annotations change from `AsyncMock`. Harness tests never see D6's queue check, because `HarnessDatabaseService` runs no writes.
- **Structural types:** `hassette.types` Protocols covering methods that become synchronous change with them (`SchedulerServiceProtocol.add_job`, `remove_job`, `mark_job_removed`, `types.py:209-263`). `remove_job` loses its `detach_self` parameter. Replace instead goes through a dedicated synchronous `SchedulerService.remove_for_replace(job)`, with a matching Protocol entry. It drops the old job from the heap, `_jobs_by_id` and `_jobs_by_name`, calls `guard.release_keeping_caller()`, resolves `pending_done` per D9, and writes no `removed_at` (D4, D7, D9). D10's Pyright gate catches stragglers.
- **The `await` codemod:** a committed script under `tools/`, run over `src/`, `tests/`, `docs/` and `examples/` in this change, and later over hautomate in its own repo. The migration-guide entry tells users how to run it on their own apps (`uv run` on the script from a hassette checkout, or the raw file at the release tag), then run Pyright to catch what it misses (D10). It isn't a CLI subcommand, so a one-release migration doesn't become permanent surface.

**Docs** ship in this change:
- every docs page and snippet showing `await` on a registration (codemod);
- the method docstrings ("Must be awaited" and the "valid immediately" `db_id` notes);
- a migration-guide entry;
- the forgotten-await sections in `troubleshooting.md`, `migration/async-basics.md` and the configuration page, replaced by D5's service-call note;
- `.claude/rules/bus-internals.md` "Registration is synchronous with the DB".

**Frontend:** none. Ids, wire models and views are unchanged (D1).

Out of scope: the telemetry schema, Api I/O semantics, `wait_for`, and #1331's `make_app` (see Assumed).

## Posture

- **Failure handling:** loud and simple, with no retries and no degradation machinery. D6 and D2's boundaries record the deliberate exceptions.
- **Compatibility:** break freely. Every `await <bus|scheduler|integration>.<registration>(...)` becomes a plain call, with no shim and no deprecation path. An extra `await` fails loudly (see Assumed). The change still gets a `BREAKING CHANGE` footer and a migration-guide entry, per CLAUDE.md.
- **Scope:**
  - All the registration methods in one change, including the sync facades and their codegen.
  - The guard release path (D9).
  - Deleting the await-window rollback code: phantom-key cleanup and the routing-gap ERROR in `Bus._resolve_and_register`, the `_add_job` rollback, Integration's `_phase` re-check and `_reserved` set, EntityTime's re-read, the job queue's `FairAsyncRLock` (its `enqueue_job`, `remove_job` and `get_all` become sync), and `Listener.cancel`'s spawned `release_guard()` plus `release_and_drain`, which fold into D9's synchronous release methods (`listeners.py:348-354`, `invoker.py:277-288`).
  - With the rollback gone, each sync registration body validates and builds everything that can raise first: the registration record, trigger and predicate descriptions (user-extensible `trigger_detail()`, `trigger_label()`, `summarize()`), and the natural key. It mutates in-memory state only after that, so a raise leaves nothing reserved and the name can be registered again. A test forces a custom trigger's `trigger_detail()` to raise and then registers the same name successfully.
  - Anything outside registration and guard release is out.
- **Rollout:** ships outright in one PR. In-repo call sites change through the committed codemod. hautomate is migrated with the same codemod in its own repo after the release.
- **Hardening:** project defaults. The write path is observable through `PipelineCounters` (one new member, D8) and the telemetry status endpoint. No new metrics surface, and no perf work beyond the stated `submit()` budget (D2).
- **Altitude:** build. One session builds it from this ledger. The bulk is mechanical through the codemod.

## Decisions

### D1: How does registration know its row id before it returns?

**Situation:** The id comes from `INSERT ... ON CONFLICT(<natural key>) DO UPDATE ... RETURNING id` (`src/hassette/core/telemetry/repository.py:92-151`, listeners keyed `(app_key, instance_name, name, topic)`, jobs `(app_key, instance_name, job_name)` at `:198`). The upsert preserves the row id across restarts, which keeps execution history attached. A synchronous call can't wait for `RETURNING id`, so the id has to be known in-process.
- `_wait_for_futures` (`bus.py:153`), `SchedulerService._jobs_by_id`, `get_job_db_ids` / reconciliation (`app_lifecycle_registrations.py:28-48`), the web `live_by_db_id` (`web/utils.py:44`) and execution records all key on it.
- The docs promise it's valid on return (`docs/pages/core-concepts/bus/methods.md:410`, `scheduler/management.md:209`).

Both tables are `AUTOINCREMENT` (`migrations_sql/001.sql:25, 54`), so SQLite never reuses a deleted row's id, and any in-process allocator must keep that guarantee. Otherwise a stale `/listener/:id` link would show a different listener.

**Deciding factor:** keep today's stored ids and the UI's URLs unchanged, without a migration.

**Options:**
- **A:** `CommandExecutor.on_initialize` loads `(id, natural key)` for `listeners` and `scheduled_jobs`, and seeds a per-table counter from `max(MAX(id), sqlite_sequence.seq)`. Explicit-id inserts keep `sqlite_sequence` current. Registration looks up the natural key, or allocates the next id and records it, and the upsert writes that explicit id. Runtime deletes (retention, reconcile's stale-job delete, once-listener cleanup: `database_retention.py:345, 365`, `reconcile_sql.py:75-100`, `session_manager.py:268`) don't prune the map. A re-registration of a deleted key reinserts its old id for the *same* key, and every delete path detaches or removes the rows pointing at it (`ON DELETE SET NULL` or cascade), so no history reattaches and no id reaches a different key. The map is keyed on the *stored* natural key, normalized the way the insert params normalize it (`stored_instance_name`, `name or ""` in `telemetry/insert_params.py`), never on the bus's in-memory `_listener_natural_key`. Otherwise a framework listener would miss on every restart, and its explicit-id upsert would silently keep the existing row's id, leaving `db_id` pointing at no row. A test pins that a framework listener registered after a restart gets the id of its existing row.
- **B:** derive the id from the natural key (a 53-bit hash, so `/listener/:id` stays exact in JavaScript). A migration rewrites existing ids and the foreign keys that point at them. No map, no counter.
- **C:** stop exposing `db_id` on the loop side. Key `_wait_for_futures`, `_jobs_by_id` and reconciliation by natural key. Execution records carry the natural key, and the write-queue worker resolves `listener_id` / `job_id` at insert.

| | A | B | C |
|---|---|---|---|
| Schema, wire or frontend change | None | Migration rewriting PKs and FKs | No schema change; `db_id` leaves the public objects, and web/UI lookups change |
| In-process state to keep in step with the table | Map plus counter (safe only because this process is the only writer) | None | Key-to-id cache inside the writer |
| Failure if the assumption breaks | A second writer (none exists) could cause a PK conflict | A hash collision (about n²/2⁵⁴) overwrites another key's row | None new |
| Blast radius | `CommandExecutor` plus the upsert | Migration plus repository | Every `db_id` consumer |
| Ids stable across restarts | Yes, via the map | Yes, by construction | Yes (writer upsert) |
| What peers do | HA entity registry: all in memory, loaded at startup, `id = random_uuid_hex()` made in-process in a sync `@callback`, debounced snapshot save (`helpers/entity_registry.py:286, 1624`; `helpers/registry.py:84-89`). AppDaemon: `uuid4` | None | HA recorder: loop code keys by `entity_id`; the writer thread resolves `metadata_id` through a cache plus pending inserts (`recorder/table_managers/states_meta.py`) |

**Recommendation:** A, because it changes nothing stored or served, and its one piece of state rests on an invariant the project already relies on (one writer per DB file, `.claude/rules/core-services.md`).
**Pick B instead if** you'd rather pay a one-time migration than carry a map that duplicates the table, or a second writer to `hassette.db` (for example an offline repair CLI, #2775) is coming soon. **Pick C instead if** the "DB as Source of Truth" work wants the loop free of DB ids anyway. It's the cleaner end state, but a project of its own.
**Reversibility:** easy for A, since nothing persisted changes. Hard for B (a migration).
**Ratified:** Chose A (preload map plus counter seeded from `max(MAX(id), sqlite_sequence.seq)`, keyed on the stored natural key, held in D12's `RegistrationIds`) over a key-derived id or hiding `db_id` behind the writer, to keep stored ids, wire and UI unchanged with HA's entity-registry shape, accepting an in-memory map that relies on the single-writer invariant.

### D2: What does the never-drop, ordered write path look like?

**Situation:** `WriteQueue.enqueue()` drops a write when the queue is full or any `submit()` is waiting (`database_write_queue.py:256-297`), and both happen during startup bursts. A dropped registration row loses every execution of that listener: the foreign key fails, then the `listener_id`/`job_id` CHECK fails, and the row is dropped (`insert_params.py:206-250`). The 2026-12-20 spike (`design/research/2026-12-20-sync-registration/spike_lane.py`) showed two shapes that hold no-drop and per-key ordering under a saturated queue:
- a separate unbounded lane that the worker drains before the bounded queue;
- the same FIFO, with writes admitted past `maxsize`.

The lane lets a registration jump ahead of earlier awaited writes. Post-ready reconciliation `submit()`s the set of live ids and retires every other row (`CommandExecutor.reconcile_registrations`, `command_executor.py:639-668`). If a registration made after that reconcile was queued jumps ahead of it, the new row is written first and then retired.

Today's `submit()` also waits for capacity *before* joining the FIFO (`database_write_queue.py`, `await queue.put(...)`). So a registration issued while a `submit()` waits would land first even in one FIFO. That's the same reconcile race, and an awaited `mark_job_status` for a replaced job could land after the replacement's upsert in the same way.

Boundaries of "never drop":
- It holds while the queue is up. `close()` abandons whatever is still queued when the shutdown drain times out (`database_write_queue.py:109-155`), as it does for today's spawned writes. A removed listener or job can then read as live until its app next reconciles.
- Admission past capacity has no bound, so a registration storm from buggy app code grows the queue alongside the listeners it creates.
- Awaited writes still wait for the worker to *start* them, within `write_submit_timeout_seconds` (60 s by default, `config/models.py:153`). A burst of N writes at per-write cost c queued ahead of an awaited write has to keep N·c under that budget. Otherwise execution batches go to `retry_or_drop` (`execution_pipeline.py:304-310`) and a reconcile is withdrawn.

**Deciding factor:** writes land in exactly the order the code issued them.

**Options:**
- **A:** one FIFO. Registration-row writes and awaited `submit()` writes join it at the call, past `maxsize`, and are never dropped. `maxsize` bounds only fire-and-forget `enqueue()`, which still drops when full. While the queue sits above `maxsize` during a burst, that includes DB log writes, as a full queue does today. `enqueue()`'s "yield to a waiting `submit()`" rule (#3281) has nothing left to yield to and goes. The change is to the `WriteQueue` class, so it applies to the integration entity store's `hassette-state.db` queue too (`integration_store.py:136, 165`). Every write there is an awaited `submit()`, so each caller holds one item, and its `write_queue_max` no longer bounds anything.
- **B:** a separate lane drained before the bounded queue. `submit()` keeps its capacity wait.

| | A | B |
|---|---|---|
| Order relative to earlier `submit()`s (reconcile, `mark_job_status`) | Preserved | Registration jumps ahead, so the reconcile race is possible |
| Registration before its own executions | Yes (FIFO) | Yes (drained first) |
| Starves `submit()` | For the length of a burst, bounded by the stated budget | For the length of the lane drain (8 s on a 7k burst in the spike's first shape) |
| Spike result | 8334/8334, 0 order violations | 8334/8334, 0 order violations |
| Code | The queue needs over-capacity admission (asyncio.Queue has none: an owned deque or a capacity check of its own) | Deque plus wake marker, about 30 lines |
| What peers do | No peer persists registrations | No peer persists registrations |

**Recommendation:** A, because global FIFO is the ordering every other write in the file already relies on, and B's reconcile race is exactly the reordering class this change exists to remove. Tests pin:
- a registration issued while a `submit()` is pending lands after it;
- a spike-scale burst (about 8k registration writes) ahead of awaited writes withdraws none of them.

**Pick B instead if** a single over-capacity FIFO turns out to need private asyncio internals or a queue rewrite out of proportion to the change, and reconcile can be shown to always run before an app's registrations.
**Reversibility:** easy (internal to `WriteQueue`)
**Ratified:** Chose one FIFO that admits registration-row and awaited `submit()` writes at the call past `maxsize` over a priority lane, to keep every write in the order the code issued it, accepting an owned over-capacity admission in `WriteQueue` and the three boundaries listed in the Situation.

### D3: Do cancel and remove writes go through the same path, synchronously?

**Situation:** Removal is already synchronous, but its `removed_at` write is *spawned*: `Bus._spawn_mark_cancelled` (`bus.py:422`) is called from `remove_listener` and `Subscription.cancel`, and scheduler removal does the same through `mark_job_removed`. Under sync registration, a spawned cancel followed by a synchronous re-register of the same natural key can land after the new upsert, which puts `removed_at` on the live row (the #4804 shape).

**Deciding factor:** a row's state matches the last call the code made.

**Options:**
- **A:** every write the sync paths make to a `listeners` / `scheduled_jobs` row (upsert, `removed_at`) is placed on D2's FIFO synchronously, at the call.
- **B:** placed synchronously, but through the droppable `enqueue()`.
- **C:** leave the cancel writes spawned.

| | A | B | C |
|---|---|---|---|
| Ordering against a re-register | Guaranteed | Guaranteed when not dropped | Not guaranteed (#4804 returns) |
| A dropped write leaves | Nothing | A "live" ghost row until the next reconcile | Nothing |
| Code | Removes the spawn | Removes the spawn | None |
| What peers do | No peer persists registrations | Same | Same |

**Recommendation:** A, because B only trades the ordering bug for a ghost-row bug, and C keeps it. A test pins that `cancel()` followed immediately by a same-name re-register leaves the row live.
**Pick B instead if** cancel storms (mass removal at app stop) prove large enough that never dropping them starves `submit()` measurably.
**Reversibility:** easy
**Ratified:** Chose putting every sync-path row write (upsert and `removed_at`) on the never-drop FIFO at the call over droppable or spawned cancels, so a row's state always matches the last call, accepting that a mass removal can briefly hold `submit()` callers behind it.

### D4: On replace, write the old row's `removed_at` first, or skip it?

**Situation:** `if_exists="replace"` replaces the listener or job with the *same* natural key (bus: `_listener_natural_key`, `bus.py:388-398`; scheduler: `job_name`). So the replacement's upsert hits the same row and sets `removed_at = NULL` (`repository.py:147`). Today the old row's `removed_at` write is awaited first (`bus.py:366-367`; `SchedulerService.remove_job`) and then overwritten immediately.

**Deciding factor:** fewest writes with the same end state.

**Recommendation:** skip it. The replace path updates in-memory state and puts one upsert on the queue. The end state is identical, and the ordering question disappears.
**Pick "write it first" instead if** something reads the transient `removed_at` (lifecycle history or a "replaced at" display). The build checks for any reader of `removed_at` other than the live/removed filter before skipping it.
**Reversibility:** easy
**Ratified:** Chose skipping the replaced row's `removed_at` write over writing it first, so replace is one upsert with the same end state, accepting no removal record for a replacement (none is read today; the build verifies that).

### D5: What happens to the forgotten-await guard on the 7 Api write methods?

**Situation:** After this change, the guard would cover only `call_service`, `fire_event`, `set_state` and their delegates `turn_on`, `turn_off`, `toggle` and `notify` (3 `guard_await` sites in `api/service_calls.py` and `api/entity_data.py`). These are real calls to HA and stay awaited. The guard costs:
- `await_guard.py` (about 200 lines);
- `forgotten_await_behavior` on `HassetteConfig` (`config.py:273`) and `AppConfig` (`app_config.py:84`);
- an exception class;
- `test_forgotten_await_completeness.py`, the coroutine-conversion tests and the pyright probe;
- several docs sections;
- the reason #1331 needs `markcoroutinefunction`, because autospec sees a plain `def`.

HA's `hass.services.async_call` is a plain `async def`, and HA relies on Python's own "coroutine was never awaited" `RuntimeWarning` and the type checker. That warning fires at garbage collection, names the coroutine, is deduplicated per location, and isn't attributed to the calling app (`logging_.py` routes it to `py.warnings`). Hassette's own test suite already turns warnings into errors (`pyproject.toml` `filterwarnings`).

**Deciding factor:** no machinery peers don't carry, unless the problem is frequent.

**Options:**
- **A:** make the 7 methods plain `async def` and delete the guard, its config fields, its exception, its tests and probe. The migration guide and troubleshooting page say what a forgotten await on a service call looks like now (the `py.warnings` `RuntimeWarning`), and recommend Pyright.
- **B:** keep the guard for the 7, renamed to fit (it no longer guards registrations), with the setting kept.

| | A | B |
|---|---|---|
| A forgotten await on a service call | `RuntimeWarning` at GC naming the coroutine, plus Pyright `reportUnusedCoroutine` | App-attributed Hassette warning or raise at the call, configurable |
| Code and config removed | Guard, 2 config fields, exception, completeness test, probe | Registration-only parts |
| #1331 doubles | Autospec makes `AsyncMock`s natively; no marks needed | Marks still needed for 7 methods |
| How often it bites | Each bare `self.api.<write>(...)` in an app that doesn't run Pyright | Same, caught at the call |
| What peers do | HA: plain `async def`; NetDaemon: Task-returning | No peer guards |

**Recommendation:** A, because peers ship without a guard, Python and Pyright already flag this case, and it deletes the last reason for #1331's marks.
**Pick B instead if** you've seen forgotten awaits on service calls in hautomate that Pyright didn't catch, since that's what the guard's configurable raise would earn.
**Reversibility:** easy (the guard is in git history)
**Ratified:** Chose plain `async def` for the 7 Api write methods and deleting the guard over keeping a renamed guard, to carry only machinery peers carry, accepting that a forgotten await is caught by Python's GC-time `RuntimeWarning` and Pyright rather than an app-attributed Hassette raise, with the docs describing the new symptom.

### D6: Where does a failed or queueless registration-row write surface?

**Situation:** Today the awaited upsert means a DB write failure raises from the registration call and fails app startup (spec 068, `design/specs/068-database-redesign/design.md:531`, a deliberate choice). Spec 060 (FR#5) had stated the opposite principle: "persistence failure does not prevent event delivery". Under sync registration, two cases need a rule:
- **The write fails on the worker.** An unawaited queued write that raises goes to `hassette.report_failure` (`database_write_queue.py:333-338`), which logs one ERROR with a traceback and feeds the failure sink. The id was allocated, so the listener keeps its `db_id`, and reconcile and the web count it live. Its executions fail the foreign key (D8).
- **There's no queue to write to.** `WriteQueue` raises `WriteQueueUnavailableError` before `start()` and after teardown detaches it. A registration can arrive then, for example a `run_in` re-arm while DatabaseService is tearing down. No service restarts in-process (`resources/service.py:48-52`), so nothing would ever flush a buffered write.

**Deciding factor:** automations keep running, and the failure is still loud.

**Options:**
- **A:** registration stands in both cases.
  - **Failed write:** reported through `report_failure` with a note naming the listener or job and its app. The registration stays rowless, with its executions unrecorded, until the next restart re-registers it, and no confirmation state tracks that. Each failed write gets its own report, so a database that rejects every write produces one traceback per registration at startup. The volume is finite, because registrations don't recur, and the DatabaseService health path reports the cause.
  - **No queue:** `CommandExecutor` checks queue availability *before* allocating an id. The counter doesn't advance, `db_id` stays `None`, and `report_failure` reports once that the row write had no queue. Consumers already skip a `None` `db_id` (`app_lifecycle_registrations.py:28-48`, `web/utils.py:44`). `Bus._wait_for_futures` is re-keyed from `db_id` to the listener object at every access (`bus.py:152-153, 1770-1774, 1795`), and `wait_for`'s `db_id is None` raise and the `db_id is not None` guard on cancelling a pending wait (`bus.py:201`) go. `wait_for` then never depends on the telemetry row. The same rule covers D3's writes: a cancel or removal with no queue still takes effect in memory, skips the `removed_at` write, and reports once through `report_failure`, so `cancel()` never raises for a missing queue.
- **B:** as A, plus the app's post-initialize reconcile (an awaited `submit()` that FIFO places after the app's registration writes) fails the app if any of its registration writes failed.
- **C:** raise `WriteQueueUnavailableError` from the registration call when there's no queue, before any in-memory change. Failed writes are handled as in A.

| | A | B | C |
|---|---|---|---|
| Automations keep running on a write failure | Yes | No, the app fails | Yes |
| Teardown-time registration | Stands, reported once | Stands, reported once | Raises in the teardown handler |
| Signal | ERROR with traceback, plus the failure sink | The same, plus a failed app | Exception at the call |
| New mechanism | None | A per-app failed-write record checked at reconcile | None |
| Registrations made after startup | Reported | Reported only; there's no later checkpoint | Reported |
| What peers do | No peer persists, so none fail | — | — |

**Recommendation:** A, because a telemetry row failing is a database problem that the DatabaseService health path and `report_failure` already make loud. B adds a checkpoint that covers only startup registrations, and C breaks teardown handlers over a row nobody will read. Tests pin both cases: a failed write leaves the listener routed and reported once, and a no-queue registration leaves `db_id` `None`, doesn't advance the counter, and reports once. A `wait_for` armed with no queue still resolves on its event, and removing its listener still cancels the wait.
**Pick B instead if** "DB as Source of Truth" (#2695) means an app must not run without its rows. **Pick C instead if** you'd rather a teardown-time registration fail loudly at the call site than run with no row.
**Reversibility:** easy
**Ratified:** Chose letting registration stand in both cases (a failed write reported once through `report_failure`, and a queueless write leaving `db_id` `None` with no id allocated, reported once, with cancel and remove writes following the same no-queue rule) over failing the app at reconcile or raising at the call, so automations keep running while the failure stays loud, accepting the reversal of spec 068's fail-startup-on-DB-error choice and a rowless registration until the next restart. `wait_for` is re-keyed on the listener object so it works without a row.

### D7: On scheduler replace, what happens to the old job's in-flight run?

**Situation:** Today `Scheduler._add_job` awaits `SchedulerService.remove_job(existing, detach_self=True)` (`scheduler.py:294`, `scheduler_service.py:369`). That awaits the old run settling before the replacement registers, and `detach_self` keeps a job that replaces itself from its own callback from being cancelled (#2650). `ExecutionModeGuard.release()` cancels the tracked task unless it detaches it (`execution_mode.py:254-281`), so a replaced run is cancelled, not allowed to finish. A synchronous replace can't await the settle. Under D9, `release()` is synchronous and nobody waits.

**Deciding factor:** keep replace synchronous without cancelling self-replacing jobs.

**Options:**
- **A:** replace calls D9's `release_keeping_caller()` directly. Any other old run is cancelled at the call but not awaited, so its cancellation unwinding (`finally` blocks after the `CancelledError`) can overlap the replacement's first run. That only happens when the replacement fires almost immediately. A self-replacing callback keeps running.
- **B:** gate the replacement's first dispatch on the old run settling.

| | A | B |
|---|---|---|
| Self-replacing job survives | Yes | Yes |
| Replace stays fully synchronous | Yes | Dispatch waits on a future |
| New mechanism | None (uses D9) | A dispatch gate |
| Overlap with the replacement's first run | A cancelled run's unwinding (short), or a self-replacing run (as today) | None |
| Matches bus listener replace | Yes | No |
| What peers do | unknown | unknown |

**Recommendation:** A, because cancellation unwinding is short and overlap needs an immediate replacement plus slow cleanup. Tests pin:
- a job re-arming itself with `if_exists="replace"` from its own callback keeps running;
- a replaced job's in-flight run is cancelled.

**Pick B instead if** some jobs' cleanup must finish before the same job runs again, for example a job holding a device or file across an `await` in `finally`.
**Reversibility:** easy
**Ratified:** Chose having replace call D9's synchronous `release_keeping_caller()` over gating the replacement's first dispatch, to keep replace synchronous without cancelling self-replacing jobs, accepting that a replaced run's cancellation unwinding, or a self-replacing run, can overlap the replacement's first run.

### D8: How loud are executions of a listener or job whose row is missing?

**Situation:** Under D6 a listener whose row write failed stays routed. Each execution record it produces fails the FK. Today `try_insert_execution_row` (`src/hassette/core/telemetry/insert_params.py:206-250`, called from `repository.py:586`) logs a WARNING, nulls the FK and retries, then fails the `listener_id`/`job_id` CHECK and logs an ERROR, per record. A busy listener, such as a sensor that changes every few seconds, turns one registration failure into a log storm.

**Deciding factor:** one clear signal per failure, without new machinery.

**Options:**
- **A:** keep today's WARNING plus ERROR per dropped execution.
- **B:** mark the id unconfirmed on failure and drop its records quietly with a count. This needs a confirmed flag, which D6 declined.
- **C:** log the first missing-row drop per listener or job id at ERROR, and count the rest under a new `PipelineCounter` member of kind `LOSS`. The seen-id set lives on `RegistrationIds` (D12), is passed to the drop path, and is never pruned. It's bounded by the ids whose row was missing when an execution was dropped, over the process lifetime, so it grows only when row writes fail.

| | A | B | C |
|---|---|---|---|
| Log volume on a failed row | Two lines per execution | One plus a counter | One plus a counter |
| New state | None | Confirmed flag | Seen-id set on `RegistrationIds`, plus one counter member |
| Signal stays loud | Yes | Yes | Yes |
| What peers do | No peer persists registrations | Same | Same |

**Recommendation:** C, because it keeps the loud first signal and bounds the storm without confirmation state. A test pins that N executions of a rowless listener produce one ERROR and a counter of N−1.
**Pick A instead if** a broken DB should stay noisy at full volume. **Pick B instead if** a confirmed flag exists for another reason.
**Reversibility:** easy
**Ratified:** Chose logging the first missing-row execution drop per id at ERROR and counting the rest under a new `PipelineCounter` member over a log pair per execution or a confirmed-flag quiet drop, to keep one loud signal per failure without a storm, accepting a seen-id set on `RegistrationIds` (D12).

### D9: Does `ExecutionModeGuard.release()` stay async?

**Situation:** `release()` is `async` only because it takes the guard's `asyncio.Lock` and awaits the cancelled task settling (`execution_mode.py:254-281`). Its callers go through `release_and_drain` (`execution_mode.py:423-436`): scheduler removal and replace (`scheduler_service.py:335`), scheduler shutdown's `_remove_jobs` (`:477`), and bus listener cancel (`bus/invoker.py:288`).
- **The settle-wait caused #2650:** a job replacing itself from its own callback deadlocked waiting on itself. `detach_self` was added to avoid that.
- **`release_and_drain` also resolves `pending_done`.** These are the completion futures that parked dispatch tasks wait on (`execution_mode.py:340-356`; `bus/invoker.py:280-288`, so the bus's `DispatchTracker` settles). It resolves them after the released run is done: after the gather, or from a detached task's done-callback, so completion is never reported while the run is still unwinding.
- **Every invocation task is spawned into its owner's `TaskBucket`** (`scheduler_dispatch.py:426, 433`; `bus/invoker.py:234, 242`). The owner's task-cancel stage, right after its shutdown hooks, already cancels until the bucket is empty within the shutdown deadline (`.claude/rules/resource-lifecycle.md`).
- **Restart mode (`run_restart`) holds the lock across its own await of the old run,** then starts the new run (`execution_mode.py:162-194`). That wait is needed. The documented restart pattern (`docs/pages/core-concepts/scheduler/execution-modes.md`) awaits an HA call in `finally`, and it must finish before the next run starts. HA's restart mode waits too (`helpers/script.py:2336-2344`). pyscript's `task.unique` doesn't.

**Deciding factor:** remove `async` where no caller needs the wait, with one owner for settling tasks.

**Options:**
- **A:** synchronous `release()` that returns the task it cancelled. Shutdown's `_remove_jobs` gathers the returned tasks; replace and cancel don't wait.
- **B:** synchronous release, as two named methods replacing the `detach_self` flag. `release()` always cancels the tracked task, including when it's the caller: bus listener cancel, scheduler removal and shutdown, so a handler that cancels its own subscription stops. `release_keeping_caller()` leaves the tracked task running when it's the calling invocation (`CURRENT_INVOCATION`), and is used only by scheduler replace (D7) so a self-replacing job survives. Both clear pending and mark the guard `released`. It resolves `pending_done` from the released task's done-callback, or at once when no task is running. Nobody awaits: the owning `TaskBucket`'s task-cancel stage settles the tasks. `run_restart` (after its await) and the queued drain check `released` before starting a run. The guard's `asyncio.Lock` stays on `run()`, so restart mode stays serialized: one live run per guard, and the old run's cleanup finishes before the next starts. Neither release method takes it.
- **C:** keep `release()` async, and spawn replace's drain with `detach_self=True`.

| | A | B | C |
|---|---|---|---|
| Owners of "wait for runs to end" | Two (the release caller plus the bucket) | One (the bucket stage) | Two |
| Release API | Sync, returns the task | Sync `release()` / `release_keeping_caller()`; no `detach_self` flag | Async with `detach_self` |
| Shutdown wait bounded by the deadline | The gather is unbounded | Yes | Unbounded |
| Gather-on-self deadlock and spawned drain | Gone | Gone | Kept |
| Restart mode's lock on `run()` | Kept | Kept | Kept |
| `pending_done` resolved after the run ends | Yes | Yes (done-callback) | Yes |
| New state | `released` flag | `released` flag | None |
| What peers do | HA: listener removal and cancel callables are sync | Same | — |

**Recommendation:** B, because the bucket stage already owns settling tasks at shutdown, and nothing after a release needs the run settled. The `removed_at` write goes on the FIFO at the call (D3). Tests pin:
- no dispatch task stays parked after a release, and the bus's `DispatchTracker` settles;
- a restart-mode guard released during its own await starts no new run;
- two restart triggers arriving during one unwind leave exactly one live run;
- a bus handler that cancels its own subscription is stopped.

**Pick A instead if** the build finds a step after a release that must see the run fully settled. **Pick C instead if** restart mode needs more than a `released` check, so the change stops being local.
**Reversibility:** easy (internal to `execution_mode.py` and its callers)
**Ratified:** Chose a synchronous `release()` that nobody awaits, with tasks settled by the owning `TaskBucket`'s task-cancel stage and `pending_done` resolved from the released task's done-callback, over returning the cancelled task for shutdown to gather or keeping it async, to give "wait for runs to end" one owner and remove the gather-on-self deadlock, accepting a `released` flag that restart mode and the queued drain check before starting a run. The lock stays on `run()` for restart mode's needed wait, over HA's lock-free claim-then-await shape or pyscript's no-wait shape, which breaks the documented `finally` cleanup pattern. The `detach_self` flag becomes two named methods, `release()` and `release_keeping_caller()`. Every caller is rewritten here anyway, so naming the opposite semantics costs one small method and removes a flag a future caller could forget.

### D10: How is the `await` removal verified, and what replaces the registration await as a test sync point?

**Situation:** A textual codemod misses aliased receivers (`bus = self.bus; await bus.on(...)`), registrations wrapped in `asyncio.gather(...)` or `wait_for(...)`, and `tasks.append(scheduler.run_in(...))` followed by `gather`, where a `gather` of plain values raises `TypeError`. Tests that awaited a registration and then read its `listeners` / `scheduled_jobs` row relied on the await to land the write. Under D2 the row is only queued.

**Deciding factor:** a mechanical migration whose misses fail loudly at the gate.

**Options:**
- **A:** gate the codemod on the full suite plus Pyright, which reports awaits on non-awaitables and the `gather` misuse. Add one helper in `tests/support` that drains the write queue, for this repo's real-database tests that read rows after registering. It isn't public: `HarnessDatabaseService` runs no writes, so users' harness tests have no rows to drain.
- **B:** the same gate, with each row-reading test fixed by hand using an awaited no-op `submit()`.

| | A | B |
|---|---|---|
| Codemod misses caught | Yes (gate) | Yes (gate) |
| New test helper | One, in `tests/support` (not public) | None |
| Repetition across tests | One call per site | A hand-written idiom per site |
| What peers do | unknown | unknown |

**Recommendation:** A, because one named helper beats an idiom repeated by hand across hundreds of sites.
**Pick B instead if** only a handful of tests read rows right after registering.
**Reversibility:** easy
**Ratified:** Chose gating the codemod on the full suite plus Pyright and adding one write-queue drain helper in `tests/support` over hand-fixing each row-reading test, to keep the migration mechanical with misses failing loudly, accepting one repo-internal test helper.

### D11: What does a thread-side registration do when the loop doesn't answer in time?

**Situation:** The sync facades run registration on the loop and block the worker thread on `fut.result(timeout=run_sync_timeout_seconds)` (6 s by default, `config/models.py:382`; `task_bucket.py:272-311`). With a coroutine, the timeout's `fut.cancel()` stops the registration. With a callable scheduled through `call_soon_threadsafe`, cancelling the waiting future doesn't stop the callback. So the thread can get `TimeoutError` while the listener or job still registers, and a retry with `if_exists="error"` then raises a duplicate-name error. It needs a loop blocked for more than 6 s.

**Deciding factor:** no extra code for a case that needs a blocked loop.

**Options:**
- **A:** block without a timeout, as HA's `run_callback_threadsafe(...).result()` does.
- **B:** keep the timeout, and accept that a thread-side registration can raise `TimeoutError` and still complete.

| | A | B |
|---|---|---|
| Thread sees the true outcome | Yes | Not on timeout |
| Thread can hang on a dead loop | Yes | No |
| Code | Drop one timeout argument | None |
| What peers do | HA: no timeout | — |

**Recommendation:** B, because it needs a loop already blocked for 6 s, which the blocking-IO watchdog reports on its own, and A trades a wrong report for a possible hang.
**Pick A instead if** you'd rather match HA exactly and treat a hang on a dead loop as the more honest failure.
**Reversibility:** easy
**Ratified:** Chose keeping the facade's `run_sync_timeout_seconds` over blocking without a timeout, so a thread never hangs on a dead loop, accepting that a thread-side registration can raise `TimeoutError` and still complete when the loop is blocked past the timeout.

### D12: Where does the id state live?

**Situation:** D1 adds a natural-key map and per-table counters, D6 a queue-availability check at allocation, and D8 a seen-id set for missing-row drops. Their lifecycles differ: registration time versus execution time. D8's set is also handed into the telemetry insert path (`telemetry/insert_params.py`). `CommandExecutor` is already about 750 lines, and the next change to ids (#2695) would touch all of these together.

**Deciding factor:** one place to find the id state, with one dependency handed to the telemetry path.

**Options:**
- **A:** keep the pieces as attributes on `CommandExecutor`.
- **B:** one small `RegistrationIds` object (map, counters, seen-id set), owned by `CommandExecutor`, and passed to the drop path as a single dependency.

| | A | B |
|---|---|---|
| New type | None | One |
| Places to look for id state | One class, mixed in | One object |
| Telemetry path coupling | To executor attributes | To one passed object |
| What peers do | — | HA keeps its id map in a dedicated registry class (`helpers/entity_registry.py`) |

**Recommendation:** A, because the state is small and `CommandExecutor` already owns the writes.
**Pick B instead if** the id state should read as one unit and reach the telemetry path as a single dependency, as HA's registry does.
**Reversibility:** easy
**Ratified:** Chose a `RegistrationIds` object owned by `CommandExecutor` over attributes on the executor, so the id state (D1's map and counters, D8's seen-id set) has one home and reaches the telemetry drop path as one dependency, accepting one new internal type.

## Assumed

- **One writer per DB file, and one Hassette per process.** Evidence: `.claude/rules/core-services.md` (Database), CLAUDE.md "One live Hassette per process".
- **No service restarts in-process, and `hassette.db` is only recreated at startup,** before `CommandExecutor` loads its map. Evidence: `resources/service.py:48-52`, `core/database_service.py:88, 376-430`.
- **Registration's only awaits are DB round trips, the replace-path release, and the job queue's lock.** Routing, timer wiring and the immediate-fire spawn are already synchronous. Evidence: `bus.py:346-382`, `core/bus_service.py:189`, `scheduler.py:266-322`; brief "Current state".
- **The job queue's `FairAsyncRLock` guards no await.** None of its locked sections (`scheduler/job_queue.py:69, 90, 121, 147`) awaits anything, and `remove_item_sync` already exists.
- **`CommandExecutor` is ready before any registration.** `BusService` and `SchedulerService` list it in `depends_on`, and framework listeners register after `BusService` is ready. Evidence: `core/bus_service.py:58`, `core/scheduler_service.py:33`, `core/command_executor.py:61`.
- **Execution records are written as batches via `submit()`, after the registration that produced them,** so FIFO puts each registration row first. Evidence: `core/execution_pipeline.py:304, 432`.
- **Replace always targets the same natural-key row.** Evidence: `bus.py:388-398`, `repository.py:129, 198`.
- **Integration's `_check_declarable`, at the `add_*` call, stays the only declaration check.** With a synchronous body, it is also the thread-safety contract for facade calls that hop onto the loop. Handle methods (`set()` and the like) are not registration methods: they still await `_write_state` and HA calls, stay `async`, and the codemod must not touch them. Evidence: `src/hassette/integration/integration.py` (`_check_declarable`, the post-register `_phase` re-check, the handle `set()` paths).
- **An extra `await` on a sync return value raises `TypeError: '<X>' object can't be awaited`, and Pyright reports it.** Evidence: brief Option A, Pros (checked on Python 3.12).
- **#1331 waits on this change.** Its PR is a draft (branch `feat/1331-lightweight-app-test-utility`). After this lands, D5 removes the need for its D3 `markcoroutinefunction` marks, and its pinned `await app.bus.on_state_change(...)` / `await app.scheduler.run_in(...)` behavior becomes plain calls. That rework belongs to #1331's branch, not this one. Evidence: `git show 817c22e00:design/specs/181-make-app-test-utility/design.md` (D3).

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- `wait_for` futures are keyed by the listener's in-memory `listener_id`, not the listener object: it is 1:1 with the listener and hashable, and the `Listener` dataclass isn't.
- `Scheduler.remove_all_jobs()` returns `None` (it returned a future): removal is synchronous, so there is nothing to wait for. The codemod strips `await` on it and the docs say so.
- `run_callback_sync` withdraws a call the loop hasn't started when the thread's wait times out, so D11's "`TimeoutError` but still registered" case is left only when the timeout fires while the call is running on the loop, which can't be interrupted; D11's timeout stands unchanged.
- Validate-first runs `require_storable_key()` (`registration_ids.py`) inside `build_registration`, so `stored_instance_name`'s `ValueError` raises before any state changes. No rollback path remains; the old rollback tests became "a rejected registration changes nothing" tests (`test_if_exists.py`, `test_scheduler_job_names.py`).
- The null-FK retry in `try_insert_execution_row` is deleted: the `executions` CHECK made that retry always fail, so D8's first-drop ERROR replaces the WARNING/ERROR pair.
- Scheduler removal no longer skips when the owner's task-cancel stage has finished: release is synchronous and spawns nothing, so there is nothing to skip.
- Walk-away cleanup (`remove_instance_registrations`) is synchronous, so `WALK_AWAY_CLEANUP_TIMEOUT_SECONDS` and its `fail_after` are deleted.
- The D10 codemod is a committed tool (`tools/strip_registration_await.py`); the upgrade guide points users at it for their own apps.
- `_ScheduledJobQueue` lost its lock and every method is sync, so the test that stepped `pop_due_and_peek_next` by hand to prove it never suspends is deleted: a plain function can't suspend.
- Entity-time tests that injected a state change inside an awaited `add_job` or `on_state_change` are deleted with the registration window they pinned; the dispatch re-enqueue test now injects its change at dispatch's last await before re-enqueueing (`persist_schedule_status`).
- `SchedulerServiceProtocol`'s conformance test reads its member list from the protocol instead of a hand-kept copy that drifted.
- A `Job` built by hand and passed to `Scheduler.add_job` without `app_key` / `instance_name` now raises `ValueError` at the call (validate-first). Production already raised on it at the awaited row write; only the harness's stub executor let it through before. `add_job` doesn't backfill identity from its scheduler: that would be a new feature, outside this change.
- The scheduler's job-removal shutdown hook no longer waits for runs to settle (D9), so a job slow to handle cancellation can't time that hook out; the owner's task-cancel stage settles it. `test_parallel_mode_shutdown.py` now pins that the hook finishes, the outcome is restart-safe with nothing left running, and the other job is still cancelled.
- `Bus.remove_listener` / `remove_all_listeners` and `Scheduler.remove_job` / `remove_all_jobs` hop onto the loop thread (`TaskBucket.in_loop_thread()`, then `run_callback_sync`) when called from a worker thread. D9's synchronous release cancels tasks, resolves futures and sets the write queue's event, none of which is thread-safe; the old spawned release hopped threads as a side effect. A sync handler cancelling its subscription or removing its job now waits for the release on the loop.
- `run_callback_sync` captures the caller's registration source on the calling thread and hands it to the loop through `CALLER_REGISTRATION_SOURCE` (`utils/source_capture.py`), which `capture_registration_source` returns when set. On the loop thread the stack no longer holds the caller's frames, so facade registrations would otherwise record an asyncio line as their source.
- `CommandExecutor.queue_row_write` takes a factory for the write coroutine and creates it only when the worker runs it, so a write abandoned at shutdown leaves no never-awaited coroutine. It reports a failure itself, not through the queue worker, so the note names the listener or job. `write_queue_open` is renamed `write_queue_open_or_report`, since it reports as well as answers.
- `drain_db_writes` has one home, `tests/support/registration_rows.py` (with the registration-row helpers), taking the `DatabaseService` it drains; the telemetry tests' copy is gone.
- A task spawned during a thread hop inherits `CALLER_REGISTRATION_SOURCE`, so `capture_registration_source` uses it only outside a task (`in_task()`); a registration made from a task records its own call site. Removal hops pass `capture_source=False` and skip the stack walk.
- `HarnessCommandExecutor` classifies every synchronous `CommandExecutor` method as either mocked without calling through (writes a row) or wrapped (no row), and raises on one in neither, so a new database writer can't run for real in the harness unnoticed.
- The facades' loop-guard error names the method the user called (`run_callback_sync` reads its caller's `co_qualname`), not the `<lambda>` it passes.
- Registration bodies (`Bus._resolve_and_register`, `Scheduler._add_job`, `Integration._check_declarable`) raise `RuntimeError` naming the `.sync` facade when called off the loop thread (`TaskBucket.require_loop_thread`). D5 deleted the forgotten-await guard that used to catch a direct registration from a thread, and the ledger never decided what such a call does; the user chose raising over hopping at the ship-time challenge (Finding 1), matching Home Assistant. Removals keep their hop, since `Subscription.cancel()` and `Job.cancel()` have no facade.
- `RegistrationIds.row_id_for_*` discards an existing id from the missing-row seen-set when it hands the id back, so a re-registration re-arms D8's first-drop ERROR and a later, separate loss of the row is logged (ship-time challenge Finding 7).

## Addendum

### 2026-12-20: a registration with no write queue still allocates its id

D6's rule that no id is allocated and the counter doesn't advance when the write queue is closed is reversed. `CommandExecutor.register_listener` and `register_job` always allocate the id; with no write queue they skip only the row write and keep reporting each skipped write, as D6's no-queue path already did. The change gives one stated contract (the id is assigned at registration, its row is written shortly after and can be missing if that write failed) and means a registered listener or job never has a `None` `db_id`. `None` now means only "not registered yet". Research: `design/research/2026-12-20-async-persisted-ids/prior-art.md`.

### 2026-12-20: removal during an unwinding run (PR #4914 review)

D9's synchronous `release()` kept no handle on the run it cancelled, so a repeated release resolved parked dispatch futures before that run finished unwinding. The guard now records the detached run in `unwinding`, and a repeated release resolves `pending_done` only once it ends. `Bus.remove_listener` is a no-op for an already-cancelled listener, matching `Scheduler.remove_job`. `dispatch_and_log` re-checks `_dequeued` just before the handler starts, so a job removed while its status write is awaited never runs. `HassetteHarness.reset()` waits, bounded, for cancelled runs in the bus and scheduler buckets to unwind. Removal itself still doesn't wait. Research: `design/research/2026-12-20-guard-release-unwind/prior-art.md`.
