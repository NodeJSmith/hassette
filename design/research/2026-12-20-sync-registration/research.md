---
proposal: "Make Bus / Scheduler / Integration registration synchronous (return Subscription / Job / handle directly) and remove the forgotten-await guard from those methods (issue #4909)."
date: 2026-12-20
status: Draft
flexibility: Exploring
motivation: "The forgotten-await guard (RegistrationHandle, forgotten_await_behavior, completeness tests, pyright probe, docs, and the #1331 markcoroutinefunction marks) exists only because registration awaits a telemetry DB write."
constraints: "Pre-v1, clean break, no compat shims. One live Hassette per process. Telemetry writes go through the DatabaseService write queue. Must stay testable through the harness."
non-goals: "Implementing anything; frontend; telemetry schema redesign beyond what a direction needs."
depth: normal
---

# Research Brief: Synchronous registration (#4909)

**Initiated by**: issue #4909, raised by the #1331 make_app sketch (challenge Finding 4): should registration stop being awaited so the forgotten-await guard can go?

## Bottom line

Recommend **direction (b)**: registration becomes a plain synchronous call that knows the row id when it returns, and puts the row write on the single FIFO write queue at call time. Don't adopt (a). It reverses the deliberate #922 decision (spec 068), and the current schema can't even store the executions it would orphan. Keeping the status quo (c) is defensible, but the await window has produced a recurring class of race bugs, not only the guard.

Two caveats change how the issue is framed:

- **The guard shrinks; it doesn't disappear.** 7 of the 41 guarded public methods are Home Assistant writes (`call_service`, `fire_event`, `set_state`, `turn_on`, `turn_off`, `toggle`, `notify`). They are real I/O and stay awaited, as they do in HA core.
- **The work is Large, and its riskiest piece is the write queue.** Today the fire-and-forget `enqueue()` can drop a write. A registration row must never be dropped.

## Context

### What prompted this

Spec 071 (#1019) made 41 public methods plain `def`s that return a `RegistrationHandle`, which warns from `__del__` when it is never awaited (`src/hassette/utils/await_guard.py`). Spec 071 dismissed sync registration in one line: "Off the table — contradicts Hassette's committed async-await design" (`design/specs/071-forgotten-await-detection/design.md`, Alternatives Considered). It gives no technical analysis.

### Why registration is awaited today (Direct)

- **Spec 060 (#785, 2026-05-19)** made routing synchronous and moved the DB write into a background task. It said explicitly: "Do not make the public Bus registration methods async... Making registration async would cascade `await` requirements to every user app" (`design/specs/060-bus-sync-routing/design.md`, Key Constraints). It accepted orphan execution records (`listener_id=None`) as a "deliberate behavioral regression".
- **Spec 068 (#922, 2026-05-30)** reversed that. It awaited the DB insert inline so the row id is "the only ID". The goal was to delete the costs of shape (a): the dual-ID architecture, orphan records, sentinel filtering, `RegistrationTracker`, `await_registrations_complete()` / `drain_framework_registrations()` barriers, `Subscription.registration_task`, and the `dropped_no_session` counter (`design/specs/068-database-redesign/brief.md:52`; `design.md:206-214`, `:291-299`). It named the cost: a DB write failure now fails app startup (`design.md:531`).
- **Spec 071** then built the guard on top of 068's awaited registration.

So the "committed async-await design" that 071 cites is a consequence of 068 choosing to await the DB round trip. It was not a framework principle. Spec 060 had stated the opposite principle eleven days earlier.

### Current state

- **Bus:** `Bus._resolve_and_register` (`src/hassette/bus/bus.py:330-372`) awaits two things only:
  - `mark_listener_cancelled` on the replace path;
  - `BusService.add_listener`, whose only await is `self._executor.register_listener(reg)` (`src/hassette/core/bus_service.py:189`).

  Everything else (timer wiring, `router.add_route`, the immediate-fire spawn) is already synchronous.
- **Scheduler:** `Scheduler._add_job` (`src/hassette/scheduler/scheduler.py:266-322`) awaits three things:
  - `scheduler_service.remove_job` on replace, which drains the old job's guard and then writes `removed_at`;
  - `register_job`;
  - `enqueue_job`, which takes a `FairAsyncRLock`.

  None of the heap's three lock sections contains an await (`src/hassette/scheduler/job_queue.py:62, 90, 121`), and a lock-free `remove_item_sync` already exists beside them. So the lock is redundant under cooperative scheduling. This is the same finding spec 060 acted on for the Router.
- **IDs:** the id is an upsert on the natural key, `INSERT ... ON CONFLICT(app_key, instance_name, name, topic) DO UPDATE ... RETURNING id` (`src/hassette/core/telemetry/repository.py:93-151`). It preserves the row id across restarts, so execution history stays attached to it.
- **Write queue:** one FIFO worker per DB file (`src/hassette/core/database_write_queue.py:299`).
  - `submit()` waits for a slot.
  - `enqueue()` is fire-and-forget and **drops** the write when the queue is full or any `submit()` is waiting (`:256-297`).
- **Executions schema:** `CHECK ((listener_id IS NOT NULL) + (job_id IS NOT NULL) = 1)` (`src/hassette/migrations_sql/009.sql:39`). Exactly one of the two must be set.
  - An execution row whose foreign key (FK) points at a missing row gets its FK nulled and is retried.
  - The retry then fails the CHECK, and the row is dropped with an ERROR (`src/hassette/core/telemetry/insert_params.py:206-250`).
- **The await window has a bug history (Supported).** Code and fixes that exist only because registration suspends mid-way:
  - #2829: release the listener name when registration is cancelled mid-add.
  - #4214: an EntityTime watcher outlives its job when removal races registration.
  - #4804: a replaced listener's `removed_at` write landed on the live row.
  - The "routing gap" ERROR and phantom-key cleanup in `_resolve_and_register`.
  - Integration's re-check of `_phase` after registering (`src/hassette/integration/integration.py:429-458`).
  - EntityTime's "re-read after add_job's database write" step (`scheduler.py:739-742`).
- **The sync facade (`scheduler/sync.py:156`, `bus/sync.py`) is none of (a), (b) or (c).** It passes the coroutine to `TaskBucket.run_sync`, which calls `asyncio.run_coroutine_threadsafe(...).result()` and blocks the worker thread until the DB write lands (`src/hassette/task_bucket/task_bucket.py:272-311`). It raises if called on the loop. This is HA's `Bus.listen` pattern (`run_callback_threadsafe(...).result()`), and it says nothing about how to make the loop-side call synchronous.

### Key constraints

- The `hassette.db` telemetry DB may be recreated, but its upsert-by-natural-key id preservation is what keeps execution history attached across restarts.
- Single writer per DB file. One Hassette per process, so an in-process id allocator has no competing writer.

## Peer evidence (verified from source, 2026-12-20)

| Peer | Registration call | Returns | DB write at registration |
|---|---|---|---|
| HA core | `Bus.async_listen`, `async_call_later` and `async_track_time_interval` are `@callback def`; `async_track_state_change_event` is a plain `def`. All run on the loop (`homeassistant/core.py:1773`, `helpers/event.py:198, 1439, 1518`). The thread-side variants use `run_callback_threadsafe(...).result()` (`core.py:1753-1771`, `event.py:170-195`). | an unsubscribe callable | none |
| AppDaemon | `@sync_decorator async def` (`appdaemon/adapi.py:1448, 2780, ...`; `utils/threading.py:78-110`). Sync apps block on `run_coroutine_threadsafe(...).result()`. Async apps get `asyncio.create_task(coro)`, so a forgotten await **still registers** and only the handle is lost (APPGUIDE "Async Pitfalls"; issue #921). | a `uuid4().hex` str, made in-process (`state.py:289-311`, `scheduler.py:193`) | none; in-memory dicts and an in-memory `admin` entity |
| NetDaemon | `StateChanges().Subscribe(...)`, and `RunIn` / `RunEvery` / `RunAt` (`INetDaemonScheduler.cs:13-35`) | `IDisposable` | none |
| pyscript | decorators register when the `def` is evaluated; the interpreter auto-awaits every coroutine call (`eval.py:2538`) | n/a | none |

No peer persists anything at registration. No peer has a forgotten-await guard: HA and NetDaemon registration is synchronous, pyscript can't forget an await, and AppDaemon makes a forgotten await harmless. HA splits the API the way option A would: registration is a sync `@callback`, and service calls (`hass.services.async_call`) stay awaited. AppDaemon generates its handle in-process before storing it, which is the shape of option A's id-up-front. (Sources: subagent fetch of each repo's raw files on its default branch; NetDaemon's `ScheduleCron` body and AppDaemon `admin`-namespace writeback were not verified.)

## The guarded surface

19 `guard_await(` call sites cover 41 public methods. 34 can become synchronous; 7 must stay awaited.

| Group | Methods | Under sync registration |
|---|---|---|
| Bus primaries (10 sites) plus 10 Shape B delegates | `on`, `on_state_change`, `on_attribute_change`, `on_call_service`, `add_listener`, `on_service_registered`, `on_component_loaded`, `on_hassette_message`, `on_hassette_service_status`, `on_app_state_changed`, plus `on_homeassistant_*`, `on_websocket_*`, `on_app_running`/`on_app_stopping`, `on_hassette_service_*` | sync |
| Scheduler (2 sites: `add_job`, plus the EntityTime branch of `schedule`) plus delegates | `add_job`, `schedule`, `register`, `run_in`, `run_once`, `run_every`, `run_minutely`, `run_hourly`, `run_daily`, `run_cron` | sync |
| Integration (4 sites) | `add_button`, `add_switch`, `add_sensor`, `add_binary_sensor` | sync. `_declare_app_set` (sensors) has **no await at all** today, and button/switch await only bus registration |
| Api (3 sites) plus delegates | `call_service`, `fire_event`, `set_state`, plus `turn_on`, `turn_off`, `toggle`, `notify`, and the codegen'd entity wrappers that call them | **stay awaited**: real HA I/O |

`wait_for` stays `async`, because it waits for an event. It is already unguarded.

## Options Evaluated

### Option A: synchronous registration with the id assigned at call time (direction b)

**How it works.**

1. Registration methods become plain `def`s returning `Subscription` / `Job` / the integration handle, and `listener.db_id` / `job.db_id` are set before return.
2. The row write is placed on the `hassette.db` write queue in the same synchronous step, so the FIFO worker writes it before any execution record, cancel, or reconcile issued afterwards.
3. The replace path enqueues "old removed" before "new upsert" in one step. FIFO order gives the ordering #4804 needed, with no await. Or skip the old row's `removed_at` write entirely, since the replacement owns the same natural-key row and its upsert clears `removed_at` anyway.

**Assigning the id.** Two variants for the sketch:

- **A1: preloaded map plus allocator.** `BusService` and `SchedulerService` read `(id, natural key)` for their table in `on_initialize`. Both already depend on `DatabaseService` (`.claude/rules/core-startup.md`). Each then seeds a counter from `MAX(id)`.
  - Registration looks up the natural key, or allocates the next id, and upserts with an explicit id.
  - No schema, wire or frontend change.
  - Cost: an in-memory map that must stay in step with the table. That is safe because this process is the only writer, but it is state to reason about.
- **A2: id derived from the natural key.** For example, a 53-bit hash, so it stays exact as a JavaScript number in the UI's `/listener/:id` URLs.
  - No preload, no allocator, no map.
  - Cost: a migration that changes primary-key semantics (telemetry is recreatable), plus a negligible but nonzero collision case to handle.

**What it needs from the write queue.** A registration write must not be dropped. `enqueue()` drops on a full queue or a waiting `submit()`, and both happen during startup bursts. A dropped registration row means every execution of that listener fails the FK, then fails the CHECK, and is lost. Candidate fix: an unbounded ordered lane that the worker drains ahead of the main queue. Moving a registration earlier never breaks "registration before its executions". This is the riskiest change; prototype it first.

**What happens to each `db_id` consumer:**

| Consumer | Under A |
|---|---|
| `Subscription.listener.db_id`, `job.db_id` (documented as valid on return: `docs/pages/core-concepts/bus/methods.md:410`, `scheduler/management.md:209`) | kept, set before return |
| `Bus._wait_for_futures` keyed by `db_id` (`bus.py:152`, `:1782`) | unchanged; its "db_id was None" RuntimeError branch can't trigger |
| `SchedulerService._jobs_by_id` (the registry authority), `get_live_job`, web `live_by_db_id` (`web/utils.py:44`) | unchanged; the "degraded write returns no id" case (`scheduler_service.py:239-243`) disappears |
| `get_job_db_ids` and live listener ids for reconciliation (`app_lifecycle_registrations.py:28-48`) | unchanged; the reconcile `submit()` queues behind the registration writes |
| Execution records (`delivery.py:79`, `scheduler_dispatch.py:321/354`, `listener_miss_recorder.py:237`) | ids present from the first fire; FIFO guarantees the row exists first, including for `immediate=True` and once-listeners |
| `live_execution_counts` (`bus_service.py:235`) | unchanged |

**Where DB failures surface.** In the queue worker's log ("Any exception is logged; the worker continues", `database_write_queue.py:256`) and the pipeline counters, no longer as an app startup failure. This brings back spec 060's FR#5, "persistence failure does not prevent event delivery". It also matches every peer, none of which persists anything at registration. For a recreatable telemetry DB this seems the right trade, but it reverses a failure mode 068 chose on purpose (`design.md:531`), so the sketch should ratify it explicitly.

**Pros**

- Deletes the forgotten-await footgun for registration by construction. A forgotten `await` becomes impossible, and an extra `await` is a loud `TypeError: 'Subscription' object can't be awaited`, which I verified on Python 3.12. Pyright also reports the non-awaitable.
- Deletes the await-window bug class listed under Current state, along with its rollback code: phantom-key cleanup, the "routing gap" ERROR, Integration's `_phase` re-check and `_reserved` set, EntityTime's re-read, and the `_add_job` rollback. The registration paths get simpler, not just the guard.
- App startup stops paying one write-queue round trip per listener.
- Matches HA's split: sync registration, awaited service calls.
- Simplifies #1331 D3: plain `create_autospec` already gives sync `MagicMock`s for sync methods, so only the 7 Api methods still need `markcoroutinefunction`.

**Cons**

- Large blast radius. Rough regex counts of `await <x>.bus|scheduler|integration.<registration>(`:
  - `tests/`: ~648;
  - `docs/`: ~241;
  - `src/`: ~40;
  - `examples/`: ~17;
  - hautomate: ~162 sites in 55 files.

  The edit is mechanical (strip `await`), so a codemod fits, per build-the-lever. Every missed site fails loudly at app start.
- New machinery in the write queue (the non-droppable lane) and in id assignment (A1's map, or A2's migration).
- The sync facades must switch from `run_sync(coroutine)` to a call-on-loop-and-wait, HA's `run_callback_threadsafe` shape, because registration still mutates loop-owned state. The sync-facade codegen (`codegen/src/hassette_codegen/sync_facade/generic.py`, `ast_utils.py`) changes with it.
- Replace for scheduler jobs can no longer await the old job's in-flight run draining (`release_and_drain`). It has to spawn the drain, as `dequeue_job` already does (`scheduler_service.py:339-367`), and rely on FIFO for the `removed_at` ordering.
- The guard stays for the 7 Api methods, so `RegistrationHandle`, `forgotten_await_behavior` and the completeness test survive in a narrower form. The name "Registration" then no longer fits.

**Effort estimate:** Large. Two core services, the write queue, the repository upsert, the sync facades and their codegen, Integration, the guard's scope, roughly 650 test sites, roughly 240 doc sites, and the internal rules (`bus-internals.md` "Registration is synchronous with the DB — ... awaited registration call returns").

**Dependencies:** none new. Removes a use of `fair_async_rlock` from the job queue (it may still be used elsewhere).

### Option B: synchronous registration, DB write spawned after return (direction a)

**How it works.** Return immediately, with routing done synchronously, and spawn the upsert as a task. `db_id` is filled in later. This is spec 060's shape (`design/specs/060-bus-sync-routing/design.md`, BusService section), which 068 removed.

**Pros**

- The smallest code change on the registration side. No id allocator, no queue lane.

**Cons**

- Reintroduces everything 068 deleted:
  - `db_id is None` windows on every consumer above;
  - a second in-memory id to key `_wait_for_futures` and `_jobs_by_id` while the row is pending;
  - a barrier before reconciliation (`await_registrations_complete` again);
  - `Subscription.cancel()` before the row lands skipping its `removed_at`, because `_spawn_mark_cancelled` requires `db_id`.
- Executions that fire before the row lands are worse off than in the 060 era. `delivery.py` reads `listener.db_id` at delivery time, and an execution with no listener_id and no job_id now **violates the CHECK and is dropped** (`insert_params.py:206-250`). The 060 era stored it as an orphan. `immediate=True` listeners fire as part of registration, so they hit this window every time.
- Spawned writes can reorder. That is exactly bug #4804 (a replace's `removed_at` landing on the live row).

**Effort estimate:** Medium to write. Large in follow-up fixes to restore guarantees that already exist.

**Dependencies:** none.

### Option C: stay awaited, keep the guard (direction c, "do less")

**How it works.** No change. Record the decision in #4909 with the trade-off named. #1331 marks the 41 methods with `inspect.markcoroutinefunction` as D3 ratified.

**Pros**

- Zero migration. Registration failures, including the DB write, stay visible at app start.
- Every guarantee already in place stays.

**Cons**

- Keeps the guard's machinery:
  - `await_guard.py` (~200 lines);
  - two config fields (`config.py:273`, `app_config.py:84`);
  - an exception class;
  - `test_forgotten_await_completeness.py`, four coroutine-conversion test files and the pyright probe;
  - about 8 docs pages;
  - plus #1331's marks.
- Keeps the await window inside registration, which has needed four fixes in seven months and the rollback code listed above.
- Protection stays probabilistic for the stored-on-`self` case: the warning fires at shutdown, as spec 071 itself documents under Non-Goals.

A cheaper variant is AppDaemon's: start registration eagerly so a forgotten await still registers. This is the pre-#922 "sync def returning Task" shape. The 2026-05-02 research (`design/research/2026-05-02-async-api-contracts/research.md:125`) called that an anti-pattern, and its errors would surface as "Task exception was never retrieved". Not recommended.

**Effort estimate:** Small: a decision record.

## Coupling to #1331 (ledger 181, `git show 817c22e00:design/specs/181-make-app-test-utility/design.md`)

- D3 defines the marked set by rule, not by count: "every plain-`def` method ... that returns a `RegistrationHandle` or coroutine" (lines 22, 123-124). Under Option A, that rule shrinks to the 7 Api methods with no change to D3's mechanism.
- D3's pinned behavior names `await app.bus.on_state_change(...)` and `await app.scheduler.run_in(...)` as succeeding on the doubles (line 123). Under A, those become plain calls on sync autospecs, and awaiting them raises `TypeError` exactly as in production. So D3's text and its tests change.
- Ordering: if A is chosen, decide #4909 before building #1331. Otherwise #1331 adds marks to 34 methods that #4909 then removes. That is the outcome the memory note "Park PR, rework foundation" warns against. If #1331 must ship first, record the expected D3 change as an addendum rather than build around it.

## Concerns

- **The write-queue lane is the load-bearing part of A.** The queue's drop and yield rules (`DB_WRITE_QUEUE_YIELDED_TO_SUBMIT`, full-queue drops) were tuned for fire-and-forget execution records. A registration lane has to stay correct under the same backlog storms, and it must not let registrations starve `submit()` callers. Prototype it before committing.
- **A1's natural-key map is a second copy of the table.** Its safety rests on the single-writer invariant (`core-services.md`, Database). A future second writer, such as an offline CLI repair tool, would silently break it. A2 avoids the copy but costs a migration.
- **Framework listeners register early.** A1's preload must finish before the first framework registration. Inferred: `BusService.depends_on` includes `DatabaseService`, and framework listeners register after `BusService` is ready, so loading in `BusService.on_initialize` should suffice. Check this against `core.py`'s wiring before relying on it.
- **Failure-mode reversal.** Under A, a broken telemetry DB no longer stops apps. That is good for automations, but a user whose UI shows no telemetry gets an ERROR log line, not a failed app. Make sure the telemetry status probe (`/api/telemetry/status`) reports the backlog or failures.

## Spike: registration lane (2026-12-20)

`spike_lane.py` (next to this brief; run with `uv run python -u spike_lane.py <variant> <listeners> <maxsize>`, or `force_close`) subclasses the real `WriteQueue` with a fake owner and simulated one-tick writes. Each scenario saturates the bounded queue with a fire-and-forget log storm (200 `enqueue()`s per loop tick) and three looping heartbeat `submit()`s (2 s timeout, against the 60 s default), then registers N listeners, fires one execution per listener right after registering it (`immediate=True`), and runs a third of them through cancel and re-register.

Variants:
- **today:** each registration is an awaited `submit()`, as on main.
- **lane:** registrations go on an unbounded FIFO deque that the worker drains before taking from the bounded queue. A wake marker goes on the queue only when the queue is empty.
- **overfill:** registrations go on the same FIFO queue, past `maxsize`, and are never dropped. The spike uses asyncio.Queue's private API; production would need its own small queue.

| Scenario | Registration writes landed | Exec before its registration | Per-key order violations | Heartbeat max wait | Heartbeat timeouts (2 s) |
|---|---|---|---|---|---|
| today, 500 | did not finish within 150 s | n/a | n/a | n/a | n/a |
| lane, 500 | 834/834 | 0 | 0 | 1.31 s | 0 |
| overfill, 500 | 834/834 | 0 | 0 | 1.04 s | 3 |
| lane, 5000 | 8334/8334 | 0 | 0 | 1.38 s | 3 |
| overfill, 5000 | 8334/8334 | 0 | 0 | 0.29 s | 6 |

`force_close()` closes lane jobs without running them (P5 holds).

Findings:
- **The deciding risk is retired.** Both variants hold no-drop, registration-before-execution and per-key ordering (the #4804 shape) under the conditions that make `enqueue()` drop today. No orphaned executions.
- **Today's awaited registration is the one that starves.** Under the same storm, 500 sequential awaited registrations did not finish in 150 s: each `submit()` waits for capacity behind a full queue. This storm is harsher than real startup, but it shows (b) removes a load-sensitivity from app startup, not just the guard.
- **The first lane design starved submit().** It drained the entire lane before each queue item, so a 7k burst held heartbeats for about 8 s at the slower simulated write rate. A real registration upsert costs roughly 0.1–1 ms, so a burst of a few thousand drains in well under the 60 s submit timeout, but the lane needs a stated bound, or should interleave. Interleaving is only safe for writes that don't reference a lane row.
- **The handful of 2 s heartbeat timeouts can't be attributed.** They appear in both variants, and the baseline never finished, so there's nothing to compare against. They come from the storm, not the registrations: every successful wait stayed at or under 1.4 s. They're not a blocker at the 60 s default.
- **Which variant is a sketch decision.** The lane keeps the bounded queue intact and drains faster. Overfill is conceptually simpler (one FIFO), but needs an owned queue class.

## Open Questions

- [ ] A1 (preload plus allocator) or A2 (id derived from the natural key)? A1 has no wire, schema or frontend change; A2 has no synchronized state.
- [x] Shape of the non-droppable registration write: an ordered priority lane, or another mechanism? **Answered by spike (2026-12-20), see "Spike: registration lane" above.** Both an unbounded priority lane and an over-capacity FIFO put are sound and cheap (~30 lines on the real `WriteQueue`); which one is a sketch decision.
- [ ] With registration sync, keep the forgotten-await guard for the 7 Api write methods (and rename `RegistrationHandle` / `forgotten_await_behavior`), or drop it and rely on Pyright, as HA does for `async_call`? This is a separate, smaller decision. Not researched beyond confirming HA has no guard for awaited calls.
- [ ] For the replace path under A, enqueue the old row's `removed_at` before the upsert, or skip it because the same row is reused? Check whether anything reads a replaced listener's or job's `removed_at` (lifecycle UI, reconciliation).
- [ ] Not checked: whether any user-facing code path relies on "a DB failure fails registration". I found only the 068 statement of intent, no test pinning it beyond `_add_job`'s rollback.
- [ ] Count discrepancy: the research prompt said 21 `guard_await` sites; grep of `src/` finds 19 (`bus.py` 10, `scheduler.py` 2, `integration.py` 4, `service_calls.py` 2, `entity_data.py` 1). The issue's "19 methods" counts primaries only; the public surface including delegates is 41.

## Recommendation

**Option A, sketched before it is built.** The evidence that the await exists only for the DB round trip is Direct (specs 060, 068 and 071). The evidence that the await window keeps producing race bugs is Supported (#2829, #4214, #4804, and the rollback and phase re-check code). Peer evidence is uniform: no peer awaits registration or persists at registration, and HA's split is exactly sync registration plus awaited writes.

Option B is the wrong version of the idea. It repeats a design this repo already tried and removed, and today's CHECK constraint would drop the executions it orphans.

My confidence that A is better than C was Inferred because the write-queue lane was unprototyped. The 2026-12-20 spike retires that risk: a lane that never drops and preserves order costs about 30 lines on the real `WriteQueue`. Under a saturated queue, today's awaited registration is the path that stalls. What's left for the sketch is the id-allocation variant, which lane variant to use and how to bound it, the replace-path `removed_at`, and whether the Api guard stays.

### Suggested next steps

1. Prototype the non-droppable registration lane in `WriteQueue` and run it under a backlog: queue at `maxsize`, with a `submit()` waiting. That decides A versus C.
2. If it holds, `/mine-sketch` #4909 with decisions for A1 vs A2, the lane, the replace-path `removed_at`, the guard's fate for the Api methods, and the failure-mode reversal.
3. Settle #4909 before building #1331, and amend ledger 181's D3 pinned behavior accordingly.
4. Build a codemod for the `await` removal (tests, docs, examples, hautomate) rather than editing about 1,100 sites by hand.

## Sources

- HA core (dev): https://raw.githubusercontent.com/home-assistant/core/dev/homeassistant/core.py , https://raw.githubusercontent.com/home-assistant/core/dev/homeassistant/helpers/event.py
- AppDaemon (dev): https://raw.githubusercontent.com/AppDaemon/appdaemon/dev/appdaemon/adapi.py , .../appdaemon/state.py , .../appdaemon/scheduler.py , .../appdaemon/utils/threading.py ; https://github.com/AppDaemon/appdaemon/issues/921
- NetDaemon (main): https://raw.githubusercontent.com/net-daemon/netdaemon/main/src/Extensions/NetDaemon.Extensions.Scheduling/INetDaemonScheduler.cs , .../NetDaemonScheduler.cs , src/HassModel/NetDaemon.HassModel/Entities/Entity.cs
- pyscript (master): https://raw.githubusercontent.com/custom-components/pyscript/master/custom_components/pyscript/eval.py , .../global_ctx.py , .../decorators/state.py
