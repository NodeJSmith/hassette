# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An embedder's task factory never sees Hassette's own tasks

Status: open
Recorded: 2026-12-19 (4881)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/task_bucket/task_bucket.py

Issue:
`make_task_factory` calls the previously installed factory only when `CURRENT_BUCKET` is unset. Tasks created inside a bucket context are built as plain `asyncio.Task`, so an embedder's eager, tracing or context-propagating factory never runs for them.

Why deferred:
Unchanged from main, rare (needs an embedder with its own factory), and the consequence is missing instrumentation, not data loss. Routing every framework task through a foreign factory risks non-Task results or eager execution before bucket admission.

Recommended follow-up:
If an embedder needs it, build bucket tasks through `previous` when one exists and admit the result when it is an `asyncio.Task`.

Acceptance criteria:
- A test installs a recording factory before `bind_loop()` and sees it called for a task spawned through a `TaskBucket`.

## KI-002: `install_loop_hooks` re-wraps when a wrapper sits over Hassette's hooks

Status: open
Recorded: 2026-12-19 (4881)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/task_bucket/task_bucket.py

Issue:
The "already installed" check reads only the loop's current factory and exception handler. A third-party wrapper installed after Hassette's hides the marker, so each later `bind_loop()` on that loop wraps again and the chain grows one layer per harness start on a session-scoped loop.

Why deferred:
Needs a specific setup no known suite uses; the fix adds process-wide state (a registry of hooked loops).

Recommended follow-up:
If a downstream suite reports deep task-factory recursion on a shared loop, record hooked loops (a `WeakSet`) and add an idempotence test.

Acceptance criteria:
- Calling `install_loop_hooks` repeatedly on a loop whose hooks were wrapped by another factory leaves exactly one Hassette layer.

## KI-003: A thread reading the current root as the last root exits can get `IndexError`

Status: open
Recorded: 2026-12-19 (4881)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/context.py

Issue:
`get_hassette()` and `try_get_hassette()` test `_active_roots` and then index it. A worker thread (a sync handler outliving its root) can run between those two reads while `use_hassette`'s exit empties the list, and get `IndexError` instead of `None` or `HassetteNotInitializedError`.

Why deferred:
Needs a narrow interleaving at shutdown, and it fails loudly rather than silently.

Recommended follow-up:
Read the list once: `try: return _active_roots[-1] except IndexError: ...` in both functions.

Acceptance criteria:
- Both accessors read `_active_roots` exactly once per call.

## KI-004: Harness `stop()` after a failed restart re-runs the previous root's shutdown

Status: resolved
Resolved: PR #4897 review round 1. The harness is now single-use (a second `start()` raises), so no restart path exists; `start()` also builds its exit stack locally and commits it only after startup succeeds.
Recorded: 2026-12-19 (4881)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness.py

Issue:
`start()` assigns `_root_scope` before `use_hassette(self._build_root)` enters. When the build raises on a restart, `_hassette` still names the previous, stopped root, so `stop()` calls its (idempotent) `shutdown()` again and runs `collect_unretrieved_task_failures()`, which can attribute stray failures to the new attempt.

Why deferred:
Rare (a restart whose root build raises), and the repeated shutdown returns the stored outcome.

Recommended follow-up:
Enter `use_hassette` on a local `ExitStack` and store it on `_root_scope` only after the build succeeded.

Acceptance criteria:
- A test restarts a harness with a build that raises, then calls `stop()`, and the previous root's `shutdown()` isn't called again.

## KI-005: Harness starts and `create_core` leave the `hassette` logger changed for the process

Status: open
Recorded: 2026-12-19 (4881)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness.py
- src/hassette/server.py
- src/hassette/logging_.py

Issue:
`HassetteHarness.start()` sets the `hassette` logger's `propagate = True` with no restore, and `create_core`'s `enable_basic_logging` sets it `False` and attaches handlers that nothing removes on exit. In-process restarts and processes that mix a harness with `create_core` see propagation flip and handlers accumulate.

Why deferred:
Pre-existing on main (the branch moved it), rare, and log-only.

Recommended follow-up:
If an embedder restarting Hassette in-process reports duplicated log output, snapshot `propagate` and handlers on enter and restore them on exit.

Acceptance criteria:
- Running `create_core` twice in sequence in one process leaves one Hassette stream handler on the `hassette` logger.
