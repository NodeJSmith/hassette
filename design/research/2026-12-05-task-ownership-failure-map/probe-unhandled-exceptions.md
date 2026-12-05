# Can a done-callback tell "exception retrieved" from "nobody retrieved"?

Bottom line: yes, with public API only. Do not call `.exception()` in `TaskBucket._done`. Install a loop
exception handler and let asyncio's own "Task exception was never retrieved" report be the signal. It is correct
in every scenario on 3.11.15 and 3.14.5, and it also stops `_done` from silencing asyncio's report. The cost is
timing: it fires when the task is garbage-collected, not when the task finishes.

Python: 3.11.15 and 3.14.5 (bare, `-I`); anyio 4.14.2 via `uv run --no-project --with anyio==4.14.2`.
Repo not touched. Everything is in this directory.

## What was mirrored
`probe.py` builds a fresh loop per (candidate, scenario) with a task factory that creates `asyncio.Task`,
registers it in a strong set, adds `set.discard` as the first done callback (as `TaskBucket.add` does), then a
candidate-specific callback. gc is disabled during a run (so refcounting alone is measured), then
`gc.collect()` is called at the end to separate "fired on refcount" from "fired only at a GC". `k_auto` runs with
gc enabled and allocation churn. "+Nt" means N loop turns after the exception was raised (a done callback is
always +1t). Ground truth is asyncio's own semantics: report iff nobody retrieved.

## Candidates
- baseline: current `_done`, `task.exception()` immediately.
- c1_strong: no `.exception()`; `loop.set_exception_handler`; bucket drops its reference in the discard
  callback (strong set, hassette shape). Signal = handler call.
- c1_weak: same with a WeakSet. c1_nodiscard: strong set never discarded (negative control for a lingering ref).
- c2_N: done callback defers N loop turns (`call_soon`), reads `Task._log_traceback` (PRIVATE); if True, logs and
  calls `.exception()` (so no double report). N = 0, 1, 3, 10.
- c3_del: `asyncio.Task` subclass via the factory. Overrides `exception()`, `result()`, `__await__` to set a
  `retrieved` flag; `__del__` logs if done, not cancelled and not retrieved, then calls `asyncio.Task.__del__`
  if it exists. Public API only.
- c3_defer3: same subclass, flag checked after 3 loop turns instead of at `__del__`.

## Scenarios (expected unhandled in brackets)
a fire-and-forget raise [a]; b await + catch []; c `gather(return_exceptions=True)` []; d `gather` without it,
first error propagates, second raises 2 turns later []; e `wait_for` (inner task exists on 3.11 only) [];
f `TaskGroup` with 2 failing children []; g awaited 5 turns after it failed []; h anyio task group, 2 failing
children []; i `asyncio.wait` and result never fetched [i]; j `asyncio.wait` then `.result()` caught []; k
fire-and-forget whose coroutine holds a reference cycle through its own task (`current_task()` in a local) [k];
l fire-and-forget, owner keeps a reference for 10 turns then drops it [l]; k_auto = k with gc enabled and churn.

## Matrix
Both interpreters gave identical results unless noted. "ok(none)" = correctly silent. Full per-cell output:
`matrix.md`.

| scenario | baseline | c1_strong / c1_weak | c1_nodiscard | c2_0 | c2_1 | c2_3 | c2_10 | c3_del | c3_defer3 |
|---|---|---|---|---|---|---|---|---|---|
| a fire-and-forget | ok +1t | ok +1t (weak +0t) | MISSED | ok +1t | ok +2t | ok +4t | ok +11t | ok +1t | ok +4t |
| b await+catch | FALSE+ | ok | ok | FALSE+ | ok | ok | ok | ok | ok |
| c gather return_exc | FALSE+ x2 | ok | ok | FALSE+ x2 | ok | ok | ok | ok | ok |
| d gather, first error | FALSE+ x2 | ok | ok | FALSE+ x2 | ok | ok | ok | ok | ok |
| e wait_for | FALSE+ (3.11 only) | ok | ok | FALSE+ (3.11 only) | FALSE+ (3.11 only) | ok | ok | ok | ok |
| f TaskGroup | FALSE+ x2 | ok | ok | FALSE+ x2 | ok | ok | ok | ok | ok |
| g awaited 5 turns late | FALSE+ | ok | ok | FALSE+ | FALSE+ | FALSE+ | ok | ok | FALSE+ |
| h anyio TG | FALSE+ x2 | ok | ok | FALSE+ x2 | ok | ok | ok | ok | ok |
| i asyncio.wait, ignored | ok +1t | ok +2t | MISSED | ok +1t | ok +2t | ok +4t | ok +11t | ok +2t | ok +4t |
| j asyncio.wait, result() | FALSE+ | ok | ok | FALSE+ | FALSE+ | ok | ok | ok | ok |
| k cycle via own task | ok +1t | DELAYED: gc.collect only | MISSED | ok +1t | ok +2t | ok +4t | ok +11t | DELAYED: gc.collect only | ok +4t |
| k_auto (gc on, churn) | ok +1t | 3.11 +1t, 3.14 +8t | MISSED | ok +1t | ok +2t | ok +4t | ok +11t | 3.11 +1t, 3.14 +8t | ok +4t |
| l owner holds ref 10 turns | ok +1t | ok +9t (when ref dropped) | MISSED | ok +1t | ok +2t | ok +4t | ok +11t | ok +9t | ok +4t |

Notes on the cells:
- baseline: every awaited/gathered/grouped failure is a false positive (b-h, j). In a, i and k its `.exception()` call means asyncio's own
  report never fires (handler channel was empty in every baseline run); that is effect (2).
- c2 and c3_defer3 are always +N turns late, and any retrieval after the check is a false positive
  (g for N<10, e on 3.11 for N<3, j for N<3). There is no right N: an awaiter that checks later than N is still
  a false positive. c2 reads private `_log_traceback`.
- c1 cells report at the moment the last reference dies. `l` shows the cost of a lingering reference: the report
  waits for the owner. `c1_nodiscard` shows a bucket that never drops its reference reports nothing, so the
  discard callback matters (hassette already has it).
- c3_del matches c1 on timing and correctness but is more machinery and overrides three methods.
  c3_defer3 has the same timing flaws as c2 without private state.
- `dup` count (a second report for the same tag) was 0 in every run. No candidate produced a stray
  report from the handler besides the intended one (the `[asyncio also reports ...]` annotation in
  `matrix.md` never appears).

## What the handler receives (`info.py`, `info.out`)
Same on 3.11 and 3.14:
- `ctx` keys: `message` ("Task exception was never retrieved"), `exception` (the original exception, traceback intact),
  `future` (the Task, not under a `task` key). `source_traceback` is added only in debug mode.
- `task.get_name()` works. A `WeakKeyDictionary` task -> owner lookup still hits at handler time (weakrefs are
  not yet cleared when the finalizer runs), so a bucket-name side table is possible on 3.11.
- `Task.get_context()` exists only on 3.12+, so "the context" is not available from the task on 3.11.
- Debug mode: same results as non-debug in all 52 cells checked per interpreter (`dbg-*.json`, candidates baseline, c1_strong, c2_3,
  c3_del; scenario h was skipped because that run used the bare interpreters), plus `source_traceback` in ctx.

## Recommended mechanism
c1_strong: remove the `exception()` call from `_done`, keep the discard callback (it is what lets the task be
freed), and install a loop exception handler that, for contexts whose `future` is an `asyncio.Task` and which carry
`exception`, logs "task crashed" with the bucket's name and calls the exception recorders. Public API only:
`loop.set_exception_handler`, the documented context keys `exception` / `future`, `Task.get_name()`. It relies on
asyncio's behaviour of reporting an unretrieved exception from the Task finalizer; the message text is not
needed, key off `ctx["future"]` being a Task and `ctx["exception"]`.

Fallback if prompt reporting is required: c3_del (Task subclass) is also public-only and reports at the same
moment, so it gains nothing over c1. c2 is the only one that reports promptly on a held reference, and it needs
a private attribute and is wrong for late retrieval.

Uses private state: c1 no, c3 no, c2 yes (`Task._log_traceback`).

## Caveats
- Timing is GC timing. With no cycle and the bucket dropping its reference in the discard callback, the
  report fires on the same loop turn (+0 to +2t). Any other strong reference delays it until that reference
  goes (`l`), and a reference cycle through the task delays it until the cyclic GC runs (`k`: only on
  `gc.collect()`; `k_auto` with churn: 1 to 8 turns here, but only because the young generation was collected;
  an older-generation cycle can wait much longer. Not measured).
- Typical cycle source: the coroutine's frame holds the task or the owner that holds the task (`self._task = ...`),
  and the exception's traceback holds the frame. Fire-and-forget tasks in a bucket normally avoid that.
- The handler runs inside a finalizer on whatever thread drops the last reference, usually the loop thread.
  Anything it does has to be cheap and must not raise. It cannot await.
- Recorders that need `(task, exc)` at completion time (the test harness drain) will not see the exception until GC;
  c1 does not fit them unless they trigger `gc.collect()` after dropping references.
- Exceptions still pending at interpreter/loop shutdown are reported only if the finalizer runs; nothing in
  c1 flushes tasks that are still referenced at exit.
- `asyncio.wait` that never fetches results is correctly reported (i). Retrieval by `gather` on children is correct
  even when the first error hides the others (d).
- Subclass cost (`perf.out`, 50k trivial tasks, best of 5, us/task, 3.11 / 3.14): default C Task 4.52 / 2.48; plain factory
  4.68 / 2.81; subclass with `exception`/`result` overrides 4.77 / 3.15; plus `__await__` override 5.19 / 3.01;
  plus `__del__` 5.86 / 3.51; pure-Python `_PyTask` 8.13 / 6.50. Roughly +0.3 to +1.3 us per task; the subclass
  is still a C-Task subclass, not the slow path.
- Subclass override gaps: `await task` bypasses `Task.result()` (C fast path), so `__await__` must be overridden to
  see it; awaiter cancelled at the same moment the task finishes can mark it retrieved by mistake.
- `sys.unraisablehook` is not involved: the "never retrieved" report goes through `loop.call_exception_handler`.
- Not covered: eager task factories (3.12+ `eager_task_factory`), `asyncio.Runner` signal handling, tasks
  created from other threads.

## Re-run
Everything: `probe/run_all.sh` in this directory. Individually, from `probe/`:

```
P311=/home/jessica/.local/bin/python3.11
P314=/home/jessica/.local/share/uv/python/cpython-3.14-linux-x86_64-gnu/bin/python3.14
$P311 -I probe.py out-3.11.json            # all candidates x all scenarios (h skipped: no anyio)
$P314 -I probe.py out-3.14.json
uv run --no-project --with anyio==4.14.2 --python $P311 python -I probe.py outh-3.11.json all h
uv run --no-project --with anyio==4.14.2 --python $P314 python -I probe.py outh-3.14.json all h
python3 -I matrix.py matrix.md out-3.11.json out-3.14.json outh-3.11.json outh-3.14.json
PROBE_DEBUG=1 $P311 -I probe.py dbg-3.11.json baseline,c1_strong,c2_3,c3_del all   # debug mode
$P311 -I info.py ; $P314 -I info.py        # handler context contents
$P311 -I perf.py ; $P314 -I perf.py        # Task subclass cost
```
