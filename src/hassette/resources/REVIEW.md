# REVIEW.md — resources/

## Lifecycle Reentry Coverage
`reject_lifecycle_reentry()` in `src/hassette/resources/lifecycle.py` checks
`current_task` against `_init_task`, `_shutdown_task`, and `_shutdown_body_task`.
Does this catch a lifecycle hook that spawns a new task (via `task_bucket.spawn()`)
which then calls back into `initialize()` or `shutdown()` on the same resource?
That spawn runs in a different task, so the direct task check would miss it.

## Force-Terminal Outcome Storage
`_force_terminal()` in `src/hassette/resources/base.py` stores a shutdown outcome
before cancelling `_shutdown_task`. The coordinator cannot store
an outcome before the shutdown work that produces it. Does `_force_terminal()`
always store its outcome before issuing the cancellation, and does the
coordinator merge against that outcome rather than assuming it owns all storage?

## Shutdown Outcome Merge Order
`merge_outcomes()` in `src/hassette/resources/shutdown_outcome.py` keeps the worst
result and the first reason recorded at it, so it is intentionally non-commutative.
Does a new merge site pass the outcome whose reason should win first (a stored
outcome before later evidence, children in shutdown order), and does every
producer of a non-`DONE` result give it a reason naming the resource and step?

## One Reporter per Failure Path
`deliver_failure()` in `src/hassette/core/failure_report.py` logs every call; nothing
de-duplicates, and its module docstring states the rule that keeps each failure at one
report. Does a changed catch report an exception it received from another lifecycle
operation (a child's `initialize()`, a `shutdown()` call, the task `start()` returns),
which that operation already reported? Does a catch now cover both the resource's own
steps and such a call, so one of them is either reported twice or not at all? Does a
new `raise` in a lifecycle front door report before raising, and does a new
`handle_failed()`/`handle_crash()` caller report first (they transition status, and report only a
failure building or sending their own status event)?

## Implicit Task Creation After the Root's Task-Cancel Stage
At exit the root's task-cancel stage has finished and its TaskBucket is the loop's
task-factory fallback, so a task created through the loop with no bucket in context
lands in a stopped owner's bucket with a WARNING (see `create_lifecycle_task()` in
`src/hassette/resources/lifecycle.py`). Does code that
runs in a shutdown hook or a root exit stage call `asyncio.gather()` on bare
coroutines instead of wrapping each one in `create_lifecycle_task()`, or bound a wait with
`asyncio.wait_for()` (which creates a task for a zero or negative timeout) instead of
`asyncio.timeout()`?
