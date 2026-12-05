# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: One failure path can have several reporters, so the channel de-duplicates per exception object

Status: filed (#4660)
Recorded: 2026-12-05 (sketch-stucture-gaps)
Source: ship-challenge
Reason not fixed now: out-of-scope
Affected files:
- src/hassette/core/failure_report.py
- src/hassette/resources/lifecycle.py
- src/hassette/core/app_lifecycle_instances.py

Issue:
A lifecycle failure reaches several observers (the coordinator task's done-callback, the shielded joiner, `AppLifecycleInstances`' `except`), so `deliver_failure` marks each exception object and drops later reports of it. Peers (asyncio, trio/anyio, Home Assistant) give each failure path exactly one reporter instead. The mark is now scoped to the reporting `Hassette` (ship challenge Finding 6), which fixes the cross-test false pass, but a later reporter's note is still dropped when an earlier one won.

Why deferred:
Giving each path one reporter means restructuring lifecycle reporting around the `asyncio.shield` fan-out, which reopens D5 and the lifecycle task design; the user chose the scoped mark for this PR plus a follow-up.

Recommended follow-up:
Redesign lifecycle failure reporting so each failure path has exactly one reporter by construction, then delete the reported-mark.

Acceptance criteria:
- `_REPORTED_ATTR` and its check are gone from `failure_report.py`.
- A failing `on_initialize` still produces exactly one ERROR, with the reporting site's note.

## KI-002: The late-arrival WARNING isn't paced

Status: open
Recorded: 2026-12-05 (sketch-stucture-gaps)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/task_bucket/task_bucket.py

Issue:
`TaskBucket.add` logs one WARNING per task arriving after its owner's shutdown stage. A stopped owner that keeps receiving spawns in a loop (a timer or debounce re-arming through `spawn`) would log one per task.

Why deferred:
The main repeat source, error handlers spawned into a stopped bucket, was removed at its cause (ship challenge Finding 2); no other repeat source is known.

Recommended follow-up:
If repeated late-arrival WARNINGs show up in logs, pace them per bucket with `WarnPacer`.

Acceptance criteria:
- A burst of late arrivals into one bucket logs a bounded number of WARNINGs.

## KI-003: The root's looping cancel stage can use its whole budget against a child that keeps creating context-less tasks

Status: open
Recorded: 2026-12-05 (sketch-stucture-gaps)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/base.py

Issue:
The root bucket is the task factory's fallback, and its cancel stage runs before the root's children stop. A child that keeps creating tasks with no bucket context during shutdown makes the root stage cancel again until `task_cancellation_timeout_seconds` runs out, slowing a healthy exit.

Why deferred:
Shutdown stays bounded, no such child is known, and the stage-duration DEBUG line shows a slow stage.

Recommended follow-up:
If a slow root stage is seen, find the child creating context-less tasks and give it a bucket context, or cap the stage's re-cancel passes.

Acceptance criteria:
- A clean exit's root task-cancel stage finishes well within its bound.

## KI-004: `gc.collect()` on every harness exit is unmeasured

Status: open
Recorded: 2026-12-05 (sketch-stucture-gaps)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness.py

Issue:
`collect_unretrieved_task_failures` runs a full `gc.collect()` in every `HassetteHarness.stop`, a per-test cost that grows with the process heap.

Why deferred:
It costs time but not correctness, and nothing indicates the cost is material for hassette's users.

Recommended follow-up:
If a user reports slow harness exits on a large suite, measure the collection's cost and consider a generation-limited collection.

Acceptance criteria:
- Harness exit time measured on a large-heap suite, with the collection's share known.

## KI-005: A lifecycle task's unretrieved failure is attributed to its creator's bucket

Status: open
Recorded: 2026-12-05 (sketch-stucture-gaps)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/lifecycle.py
- src/hassette/task_bucket/task_bucket.py

Issue:
Tasks from `create_lifecycle_task` bypass the task factory and copy the creator's context, so if one ended with an exception nobody retrieved, the loop handler would attribute it to the creator's bucket rather than the resource it serves, and the harness's app-or-not decision would follow that owner.

Why deferred:
Every lifecycle task is awaited by its caller (`shutdown_batch` gathers them; the start joiner has its own reporter), so the unretrieved path needs an unusual coincidence.

Recommended follow-up:
If a misattributed lifecycle failure is ever seen, run lifecycle tasks under the bucket of the resource they serve.

Acceptance criteria:
- A lifecycle task's unretrieved failure names the resource it served.
