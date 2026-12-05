# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A reused exception object can carry duplicate harness notes

Status: open
Recorded: 2026-12-04 (1328-1329-1340)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness_resources.py
- src/hassette/testing/_harness_support.py

Issue:
`RecordingHassette.report_failure` dedupes only against reports not yet taken, and `failure_from_reports` adds its note to the user's exception object in place. Two things follow. An exception instance reused across failures (a module-level constant, `side_effect=ERR`) gets one note per failure. A task that re-raises an exception the harness already took fails the test a second time.

Why deferred:
Both only happen on a test that is already failing, so the cost is noise in the traceback. The user accepted it as a known limitation at the ship-time challenge (Finding 6).

Recommended follow-up:
If duplicate notes show up in real suites, skip adding a note the exception already carries.

Acceptance criteria:
- A reused exception instance reported twice carries the harness note once.

## KI-002: A standalone HassetteHarness keeps every reported exception

Status: open
Recorded: 2026-12-04 (1328-1329-1340)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness_resources.py

Issue:
`failure_reports` shrinks only through `take_failures`, and a standalone (for example module-scoped) `HassetteHarness` never calls it. Each report keeps its exception and traceback until the harness is discarded.

Why deferred:
D2 accepted this at design time (challenge Finding 15). The user accepted it again at the ship-time challenge (Finding 8). Growth only shows up in an unusual fixture shape.

Recommended follow-up:
If a real suite shows memory growth from a long-lived harness, cap the list or skip collecting when no `AppTestHarness` reads it.

Acceptance criteria:
- A long-lived standalone harness's collector stays bounded.

## KI-003: FailureKind is defined by the harness's read windows

Status: open
Recorded: 2026-12-04 (1328-1329-1340)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/types/enums.py

Issue:
`FailureKind` (`RUNTIME`, `TEARDOWN`) describes when the test harness reads a report, which ties a production enum to one consumer.

Why deferred:
No second consumer of `report_failure` exists, and changing the enum before v1 is cheap. The user accepted it at the ship-time challenge (Finding 9).

Recommended follow-up:
When a second consumer appears, replace `kind` with a descriptive lifecycle-phase field, and have the harness map phases to its read windows.

Acceptance criteria:
- `report_failure`'s kind describes the failure, not a consumer's read schedule.

## KI-004: A RUNTIME failure raised during teardown is never read

Status: open
Recorded: 2026-12-04 (1328-1329-1340)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/app_harness.py

Issue:
The exit read runs before the exit stack unwinds, and app shutdown takes only `TEARDOWN` reports. A task that raises a new exception while it is being cancelled at app shutdown reports a `RUNTIME` failure that nothing reads, so it shows only in the logs.

Why deferred:
D3 accepted this boundary, the task's own crash log records the failure, and the trigger is unusual. The user accepted it at the ship-time challenge (Finding 10).

Recommended follow-up:
If cancellation-time failures turn up that tests should have caught, log any `RUNTIME` reports still collected after the exit stack unwinds.

Acceptance criteria:
- A `RUNTIME` report left after teardown is visible in the harness output.
