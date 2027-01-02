# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A failed code swap is reported as if the new code had loaded

Status: open
Recorded: 2026-12-27 (4141)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/app_lifecycle/change_reconciler.py

Issue:
`_swap_code` logs an exception from the swap and carries on, and nothing tells the rest of the pass. The summary line and the result of a hand reload then say the new code loaded, though the apps may be running the old code. A Start or Reload served by the same pass carries no note about newer code on disk.

Why deferred:
Nobody found a realistic way for the swap to raise. The error and its traceback are logged, and the next refresh tries the change again. Reporting it takes a return value and two branches.

Recommended follow-up:
Report the failure if "Could not swap the app code" ever shows up in a real log.

Acceptance criteria:
- After a swap that raises, the summary line and the reload result say the new code wasn't loaded.
