# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Registration racing app reconcile can be retired

Status: resolved (#4913) — the database wait now runs before the live ids are collected, so nothing yields to
the event loop between collecting them and queueing the reconcile write
Recorded: 2026-12-20 (4909)
Source: pre-commit-review
Reason not fixed now: out-of-scope
Affected files:
- src/hassette/core/app_lifecycle_registrations.py
- src/hassette/core/command_executor.py

Issue:
After an app initializes, its live listener and job ids are snapshotted and then passed to
`CommandExecutor.reconcile_registrations`, which awaits database readiness before submitting the
reconcile. A listener or job registered by the same app between the snapshot and the reconcile write
(for example from a task the app spawned in `on_initialize`) isn't in the snapshot, so its row is
retired (`retired_at`/deleted) while the registration keeps running. Its executions then point at a
retired row.

Why deferred:
The window is identical on `origin/main` (the snapshot-then-submit sequence predates this change), so
it isn't a regression of the sync-registration work, and closing it needs a decision on reconcile
semantics (snapshot inside the write, or a generation fence), outside the ratified decisions.

Recommended follow-up:
Take the live-id snapshot inside the queued reconcile write (or fence it by registration generation)
so a registration issued before the reconcile write runs is always counted as live.

Acceptance criteria:
- A test that registers a listener between the snapshot and the reconcile write sees the listener's
  row stay live.

## KI-002: A removal from a worker thread can time out and leave the listener or job live

Status: open
Recorded: 2026-12-20 (4909)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/task_bucket/task_bucket.py
- src/hassette/bus/bus.py
- src/hassette/scheduler/scheduler.py

Issue:
`remove_listener` / `remove_all_listeners` / `remove_job` / `remove_all_jobs` called from a worker thread hop onto the
loop through `run_callback_sync` with `lifecycle.run_sync_timeout_seconds`. If the loop is blocked past that, a call the
loop hasn't started is withdrawn: the thread gets `TimeoutError` and the listener or job stays live.

Why deferred:
The user accepted it at the ship-time challenge (Finding 6). The thread learns the truth from the exception, and
dropping the timeout for removals would bring back the hang-on-a-dead-loop that D11 rejected.

Recommended follow-up:
Revisit only if apps are seen swallowing that `TimeoutError` from a removal; then drop the timeout for removal hops.

Acceptance criteria:
- A removal from a worker thread applies even when the loop is blocked past the timeout, or the choice is re-ratified.

## KI-003: The registration id map is never pruned

Status: open
Recorded: 2026-12-20 (4909)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/registration_ids.py

Issue:
`RegistrationIds.listener_ids` / `job_ids` hold one entry per natural key ever registered in the process (plus every
key loaded at startup). Retention and reconcile delete rows but the map keeps their keys, so apps that generate
listener or job names (embedding an entity or timestamp) grow it for the process lifetime.

Why deferred:
The user accepted it at the ship-time challenge (Finding 8); D1 and D8 ratified no pruning, and the cost is a few
hundred bytes per distinct name at this project's scale.

Recommended follow-up:
If an app is seen generating unbounded names, prune map entries (not the counter) when retention or reconcile deletes
their rows.

Acceptance criteria:
- Map size stays bounded by live and undeleted keys under an app that generates names.
