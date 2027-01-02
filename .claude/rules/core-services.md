---
paths:
  - "src/hassette/core/scheduler_*.py"
  - "src/hassette/core/state_proxy*.py"
  - "src/hassette/state_manager/**"
  - "src/hassette/core/database/*.py"
  - "src/hassette/core/integration_store.py"
  - "src/hassette/core/runtime_query_service.py"
  - "src/hassette/core/web_api_service.py"
  - "src/hassette/clock.py"
  - "src/hassette/scheduler/**"
  - "src/hassette/core/integration_service.py"
  - "src/hassette/core/app_lifecycle/instances.py"
  - "src/hassette/web/routes/ws.py"
---

# Core Services — Internals

Invariants of the shared services behind the per-app handles. Startup order and readiness are in `core-startup.md`; lifecycle mechanics are in `resource-lifecycle.md`. The published overview is `docs/pages/internals/index.md`.

## Scheduler

`Scheduler` (`src/hassette/scheduler/scheduler.py`) inherits its `run_*` methods from `convenience.py` and its job tracking, removal and entity-time rescheduling from `job_management.py`. The tools that read its source name each module, and mostly pass silently when one is missing. When adding a mixin, update `scheduler_sources` in `codegen/src/hassette_codegen/sync_facade/generic.py`, `TARGET_FILES` in `tools/check_registration_signatures.py`, `EXTRA_PAGE_IDENTIFIERS` in `tools/docs/gen_ref_pages.py`, and the `generate_scheduler_sync_facade` and `check-registration-signatures` file patterns in `prek.toml`.

- `SchedulerService.serve()` is the only code that pops the heap (`pop_due_and_peek_next`). The test harness's manual clock wakes the same sleep, so jobs fire through the production loop. Don't add a second dispatch path for tests.
- The loop sleeps on `Clock.sleep_until()`, which returns after `MAX_SLEEP_SECONDS` (`clock.py`) at most, so `serve()` re-reads both clocks at least that often. A clock change or suspend therefore makes a time-of-day job late by one sleep at most. `kick()` (`scheduler_dispatch.py`) cancels the sleep on every enqueue or removal.
- The heap orders every job by wall-clock `fire_at`. Jobs that count elapsed time (`counts_elapsed_time()` in `triggers.py`: `After`, and `Every` without `start=`) also carry `_elapsed_due`, stamped by `ScheduledJobQueue.add()`, and `serve()` calls `correct_for_clock_change()` before each pop to move them back to it. Time-of-day jobs follow the clock and are never recomputed: after a backward change they wait for it to catch up, as Home Assistant's do, because recomputing could run a daily job twice.
- No catch-up: a job whose time passed while the loop was blocked fires once, and recurring triggers compute their next run from now. Jobs aren't rehydrated after a restart.
- `_jobs_by_id` is the authority for whether a job exists. Only jobs with a concrete next occurrence (`SCHEDULED`) sit in the heap; `waiting`, `completed` and `manual` jobs live only in the registry and stay listable, removable and submittable.
- Nothing new starts once a job's owner is stopping. `owner_stopping()` (`scheduler_dispatch.py`) gates enqueue and dispatch, and reads the `Scheduler`'s parent, because the `Scheduler` child begins its own shutdown only after the app's hooks have run. `can_start_run()` adds the `Scheduler` bucket's stage-finished flag, and gates `submit_job` and each run's start. Don't gate enqueue on that flag: it is still set while a restarted app's `on_initialize` registers its jobs.

## State cache

- `StateProxy` holds no bus subscription. `BusService.dispatch()` awaits `StateProxy.apply_state_change()` for each `state_changed` event before it starts any listener, which is what guarantees a handler sees its own event's state or newer. A raise there is logged and the event is still dispatched.
- A synchronization pass builds a candidate dict from `get_states_raw()`, applies the events journaled during the fetch on top, then swaps it in whole, so fetched data never overwrites a newer event. A disconnect cancels the pass and marks the cache stale (unavailable if the first full snapshot never landed); event intake and the WebSocket observers stay registered across it.
- `StateProxy` never edits a stored state dict; every event, fetch and harness seed stores a new one, and `delete_entity` drops its entry (`evict_deleted_entity`) ahead of the removal event. A `set_state` reply is never stored. A write marks its entity before it is sent (`note_write_sent`, also called by `delete_entity`), and the mark lifts when the cache holds an entry at least as new as HA's reply (`note_own_write` records the reply's `last_updated`, and only for the entity's latest write: each `note_write_sent` returns its own `PendingWrite`, so a superseded reply changes nothing). `get_fresh_state` misses while the mark stands, so a write made before the previous write's event lands, or after one that raised with an unknown outcome or got an unusable reply, reads the entity first. Marks are never popped on delete or removal (only cleared on shutdown): a removal event can land after later writes recreated the entity, and a recreated entity's events carry a newer `last_updated`. The cost is one small entry per entity this process has ever written or deleted; popping one safely needs ordering rules this design exists to avoid. `DomainStates._validate_or_return_from_cache()` relies on that: same object means same content, and a different object is compared by value before revalidating. Don't key the model cache on `last_updated` or `context_id` (seeds can share a timestamp; HA reuses one context per cause).

## Database

- Each SQLite file has exactly one writer: a `WriteQueue` drained by one worker. `hassette.db` belongs to `DatabaseService`; `hassette-state.db` has its own queue in `IntegrationService`'s store, so a stall on one never blocks the other. `hassette-auth.db` is the exception: the server writes it through `AuthStore`'s lock, and `hassette account` writes it from its own process. `WriteQueue` (`database/write_queue.py`) is a FIFO (`WriteFifo`) with three admission paths: `submit()` (awaited write) and `enqueue_never_drop()` (fire-and-forget, used by listener and job registration rows) join the FIFO at the call even past its capacity, so no write overtakes an earlier one; `enqueue()` is the only path that drops, and only when the FIFO is full. Don't reintroduce waiting for space in `submit()`: it lets later writes overtake earlier ones. `hassette.db`'s reads go through a separate `query_only` connection.
- `hassette.db` is telemetry and may be recreated. Its migrations (`database/migration_runner.py`) run one numbered `.sql` file per `BEGIN IMMEDIATE` transaction, with `PRAGMA user_version = N` as its last statement, so a crash resumes at the failed file. A fresh database sets `auto_vacuum` on its own connection first, because the pragma can't change inside a transaction. `DatabaseService.handle_schema_version()` decides what an older, unversioned or newer on-disk version does. A newer file, or one SQLite reports as damaged while it is migrated, connected or probed, is set aside (`set_database_aside()`), and startup goes on with a new one. Damage the startup cleanup runs into is only logged.
- `hassette-state.db` is owned state and is never deleted, moved or recreated. It keeps its own schema; a newer or unreadable file raises `StoreRefusedError` and fails only the affected instances (`integration_store.py` module docstring). Don't carry `hassette.db`'s recreate behavior over to it. `hassette-auth.db` is owned state too, and shares the open/check/refuse flow (`utils/owned_file.py`).
- Retention and the size failsafe are table-driven by `RETENTION_TABLES` (`database/retention_targets.py`). The startup catch-up is time-bounded and commits per batch, so a cut-off pass resumes in `serve()`.

## Web layer

- `RuntimeQueryService` sends every WebSocket message through one synchronous `put_to_clients()`. Each client has a bounded queue (`WS_CLIENT_QUEUE_MAX`); a full queue or a send that stalls unregisters the client and closes its socket, and the client refetches on reconnect. Never block a broadcast on a slow client.
- App status and declared-entity state skip the bus: their writers call `publish_app_status()` / `publish_entity_state()` directly so clients receive them in write order.
- `WebApiService` runs uvicorn with `lifespan="off"` and shields `server.shutdown()` on cancellation.
