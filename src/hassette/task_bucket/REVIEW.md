# REVIEW.md — task_bucket/

## Failure Criterion
A bucket task's failure is reported only by the loop exception handler from
`make_exception_handler` in `src/hassette/task_bucket/task_bucket.py`, which asyncio calls when a
task whose exception nobody retrieved is garbage-collected. Does any change call `.exception()` or
`.result()` on a bucket task in a done callback, keep a finished task referenced, or log a task's
exception at the bucket? Each of those either reports a handled exception as a failure or hides an
unhandled one from the handler.

## Late Arrivals
Does `TaskBucket.add()` still track (and only WARN about) a task arriving after
`mark_shutdown_stage_finished()`? A bucket must never refuse or cancel a task at admission: code that
creates a task during teardown would get an exception or a cancellation it can't expect. Leftovers are
cancelled by `_run_post_hook_shutdown_stage()` once the owner's children have stopped, or, arriving after
that, by `reset_for_restart()` when the owner's next initialization is accepted.
