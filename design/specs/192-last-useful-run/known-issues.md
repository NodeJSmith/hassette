# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Finding the last action slows down with a very large number of failures or calls made outside a run

Status: open
Recorded: 2026-12-29 (app-grid-last-useful-run)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database/telemetry/execution_queries.py

Issue:
`_LAST_ACTION_CANDIDATES` reads every failed run in the kept history, and walks an app's calls newest first until one matches a recorded run. An app that only calls from a background task has every call read.

Why deferred:
On a synthetic in-memory database, 300,000 failures took 253 ms against a 10-second read timeout. A slow disk wasn't measured. A real fix needs an index or stored state, which the ledger's posture rules out.

Recommended follow-up:
If this ever gets slow in practice, add an index that finds each app's newest failure, and skip calls made outside a run (`execution_id IS NULL`) through an index too. The API doesn't change.

Acceptance criteria:
- `last_action` is computed without reading every failed run, or every call an app made outside a run.

## KI-002: A clock set back during a run can hide the app's last action

Status: open
Recorded: 2026-12-29 (app-grid-last-useful-run)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database/telemetry/execution_queries.py

Issue:
The lookup only considers calls sent since the run started. If the clock goes back between the start and the call, the call looks older than its own run, and `last_action` drops that run until the app's next call.

Why deferred:
Never seen in about 102,000 calls, loses no data, and corrects itself. The rest of the grid orders by the same clock, so a fallback here wouldn't make the page right.

Recommended follow-up:
Fall back to the run found in the first step when the second step finds none, if users report it on boards whose clock is wrong at boot.

Acceptance criteria:
- A run whose call is stamped before the run's start is still the app's last action.

## KI-003: A call that worked counts as refused when its recorded answer was lost

Status: open
Recorded: 2026-12-29 (app-grid-last-useful-run)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/api_write_recorder.py
- src/hassette/core/database/session_manager.py

Issue:
If the database drops the update that records Home Assistant's answer, the next start marks the call `unresolved`, and `refused_calls` counts it.

Why deferred:
`docs/pages/core-concepts/database-telemetry.md` and `ApiWriteOutcome` already explain it, a client can see `outcome: "unresolved"` on the latest call, and it was never seen in about 102,000 calls.

Recommended follow-up:
Decide whether `unresolved` should be counted apart from calls Home Assistant rejected, if it starts showing up.

Acceptance criteria:
- An app isn't shown as needing a look only because a recorded answer was lost.

## KI-004: Reusing a removed handler's name for a wait hides that handler's runs from the newest run

Status: open
Recorded: 2026-12-29 (app-grid-last-useful-run)
Source: other
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/database/telemetry/execution_queries.py

Issue:
`newest_run` recognizes a wait by its listener's stored `handler_method`. If an app removes a handler and then calls `bus.wait_for` with the same `name=` on the same topic, the listener row is updated in place, so the handler's older successful runs are taken for waits.

Why deferred:
It needs a wait given the exact name and topic of a removed handler. The fix is to store what each run was with the run itself, a schema change for a very unlikely case.

Recommended follow-up:
Store it on the run if executions ever gain a column that says what kind of listener ran.

Acceptance criteria:
- A handler's runs still count after a wait takes over its name and topic.
