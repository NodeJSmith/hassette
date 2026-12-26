# REVIEW.md — resources/

## Lifecycle Reentry Coverage
`reject_lifecycle_reentry()` in `src/hassette/resources/lifecycle.py` checks
`current_task` against the resource's lifecycle tasks, and `owns_task()` checks it against
the task buckets of the resource and its descendants. Does the change add a way for a
resource's work to run on a task neither check sees (a lifecycle task awaited by a
handler, a bucket no descendant holds), or make a shutdown cancel a bucket that
`owns_task()` doesn't walk?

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

## One Report per Failure
`deliver_failure()` in `src/hassette/resources/failure_report.py` logs every call and
de-duplicates by type only: a `ResourceFailedError` was reported where it was raised and
gets one WARNING. Its module docstring states the rule. Does a new lifecycle operation
that fails report the failure and then raise `ResourceFailedError` chained from it, in
the same place (as `fail_attempt()`, `refuse_restart()` and the shutdown coordinator
do), rather than re-raising the original for a later catch to trust by position? Does a
changed catch around a resource's own work report it exactly once? Does a new record or
reason site that names an exception's type or message go through `unwrap_failure()` (or
a helper that calls it), so a wrapped failure records its root? Does a new
`handle_failed()`/`handle_crash()` caller report first (they transition status, and
report only a failure building or sending their own status event)?

## Implicit Task Creation After the Root's Task-Cancel Stage
A resource's shutdown hooks run before its task-cancel stage, so a task a hook creates lands in a live
bucket and is cancelled at that stage. Work that runs after the stage, such as the root's exit stages, still has
the resource's TaskBucket in context, so a task it creates through the loop lands in a stopped bucket, which logs a WARNING and cancels it before it runs (see `create_lifecycle_task()` in
`src/hassette/resources/lifecycle.py`). Does code that
runs in a root exit stage or after a task-cancel stage call `asyncio.gather()` on bare
coroutines instead of wrapping each one in `create_lifecycle_task()`, or bound a wait with
`asyncio.wait_for()` (which creates a task for a zero or negative timeout) instead of
`asyncio.timeout()`?
