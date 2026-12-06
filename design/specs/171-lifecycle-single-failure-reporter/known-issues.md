# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: `handle_failed`/`handle_crash` are still exported but no longer log the failure

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/__init__.py
- src/hassette/resources/lifecycle.py

Issue:
Both helpers are re-exported from `hassette.resources`. An out-of-repo caller that relied on them for its ERROR line now gets a status transition with no log, and the only signals are the docstrings and the changelog entry generated from the branch's `BREAKING CHANGE` footer.

Why deferred:
No caller is known in docs, examples or the user corpus. Pruning the public lifecycle surface is a broader question than this change.

Recommended follow-up:
If a user reports a missing failure log from a custom Resource or Service, or when the public lifecycle surface is next reviewed, drop these exports so callers break at import instead of going silent.

Acceptance criteria:
- `handle_failed`/`handle_crash` are no longer importable from `hassette.resources`, or a decision to keep them public is recorded.

## KI-002: A hook failing after its startup timeout fired logs a second ERROR with no link to the timeout

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/app_lifecycle_instances.py
- src/hassette/resources/lifecycle.py

Issue:
The startup deadline cancels only the shielded outer wait. The attempt keeps running until `shutdown_instance` cancels it, and a hook that raises a non-cancel error in that window is reported by `fail_attempt` after the "timed out while starting" report, with nothing tying the two together.

Why deferred:
D5 already accepted that one attempt can produce two reports. A linking note would need the attempt to know that its caller's deadline fired, which is cross-component state for a rare case.

Recommended follow-up:
If operators start seeing late post-timeout hook failures they can't attribute, mark the instance when its startup timeout fires and attach an "after its startup timeout" note to later reports from that attempt.

Acceptance criteria:
- A hook failing after its startup timeout produces a report whose note names the earlier timeout.

## KI-003: The walked-away `app:shutdown:*` joiner has no retrieval callback

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/app_lifecycle_instances.py

Issue:
`shutdown_instance` cancels its `create_lifecycle_task(inst.shutdown(), ...)` joiner when it walks away, but never retrieves the joiner's exception. If the coordinator fails in the same loop turn as the cancel, asyncio logs a stray "exception was never retrieved" at garbage collection. The coordinator has already reported the failure by then, so this is a duplicate line outside the channel, not a lost failure.

Why deferred:
The race is narrow, the path predates this change, and the worst case is one extra log line.

Recommended follow-up:
Add `task.add_done_callback(mark_exception_retrieved)` where `shutdown_instance` creates the joiner, if the stray log is ever seen or when all lifecycle joiners are brought under one rule.

Acceptance criteria:
- The `app:shutdown:*` joiner carries `mark_exception_retrieved`, and no stray "never retrieved" log follows a walk-away.
