# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A second matching event cancels a running `once=True` handler

Status: filed (#2302)
Recorded: 2026-12-22 (4736)
Source: pre-commit-review
Reason not fixed now: out-of-scope
Affected files:
- src/hassette/core/bus_service.py (`BusService._dispatch`)
- src/hassette/bus/duration_hold.py (`dispatch_and_release_once`, `start_duration_timer`)

Issue:
The `finally` that removes a `once` listener also runs for a delivery the once-guard rejected. Removing the listener
releases its execution-mode guard, which cancels the first run while it is still executing. A `once=True` handler in any
mode but `parallel` that awaits anything slow is cancelled by the next matching event. With `duration=`, the same happens when the entity leaves
and re-enters the state while the handler runs, and the second hold elapses.

Why deferred:
The behavior is the same on `main`, and #2302 already tracks its cause. #2302 describes the window as extremely narrow
and names only `wait_for`; in fact it lasts as long as the handler runs. #3953 covers the related case of a dropped
hold consuming the `once`, and waits on a decision about the contract.

Recommended follow-up:
Fix #2302 by removing the listener only from the delivery that claimed the fire, on the hold and immediate-fire paths
too, and update its scope and priority to match.

Acceptance criteria:
- A `once=True` handler still running when a second matching event arrives runs to completion.
- The same holds for a `duration=` listener whose second hold elapses during the first run.
