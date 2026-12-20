# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Registration racing app reconcile can be retired

Status: open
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
