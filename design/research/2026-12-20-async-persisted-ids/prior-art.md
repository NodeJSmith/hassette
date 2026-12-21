---
topic: "Handing out a registration id before its row is written (write-behind queue), and the no-queue case"
date: 2026-12-20
status: Draft
---

# Prior Art: Ids for asynchronously persisted registrations

## The Problem

Registration is synchronous now: `RegistrationIds` allocates the listener/job id at the call and the row upsert is queued on the database writer, written shortly after or, on failure, never. With no write queue (not started or closed), `db_id` is `None`. Docs, docstrings and tests still assume "id ⇒ row" (troubleshooting says a missing `hassette listener` row means registration never ran) or omit the `None` case, and tests compare `None == None`. The open questions: should `db_id` ever be `None`, where does the one canonical statement of the contract live, and should the missing-row caveat be stated once on the listing side?

## How We Do It Today

- `CommandExecutor.register_listener/register_job` check `write_queue_open_or_report`; with no queue they return `None`, allocate nothing, and report once (spec 182 D6). Otherwise they allocate from `RegistrationIds` (D1/D12: natural key → existing id, counters above `max(id, sqlite_sequence)`) and queue the upsert with that explicit id.
- A failed write leaves the registration live; later execution rows hit the FK and take D8's first-drop ERROR.
- Reconcile, `collect_live_*_ids`, and the web's `live_by_db_id` skip `None`. The CLI does not use `db_id`.
- `Job.db_id`'s docstring still says "set after persistence".

## Patterns Found

### P1. Client-generated opaque id; in-memory store is the source of truth; persistence is a lagging snapshot
**Used by:** Home Assistant entity registry; Home Assistant recorder (context ids); Celery (task ids; the result row is written later by the worker).
**How it works:** The id (uuid4 hex, ULID, uuid) is generated in the call. The in-memory object is authoritative, and a debounced or queued writer persists it. Persistence failure is logged and does not invalidate the id. The id is never derived from a DB primary key.
**Strengths:** The id is always non-None and stable, with no dependency on the writer's lifecycle. There is no "id is None when queue is absent" branch. Callers can correlate logs, events and child records by id immediately.
**Weaknesses:** "id exists" means nothing about the row. Consumers that read the DB see a lag, and a failed write is silent. Celery's `PENDING` shows the user confusion this causes, and the fix took about 10 years (`exists()` in PR #10142).
**Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/entity_registry.py
**Read:** HA entity registry: `homeassistant/helpers/entity_registry.py` (`async_get_or_create`, `RegistryEntry.id`), `helpers/registry.py` (`async_schedule_save`, `SAVE_DELAY`), `helpers/storage.py` (`async_delay_save`, `_async_handle_write_data`), all in the clone. HA recorder: `homeassistant/core.py:1365` (`Context.id`), `components/recorder/db_schema.py:265,420,278` (`Identity()` PKs and `context_id_bin`), `components/recorder/core.py:403` (`_reached_max_backlog`). Celery: `celery/app/base.py:1059,1205-1222`, `docs/userguide/tasks.rst:1334`.

### P2. Client-generated id, but the registration call awaits durability before returning
**Used by:** APScheduler 4 (`add_schedule`, `add_job`).
**How it works:** The id is a uuid made client-side (`id or str(uuid4())`, `Job.id` factory `uuid4`), but `add_*` awaits the data store INSERT (with retries) before returning the id. The id and the row are created in one awaited step.
**Strengths:** "Id returned ⇒ row exists" holds, so the contract is one sentence. There is no pending-state UI problem.
**Weaknesses:** The registrant blocks on the DB. Registration cannot be a synchronous call and fails if the store is down. This is the opposite trade-off from the Hassette change.
**Example:** https://github.com/agronholm/apscheduler (`_schedulers/async_.py`, `datastores/sqlalchemy.py:846`)
**Read:** `src/apscheduler/_schedulers/async_.py:508-560, 648-716`, `src/apscheduler/datastores/sqlalchemy.py:846-859`, `src/apscheduler/_structures.py:289`, all in the clone.

### P3. No persistence of registrations: handle returned, record lives only in memory (optionally mirrored to a live monitoring entity)
**Used by:** AppDaemon (handle plus an `admin`-namespace entity), NetDaemon (`IDisposable` cancel handle).
**How it works:** Registration returns a handle (uuid hex, or a disposable). The state is an in-memory dict. AppDaemon exposes it for monitoring as an entity created synchronously with the handle, with fired/executed counters. Nothing is written to disk.
**Strengths:** There is no row-versus-id gap, since the monitoring view and the handle come from the same object. History is lost on restart, and that is accepted.
**Weaknesses:** No execution history across restarts, and the CLI cannot see anything after a restart. It does not offer the persistence the Hassette UI wants.
**Example:** https://github.com/AppDaemon/appdaemon (`scheduler.py` L185-L260)
**Read:** AppDaemon: `appdaemon/scheduler.py:185-259`, `appdaemon/state.py:300-410`. NetDaemon: `src/Extensions/NetDaemon.Extensions.Scheduling/INetDaemonScheduler.cs` only (the implementation was not read).

### P4. Accepted limitation, documented as a state/vocabulary rule, plus an explicit existence probe
**Used by:** Celery.
**How it works:** The docs state once, in the state table, that an unknown id is reported as `PENDING`, and the maintainer's rationale is that sending does not write state. After users complained, `exists()` was added for callers that need the distinction.
**Strengths:** One canonical statement, in the place readers look up state meanings. No change to the registration path.
**Weaknesses:** It stayed a recurring support question for years. The doc statement alone did not stop confusion, so the probe was needed.
**Example:** https://github.com/celery/celery/issues/3596 and https://github.com/celery/celery/pull/10142
**Read:** `docs/userguide/tasks.rst:1334-1340`; issue #3596 and PR #10142 via `exa-search contents` (the PR diff was not read).

### P5. Block-allocated in-memory ids (hi-lo / pooled-lo)
**Used by:** Hibernate (`PooledLoOptimizer`).
**How it works:** A block of ids is reserved from a DB sequence, then handed out from memory with no round trip per id.
**Strengths:** The ids stay DB-native and dense, with no per-id write.
**Weaknesses:** It needs a DB reachable at block-reservation time, so it still has a "store absent" failure. It adds complexity that a single-process SQLite app with one writer does not need, and a UUID or ULID is enough. Gaps from unused blocks are a consequence of the design, not stated in the Javadoc.
**Example:** https://docs.hibernate.org/orm/current/javadocs/org/hibernate/id/enhanced/PooledLoOptimizer.html
**Read:** Hibernate Javadoc page only (`exa-search contents`). The generator source was not opened.

### P6. User-visible id minted client-side; persistence is an explicit user action
**Used by:** Node-RED (node ids from `generateId()`, saved on Deploy).
**How it works:** The id exists in the editor long before any write, and the user triggers the save.
**Strengths:** There is no hidden async write to go wrong.
**Weaknesses:** Not applicable to automatic registration at runtime. Weak analogue.
**Example:** https://github.com/node-red/node-red `util/lib/util.js:43`
**Read:** `packages/node_modules/@node-red/util/lib/util.js:43-49`. The deploy/save path was not read.

## Anti-Patterns

- **Conflating "unknown" with "queued" in one state value.** Celery's `PENDING` for any unknown id drew a long-running complaint (issue #3596, 43 thumbs-up, closed after about 10 years by PR #10142). Source: https://github.com/celery/celery/issues/3596.
- **Failing silently on the write path.** HA `Store._async_handle_write_data` only logs `WriteError`, so a registrant never learns the write failed. This is workable only because memory is authoritative and the file is re-written on the next change. For Hassette, the DB is the only history, so a failed or never-attempted write loses data. Source: `helpers/storage.py`.

## Emerging Trends

- Mature projects add an explicit existence or persistence probe (`AsyncResult.exists()`, merged 2026-03-14) instead of changing the id semantics.

## Gaps

- **Temporal / Prefect run ids, Node-RED persistence path (deploy), NetDaemon implementation, Home Assistant frontend, pyscript:** not opened. Temporal and Prefect were not searched. I did not read pyscript or the HA frontend. Treat them as unknown, not as "peer does X".
- **A direct peer that persists listener/job registrations to SQLite behind a write queue:** none found. AppDaemon, NetDaemon and pyscript-style peers keep registrations in memory only (pyscript unverified), so P3 is the nearest.
- **Documentation placement:** I found no peer that documents the "id without row" caveat on the listing side (CLI/UI) as a design. Celery documents it in the state table (P4). Whether to put it on the listing side is `[no source found]`, so that part is a judgment call.
- The write-behind and outbox blog hits (source 13) were not opened.

## Relevance to Us

- Hassette is already P1 for the queued case: the id is allocated in memory and memory is the source of truth for routing. The no-queue `None` is the one place it departs from every peer read (HA registry, recorder, Celery, AppDaemon, APScheduler all hand back a non-None id). Allocating the id even with no queue removes the `None` branch from docstrings, the upgrade guide, the harness and the tests that compare ids. The cost is a counter advance with no row behind it, which is the same state as a failed write and already handled (D8). D6's "no counter advance" would change.
- Hassette differs from HA in one way the anti-pattern names: the DB is the only history, so a lost write loses data rather than being rewritten later. That argues for keeping D8's ERROR and the no-queue report, not for making ids nullable.
- Celery (P4) is the nearest precedent for the docs question: one canonical statement where readers look things up. Its ten years of confusion says that statement must be easy to find from where users actually hit the gap. For hassette that's the CLI/web listings and the troubleshooting page. No peer documents it on the listing side (`[no source found]`), so that placement is a judgment call.
- No peer persists listener/job registrations behind a write queue, so the docs drift itself has no direct analogue; the fix is local.

## Recommendation

1. Always allocate `db_id` at registration, queue or no queue (P1); keep the one-time no-queue report. `db_id` is then never `None` for a registered listener or job, which makes "set on return" true and lets the `None` caveats go.
2. State the contract once: "the id is assigned at registration; its row is written shortly after by the database writer, and can be missing if that write failed (logged as an ERROR)". Put it in one place (there's no persistence page today; `docs/pages/operating/index.md` already explains `job_db_id` in log lines and is the closest home), and have the upgrade guide, docstrings and troubleshooting point at it rather than restating it.
3. Fix the troubleshooting claim that a missing row proves registration never ran.
4. No existence probe (Celery's `exists()`) for now: D8's ERROR already surfaces the failed write, and nothing user-facing takes an id as input.

## Sources

1. https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/entity_registry.py (+ `registry.py`, `storage.py`) — code. **Opened** yes (local clone). `async_get_or_create` builds the `RegistryEntry` with an id, puts it in the in-memory `entities` dict, then calls `async_schedule_save()`. The entry `id` is `uuid_util.random_uuid_hex` by default (`attr.ib(converter=default_if_none(factory=random_uuid_hex))`). The module docstring says the registry "will persist itself 10 seconds after a new entity is registered". `registry.py`: delay is `SAVE_DELAY=10`, or `SAVE_DELAY_LONG=180` during startup. Relevance: closest analogue, since the id exists the moment the call returns and the write is deferred. The in-memory registry is the source of truth and the file is a lagging snapshot.
2. https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/storage.py — code. **Opened** yes. `async_delay_save` coalesces writes. `_async_handle_write_data` catches `WriteError` and only logs `Error writing config for %s`. A final-write listener flushes on shutdown. Takeaway: a failed write is logged and not retried or surfaced to the registrant, and memory stays authoritative. Relevance: accepted-limitation precedent. A registration can be "live but not on disk" and nothing reports it.
3. https://github.com/home-assistant/core/pull/112662 — PR (delay registry writes during startup). **Opened** only via search highlight (not the code diff). Corroborates the startup delay seen in source 1.
4. HA recorder: `homeassistant/components/recorder/core.py`, `db_schema.py`, `homeassistant/util/ulid.py`, `homeassistant/core.py` — code. **Opened** yes (grep and targeted reads). `Context.id = id or ulid_now()` (core.py:1365) is allocated in memory at event creation. The recorder queues the row and stores it as `context_id_bin`. The DB-side `event_id` and `state_id` are `Identity()` autoincrement keys that the producer never sees. `_reached_max_backlog` (core.py ~403) shows the queue can fall behind and stop recording. Takeaway: the id that crosses the API (context id, ULID) is client-generated and independent of the row's PK. A producer-visible id never depends on the write having happened. The recorder can drop or lag rows, and consumers (history UI) treat missing rows as normal.
5. https://github.com/agronholm/apscheduler (v4 dev) `src/apscheduler/_schedulers/async_.py` — code. **Opened** yes. `add_schedule`: `schedule_id = id or str(uuid4())`, then `await self.data_store.add_schedule(...)`, then `return schedule.id` (~L508-L560). `add_job` is also awaited to the store and returns `job.id`, where `Job.id` is `attrs.field(factory=uuid4)` (`_structures.py:289`). `SQLAlchemyDataStore.add_job` (`datastores/sqlalchemy.py:846`) does the INSERT in a retry loop and then publishes `JobAdded`. Takeaway: the id is client-generated, but the call is awaited so the id is only returned after the row is durable. Id allocation and persistence are decoupled in design but not in timing. There is no "id without row" window. This is the strong-consistency alternative.
6. https://github.com/celery/celery `celery/app/base.py` (`send_task`, ~L1059, L1205-L1222) and `docs/userguide/tasks.rst` L1334 — code and docs. **Opened** yes. `task_id = task_id or uuid()` is client-side. `AsyncResult(task_id)` is returned right after the message is sent. Nothing is written to the result backend (`on_task_call` is a no-op in the base class). Docs: "PENDING: Task is waiting for execution or unknown. Any task id that's not known is implied to be in the pending state." Takeaway: this is the clearest case of "id exists, row may not". The state vocabulary deliberately conflates "queued" and "never existed".
7. https://github.com/celery/celery/issues/3596 — issue, closed 2026-03-14. **Opened** yes (via `exa-search contents`). ask: "'PENDING' is the default state for any unknown task id, this is an optimization as we don't update state when a task is sent (only the task itself is allowed to update state)", and no reliable way to check if a task exists in the queue. 43 thumbs-up over about 10 years. Relevance: a documented limitation that users found confusing; the pain point is the same as "no row in the CLI means registration never ran".
8. https://github.com/celery/celery/pull/10142 — PR, merged 2026-03-14. **Opened** yes (`contents`, first ~900 chars of the PR text only; the diff was not read). Adds `AsyncResult.exists()`, which checks whether the backend has a stored result, so "unknown id" and "pending" can be told apart. Relevance: the fix after a decade was an explicit existence probe, not changing the state model.
9. https://github.com/AppDaemon/appdaemon `appdaemon/scheduler.py` (L185-L260) and `state.py` (L300-L410) — code. **Opened** yes. `handle = uuid.uuid4().hex` is allocated synchronously inside the registration coroutine, stored in the in-memory `self.schedule[name][handle]` dict, mirrored into an `admin` namespace entity (`scheduler_callback.{handle}`, `state_callback.{handle}`) with attributes (function, fired, executed), and returned. Nothing goes to disk. The handle is valid only for the process lifetime. Takeaway: the "monitoring surface" is a live in-memory entity, so the id and its visible record are created together. This is the "don't persist registrations" peer.
10. https://github.com/net-daemon/netdaemon `src/Extensions/NetDaemon.Extensions.Scheduling/INetDaemonScheduler.cs` — code. **Opened** yes (interface only; `NetDaemonScheduler.cs` was not read). `RunIn`, `RunEvery`, and `RunAt` return `IDisposable` (cancel handle), not an id. A grep of `src` found no database or persistence for registrations. Takeaway: a handle object is the cancel token and has no persisted identity.
11. https://github.com/node-red/node-red `packages/node_modules/@node-red/util/lib/util.js:43` — code. **Opened** yes. `generateId()` makes a random 16-hex-char id. Node ids are minted client-side in the editor and persisted by the explicit Deploy action, so the user holds the id before any write. Only the `generateId` function was read; I did not trace the deploy/save path. Takeaway: ids are decoupled from persistence, and persistence is user-triggered and not hidden.
12. https://docs.hibernate.org/orm/current/javadocs/org/hibernate/id/enhanced/PooledLoOptimizer.html and https://vladmihalcea.com/hibernate-hidden-gem-the-pooled-lo-optimizer/ — docs and blog. **Opened** the Javadoc only (via `contents`; the Vlad Mihalcea post was seen only as a search hit). The optimizer allocates a block of ids from a logical sequence and hands them out in memory, so a row's id is known without a DB round trip. Takeaway: hi-lo gives dense DB-native ids with in-memory allocation. Gaps and skipped blocks are accepted (the Javadoc does not say so; this is inferred from the block-allocation design). It needs a DB at start-up to reserve a block, so it is not a fit when the store may be absent.
13. https://oneuptime.com/blog/post/2026-01-30-write-behind-pattern/view, https://stuzhuk.page/blog/offline-first-react-outbox-2026/ — blogs on write-behind and outbox patterns. **Opened** no (search hits only). Generic; I found no new peer behavior in the snippets. They are not used as evidence below.
