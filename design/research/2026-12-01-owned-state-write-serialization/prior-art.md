---
topic: "Serializing writes to a second SQLite file of owned state beside a telemetry write queue"
date: 2026-12-01
status: Draft
---

# Prior Art: Serializing writes to an owned-state SQLite file

## The Problem

hassette's entity state moves to its own file, `hassette-state.db` (spec 164). Each write job commits to SQLite, updates the in-memory committed set, then bumps the revision and publishes. That sequence must not be torn when the caller is cancelled. The sketch first chose a per-store `asyncio.Lock` taken in the caller's task. Its challenge found three problems with that choice: a cancelled caller can tear the commit-then-memory sequence, nothing bounds the wait on a stalled fsync, and shutdown has no drain. The question is how comparable projects serialize writes to an owned durable file, and how much machinery they spend on those failure modes.

## How We Do It Today

`DatabaseService` has one write queue for `hassette.db` (`src/hassette/core/database_write_queue.py`). A single asyncio worker task drains `(coroutine, future)` pairs:

- `submit()` bounds the wait for a job to start (`write_submit_timeout_seconds`). Once a job starts, it runs to completion even if the submitter is cancelled, because the worker task owns it.
- `enqueue()` is fire-and-forget, used for telemetry.
- Shutdown drains the queue with a timeout.
- Heartbeat-based wedge detection sits on the queue's progress counter.

The queue's state lives on `DatabaseService` through `DatabaseWriteQueueMixin`. About 26 references in `core/` outside the module reach that state: the heartbeat, wedge detection and counters.

`IntegrationService.run_write` sends every entity job through `submit()` today, so entity writes are cancellation-safe now.

## Patterns Found

### P1. One serializer per store (thread or lock), never one shared across files
**Used by:** HA recorder (one thread/queue for recorder DB), HA Store (one lock per JSON file), AppDaemon (one RLock per shelf file), Node-RED (one promise chain per store).
**How it works:** each durable file owns its own write serialization; nothing in these projects routes writes for two different files through one worker. HA keeps recorder (SQLite/DB) and `.storage/*` files on entirely separate paths.
**Strengths:** a wedge on one file cannot stall another; matches option C.
**Weaknesses:** more workers/queues to shut down; HA's separation is also because the two kinds of data differ in volume/criticality, not evidence about two SQLite files specifically.
**Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/storage.py (l.338 `_write_lock`), recorder/core.py (l.186 `_queue`).
**Read:** HA recorder core.py (opened); HA storage.py (opened); AppDaemon utils/state.py (opened); Node-RED localfilesystem.js (opened). No project found that shares one writer across two DB files [no source found] - absence is search-based, not proof.

### P2. Single dedicated writer with a queue + fire-and-forget producers (decouples caller cancellation entirely)
**Used by:** HA recorder; aiosqlite per-connection thread (at the driver level).
**How it works:** producers enqueue a task object; the worker thread/task runs commit and post-commit work to completion regardless of who enqueued it. Callers do not await the result (recorder) or await a future whose cancellation does not affect the queued job (aiosqlite).
**Strengths:** the worker owns the whole "commit -> update memory -> publish" sequence, so caller cancellation cannot tear it; shutdown = enqueue stop sentinel and join. This is the shape of option C and of the existing hassette queue.
**Weaknesses:** HA's queue is unbounded and has no per-job timeout: a stalled fsync wedges the thread silently (only the backlog watcher notices, by size/memory). Shutdown drains by *discarding* pending items, which is wrong for owned durable state.
**Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/core.py (l.269 `queue_task`, l.466 `_async_close`).
**Read:** recorder/core.py (opened); aiosqlite/core.py (opened).

### P3. Lock in caller task + executor write, no shield (accepted limitation)
**Used by:** HA Store.
**How it works:** `async with self._write_lock: await executor(write)`. If the caller is cancelled mid-write the executor job still finishes (thread), but a cancellation can skip whatever the caller does after the write; HA keeps the "update in-memory" step BEFORE the write (`self._data` set first), which sidesteps the tear.
**Strengths:** trivial; fits JSON files whose in-memory copy is authoritative.
**Weaknesses:** order is memory-first, write-later, so a failed write leaves memory ahead of disk (acceptable to HA, not to commit-then-publish). No bounded wait; errors are logged and swallowed.
**Example:** storage.py `_async_handle_write_data` l.624-644.
**Read:** storage.py (opened).

### P4. Memory-authoritative cache with deferred/periodic flush (avoid the problem by weakening durability)
**Used by:** Node-RED (30 s default flush), HA RestoreState (15 min), AppDaemon "hybrid" (1 s), pyscript (via RestoreState).
**How it works:** writes mutate memory immediately; disk write happens later in a timer, with a final flush at shutdown. There is no commit-then-update ordering to protect.
**Strengths:** no stall on the hot path; cancellation cannot tear anything.
**Weaknesses:** crash loses the window; incompatible with synchronous=FULL "commit before ack" semantics.
**Example:** localfilesystem.js l.340-372; restore_state.py `STATE_DUMP_INTERVAL`.
**Read:** localfilesystem.js (opened); restore_state.py (secondary: grep only); AppDaemon state.py (opened).

### P5. `asyncio.shield` around a tracked task for must-finish sections
**Used by:** SQLAlchemy asyncio (shielded connection close/create, per issues #8145/#12710); recommended in async-concurrency guides.
**How it works:** `task = create_task(job); inflight.add(task); task.add_done_callback(inflight.discard); await asyncio.shield(task)`; add a done-callback that logs failure; wrap in `asyncio.timeout()` only to bound the *wait*, knowing the job continues.
**Strengths:** keeps the job inside the caller's code path; works without a queue.
**Weaknesses:** strong-ref bookkeeping required; shield + timeout abandons but does not stop; the cancelled caller's next statement can race the still-running shielded job (lattice ADR-0047's reason for rejecting it); CancelledError no longer means "did not happen". With a per-store lock the lock must be held by the inner task, not the caller, or two shielded jobs can overlap.
**Example:** https://github.com/sqlalchemy/sqlalchemy/issues/8145 ; https://async-concurrency.com/resilience-cancellation-error-handling/cancellation-patterns/using-asyncio-shield-to-protect-critical-sections/
**Read:** SQLAlchemy #8145 (opened issue thread; did not read merged code, secondary: issue comments); async-concurrency pages (opened). HA/AppDaemon/Node-RED: not used.

### P6. Run-to-completion-then-reraise (wait out the call inside the cancelled task)
**Used by:** lattice (ADR-0047).
**How it works:** run the DB call in its own task, `await` it in a loop catching CancelledError, and re-raise after it finishes.
**Strengths:** no race between the abandoned job and the caller's next statement; whole sequence stays in caller context.
**Weaknesses:** cancellation latency = fsync/lock stall; shutdown can hang unless bounded.
**Example:** https://lattice.alexnodeland.com/artifactr/adr/0047-cancel-safe-storage/
**Read:** secondary: exa highlight of the ADR (not the code).

### P7. Report outcome instead of preventing the tear
**Used by:** adorm (`CancellationOutcome`, `TransactionOutcome.UNKNOWN`); guide recommends idempotency key/outbox.
**How it works:** after cancellation the caller can ask whether the commit happened and reconcile.
**Strengths:** honest about the commit-cancel ambiguity.
**Weaknesses:** adds API surface; does not by itself keep memory/publish consistent.
**Example:** https://docs.velis.si/adorm/topics/cancellation.html
**Read:** secondary: exa highlight of docs.

## Anti-Patterns
- Awaiting `conn.commit()` and then mutating memory in the same coroutine, with no shield and no worker ownership. aiosqlite's queue means the commit survives cancellation while the memory update does not (aiosqlite/core.py `_execute`). Source: aiosqlite core.py (opened).
- Drain-and-discard shutdown (HA recorder `_async_close`) is fine for telemetry, wrong for owned durable state.
- Unbounded queue with only a size/memory watchdog (HA recorder): a stalled fsync is not detected by time.
- Shield without a held reference (GC can kill the job) and shield expecting the caller to see a faithful outcome.

## Emerging Trends
- Libraries are moving to explicit outcome reporting for cancelled commits (adorm) and to "run in own task, re-raise after" over bare shield (lattice) [small projects; not mainstream].

## Gaps
- No peer shares one writer across two DB files, and none has two SQLite files; HA's recorder DB vs `.storage` is the closest analogue, so P1 rests on "no counterexample found", not on a documented decision.
- No peer bounds a stalled fsync with a per-job timeout; I found no HA/AppDaemon/Node-RED issue or doc discussing the failure (searched code for timeout/shield around writes; recorder's only timeouts are DB lock/queue-flush ones, `DB_LOCK_TIMEOUT` l.1450, not opened in detail).
- NetDaemon v3+ has no persistent data store to read (v2 SaveData removed).
- SQLAlchemy shielding: read issues only, not the merged diffs.
- adorm/lattice are single-maintainer projects; read via search highlights only.

## Relevance to Us

- **One serializer per file is the peer norm (P1).** No peer routes two files' writes through one writer, so reusing `DatabaseService`'s queue for `hassette-state.db` would be hassette's own invention. Its concrete risk: a telemetry backlog from `enqueue()` storms delays entity commits until `submit()` times out, so `set()` fails for reasons unrelated to the entity file, and a wedge on either file is reported as a `DatabaseService` wedge.
- **A worker that owns the whole job (P2) is what prevents the tear,** and hassette already has a tested one. The recorder's unbounded queue and drain-and-discard shutdown are worse than hassette's queue: those are the parts to keep hassette's version of, not to copy from the recorder.
- **No peer bounds a stalled fsync per job.** hassette's bounded start wait and heartbeat already exceed the peers. A new store doesn't need to add more than those.
- **The per-store lock (P3) works for HA only because HA updates memory before the write.** hassette's commit-then-publish order rules that out.
- **Shield and run-then-reraise (P5, P6) are smaller,** but each needs strong-reference bookkeeping and a lock held by the inner task. That is a hand-rolled copy of what the worker queue already does.

## Recommendation

Give `hassette-state.db` its own single-worker write queue (P1 plus P2), built from hassette's existing queue rather than a new one. Extract the queue from `DatabaseWriteQueueMixin` into a standalone class: worker task, bounded `submit()`, `enqueue()`, bounded drain and close. Then `DatabaseService` and the state store each own an instance. That gives one implementation, per-file isolation, cancellation safety, a bounded start wait and a drain that doesn't discard. It costs a refactor of the telemetry queue's internals, covered by its existing tests.

If that refactor is too much for this change, the second choice is a minimal store-owned worker: an `asyncio.Queue` plus one task that awaits each job, with `close()` draining it under a timeout. Its weakness is that it copies part of the existing queue.

Reusing `DatabaseService`'s queue directly is the least code, but it is the only option no peer does, and it couples entity writes to telemetry load.

## Sources

1. **HA core `homeassistant/components/recorder/core.py`** (https://github.com/home-assistant/core/blob/dev/homeassistant/components/recorder/core.py) - code. **Opened: yes** (full file, grepped + read 371-412, 466-495).
   Takeaway: `Recorder(threading.Thread)` with ONE unbounded `queue.SimpleQueue`; every writer (states, events, statistics, purge, metadata updates) calls `queue_task(...)`. No per-caller lock, no caller-side wait: producers fire-and-forget. Backlog is watched by a timer (`_async_check_queue`); at max backlog AND low RAM it stops *recording* (drops new input) rather than back-pressuring. Shutdown (`_async_close`) drains the queue (discarding pending) and enqueues `StopTask`, then joins. Relevance: single serializer for all writers of one DB file; shows "unbounded queue + shed load at memory pressure + drain-and-stop at shutdown". It is one file, so it says nothing directly about two files.
2. **HA core `homeassistant/helpers/storage.py`** (https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/storage.py) - code. **Opened: yes** (lines 337-338, 517-560, 600-674).
   Takeaway: one `Store` per JSON file, each with its own `asyncio.Lock` (`_write_lock`) taken in the caller's task; the actual write is `async_add_executor_job` (thread). `async_save`/`async_delay_save` store the payload in `self._data` first, then write; a second concurrent writer finds `_data is None` and returns. Final write on stop via `EVENT_HOMEASSISTANT_FINAL_WRITE`; during stopping, saves are deferred to that listener. No `asyncio.shield`, no timeout on the executor job; write errors are caught and logged (`WriteError`). Relevance: this is option A (per-store lock) in the closest peer, and it is per-store, never shared across stores.
3. **HA core `homeassistant/helpers/restore_state.py`** (https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/restore_state.py) - code. **Opened: partial** (grepped: `STATE_DUMP_INTERVAL = 15 min`, `async_dump_states`, final-write listener at ~l.639). Takeaway: durable state is dumped periodically (15 min) plus once at final write, via Store. Durability is explicitly weak (crash loses up to 15 min). Relevance: shows peers accept a large loss window; not comparable to synchronous=FULL per-write durability.
4. **AppDaemon `appdaemon/state.py`, `appdaemon/utils/state.py`** (https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/utils/state.py) - code. **Opened: yes**.
   Takeaway: persistent namespaces are `shelve.DbfilenameShelf` subclasses (`PersistentDict`), one file per namespace, guarded by a `threading.RLock`. "safe" mode calls `sync()` inside `__setitem__` synchronously on the caller (blocks the event loop on disk); "hybrid" mode syncs once per second from `periodic_save`. Docstring in `add_persistent_namespace` says it must run in the event loop thread because shelve is not thread-safe. No queue, no cancellation handling, no timeout. Relevance: accepts the limitation entirely (sync I/O on the loop).
5. **Node-RED `localfilesystem.js` context store** (https://github.com/node-red/node-red/blob/master/packages/node_modules/%40node-red/runtime/lib/nodes/context/localfilesystem.js) - code. **Opened: yes** (lines 186-300, 340-372).
   Takeaway: a per-store promise chain (`this.writePromise = this.writePromise.then(flush)`) serializes flushes; memory cache is authoritative and written back on a `flushInterval` (default 30 s) timer; `close()` clears the timer and chains a final flush, returning `writePromise` so shutdown awaits it. Flush errors are caught and logged. JS has no cancellation, so the torn-by-cancel problem does not exist there. Relevance: serialization by promise chain = lock/queue in the owner's context; memory-first, disk-lazy.
6. **pyscript `state.py` / `__init__.py`** (https://github.com/custom-components/pyscript) - code. **Opened: partial** (grep). Takeaway: `state.persist` delegates to HA `RestoreState`; no own DB or write serialization. Relevance: none beyond "delegates to HA".
7. **NetDaemon** (https://github.com/net-daemon/netdaemon) - **Opened: yes (grep over repo)**. v3/v4 source contains no SaveData/GetData store (only MQTT entity manager and HA client). Treated as a gap: the v2 store was removed.
8. **aiosqlite `aiosqlite/core.py`** (https://github.com/omnilib/aiosqlite/blob/main/aiosqlite/core.py) - code. **Opened: yes** (lines 30-75, 148-162).
   Takeaway: one thread per connection draining a `SimpleQueue` of `(future, callable)`. `_execute` puts the callable on the queue and `await future`s. If the awaiting task is cancelled, the callable is already queued and STILL RUNS to completion in the worker thread (result delivery guarded by `set_result` checking `fut.done()`); only the caller's continuation (anything after `await conn.commit()`) is lost. So the SQL commit is cancellation-atomic, but "commit then update memory then publish" is not. Also: no timeout/interrupt on a stalled fsync; the queue is unbounded. Relevance: this is exactly the tear described in the brief (commit survives, in-memory update doesn't).
9. **aiosqlite issues** #259 "Connections not closing when async tasks are cancelled" (OPEN; maintainers' answer: handle CancelledError properly, reporter notes cancelled write tasks eventually locked the DB), #403, #74. https://github.com/omnilib/aiosqlite/issues/259 - **Opened: yes** (#259). Takeaway: cancellation behavior is a documented-by-issue pitfall, left to the caller. Pattern: accept/limit.
10. **SQLAlchemy #8145** "Async connections not returned to pool if task is cancelled" (CLOSED) https://github.com/sqlalchemy/sqlalchemy/issues/8145 - **Opened: yes** (body + last comments). Takeaway: suggested/adopted fix idiom is a strong-referenced task set plus `await asyncio.shield(task)` for close/terminate; related #12710 "add extra shielding to async connection create". Relevance: shield + tracked task set is the mainstream library answer for cleanup that must finish. Read as secondary for what was merged (only issue text read).
11. **async-concurrency.com, "Using asyncio.shield to Protect Critical Sections"** https://async-concurrency.com/resilience-cancellation-error-handling/cancellation-patterns/using-asyncio-shield-to-protect-critical-sections/ - blog/guide. **Opened: yes** (full text via exa). Takeaway: shield protects the inner task, not the caller; keep a strong reference (loop holds only weak refs); shield + timeout abandons the wait but work keeps running; shield the smallest atomic region; shield is not durable across process death.
12. **async-concurrency.com, "Making Database Transactions Cancellation-Safe"** https://async-concurrency.com/resilience-cancellation-error-handling/cancellation-patterns/making-database-transactions-cancellation-safe/ - blog/guide. **Opened: yes**. Takeaway: tested on asyncpg/Postgres: unshielded commit cancelled mid-flight rolled back; shielded commit completes but the caller still gets CancelledError, so CancelledError no longer implies "nothing happened"; recommends idempotency key or outbox for discoverable outcome.
13. **async-concurrency.com, "Asyncio Cancellation Patterns"** https://async-concurrency.com/resilience-cancellation-error-handling/cancellation-patterns/ - **Opened: partial** (exa highlight). Takeaway: wrap shielded finalizers in `asyncio.timeout()` so a stuck finalizer cannot hang teardown.
14. **lattice ADR-0047 "Cancel-safe storage"** https://lattice.alexnodeland.com/artifactr/adr/0047-cancel-safe-storage/ - design doc from a small project. **Opened: partial** (exa highlight of decision + options table). Takeaway: chose "run each DB call in its own task and wait it out, re-raising the cancellation after the call ends" over `asyncio.shield` because a shielded call outlives its cancelled task and the task's next statement can race it. Consequence recorded: cancellation waits as long as the DB/lock timeout allows.
15. **adorm "Cancellation"** https://docs.velis.si/adorm/topics/cancellation.html - library docs. **Opened: partial** (exa highlight). Takeaway: exposes `cancellation_outcome` / `Atomic.outcome` (COMMITTED / ROLLED_BACK / UNKNOWN) so callers can tell what a cancelled commit did. Small project, but the only one found that reports the tri-state outcome.
16. **refontelearning.com, asyncio.shield playbook** https://www.refontelearning.com/blog/python-asyncio-shield-cancellation-task-completion-validation - blog. **Opened: partial**. Takeaway only restates the documented contract (CancelledError at a shield boundary says nothing about the protected task's state; keep a strong reference). Low value.
