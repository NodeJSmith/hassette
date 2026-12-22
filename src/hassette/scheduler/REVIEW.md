# REVIEW.md — scheduler/

## Natural Key Consistency
A job row's natural key `(app_key, instance_name, job_name)` is the SQL unique
index in `src/hassette/migrations_sql/018.sql`, the `INSERT ... ON CONFLICT` upsert
in `src/hassette/core/telemetry/repository.py`, and the id-map key built by
`job_key()` in `src/hassette/core/registration_ids.py`. When any of these changes,
do the others still match? A mismatch hands a registration an id that isn't its row's.

## Collision Field Coverage
Bus and scheduler both use `if_exists` collision policies (`error`/`skip`/
`replace`). Does `Job.matches()` in `src/hassette/scheduler/classes.py` cover
every logical constructor/options field for jobs (trigger, group, jitter, args,
predicate), and does it stay aligned with `Job.diff_fields()`? On the bus side
both methods derive from `_CONFIG_MATCH_FIELDS` in
`src/hassette/bus/listeners.py` — does that table list every logical listener
option, or was a new option added without an entry?

## EntityTime Replace-on-Change
`_reschedule_entity_time_job()` replaces a job's pending run on every entity change, as Home
Assistant's time trigger does. Does a change try to keep a pending positive-offset run across
the entity rolling to its next time? The job stores one rounded run, so that rule has to guess
the run's occurrence from timestamps; it was tried and dropped (see
`design/research/2026-10-16-sun-relative-scheduling/prior-art.md`).

## EntityTime Registration-to-Listener Gap
`_add_job_and_watch_entity()` in `src/hassette/scheduler/job_management.py` registers
the job, then creates the entity watcher (a state-change listener, or an
attribute-change listener when `attribute=` is set), then re-reads the entity to close
the window. If the entity changes during the re-read and produces a `WAITING`
result while the job is already `SCHEDULED`, does `reschedule_job()` correctly
remove the heap entry?

## Removal Callback Identity Check
`Scheduler._on_job_removed()` in `src/hassette/scheduler/job_management.py`
identity-checks `self._jobs_by_name.get(job.name) is job` before popping, to
handle a stale job sharing its natural key. Does the bus `_on_listener_removed()` in
`src/hassette/bus/listener_registry.py` apply the same identity check, or does it pop
unconditionally by natural key?

## Execution Guard Drain Parity
The bus releases guards via `Listener.cancel()` → `invoker.release_guard()` in
`src/hassette/bus/listeners.py`. The scheduler releases guards in
`SchedulerService.remove_job()` / `remove_for_replace()` in
`src/hassette/core/scheduler_service.py`. Do both paths pass `pending_done` to
`ExecutionModeGuard.release()` / `release_keeping_caller()` in
`src/hassette/execution_mode.py` so parked dispatch futures resolve, or does one
subsystem skip them?
