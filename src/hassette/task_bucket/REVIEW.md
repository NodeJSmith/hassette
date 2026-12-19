# REVIEW.md — task_bucket/

## Failure Criterion
A bucket task's failure is reported only by the loop exception handler from
`make_exception_handler` in `src/hassette/task_bucket/task_bucket.py`, which asyncio calls when a
task whose exception nobody retrieved is garbage-collected. Does any change call `.exception()` or
`.result()` on a bucket task in a done callback, keep a finished task referenced, or log a task's
exception at the bucket? Each of those either reports a handled exception as a failure or hides an
unhandled one from the handler. Does `owning_bucket` still read the owner `TaskBucket.add` recorded on the task before the
context fallback? A weak mapping would be empty by the time the handler runs for a task collected through a cycle.

## Late Arrivals
Does `TaskBucket.add()` still log a WARNING for a task arriving after `mark_shutdown_stage_finished()`, and call
`task.cancel()` on it, so the body of a late task never runs? It must not raise (code that creates a task during
teardown can't handle an exception). Nothing sweeps late tasks later, and a running one could overlap the owner's
restart. `reset_for_restart()` only clears the flag.

## Root-Agnostic Loop Hooks
Do `make_task_factory` and `make_exception_handler` still name no `Hassette` (spec 179 D4)? The factory admits a
task only when its context names a bucket and otherwise defers to the factory it wraps; the handler reports only a
task with an owning bucket and otherwise defers to the handler it wraps. A hook that looked up "the current root"
would follow the globals' lifetime, not the running root's, and `install_loop_hooks` never removes them.
