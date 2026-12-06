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
`task.cancel()` on it unless it is the task factory's no-context fallback admission (`fallback=True`), so the
body of a task its own context chose never runs? It must not raise (code that creates a task during teardown
can't handle an exception). Cancel only where a restart can happen: nothing sweeps late tasks later, and a running
one could overlap the owner's restart. The root bucket never restarts in-process, so a fallback arrival there only
warns; cancelling it would hand library tasks created at exit (uvicorn, anyio, aiohttp) an unasked-for
`CancelledError`. `reset_for_restart()` only clears the flag.
