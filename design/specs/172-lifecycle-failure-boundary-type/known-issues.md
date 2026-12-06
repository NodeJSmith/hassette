# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An app's failure can drop out of `AppTestHarness.app_failures()`

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/failure_report.py
- src/hassette/testing/app_harness.py

Issue:
A failure is attributed to the resource it started in. When an app under test awaits the front door of a resource with no `App` ancestor and that resource fails, the root's report goes to the sink with a non-app owner (filtered out by `app_failures()`), and the app's own absorption is D3's WARNING with no sink call. The harness raises nothing for the app, so such a test can pass silently. The failure is still logged at ERROR.

Why deferred:
The trigger is rare (apps seldom await framework resources' front doors directly), and fixing it means owner-aware sink logic in the one branch D3 kept simple.

Recommended follow-up:
If a user test misses a failure this way, sink a wrapper whose owner lies outside the failed resource's subtree and have `app_failures()` raise its root.

Acceptance criteria:
- An `AppTestHarness` test whose app awaits a failing non-app resource's `initialize()` raises the root on exit.

## KI-002: A `ResourceFailedError` inside an exception group gets a full report

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/failure_report.py
- src/hassette/utils/exception_utils.py

Issue:
A hook that awaits several front doors inside a task group raises an `ExceptionGroup` whose leaves are wrappers. `deliver_failure()` and `unwrap_failure()` check only the top-level type, so the group gets a full ERROR report and records name `ExceptionGroup`.

Why deferred:
No worse than before spec 172, the shape is rare in user code, and a fix needs a rule for mixed groups with no evidence for one.

Recommended follow-up:
If it shows up, treat a group whose every leaf is a `ResourceFailedError` like the type itself.

Acceptance criteria:
- A task group of two failing front doors logs one WARNING per leaf, not a second traceback.

## KI-003: Lifecycle tasks' done-callback silences any exception by position

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/lifecycle.py

Issue:
`mark_exception_retrieved()` on the `start()` joiner and lifecycle tasks retrieves whatever they raise, assuming it is an already-reported `ResourceFailedError`. A bug in `coordinate_initialize()`'s admission code before the init task exists would be dropped silently on a fire-and-forget `start()`. A direct `await initialize()` still sees it.

Why deferred:
The path needs a bug in admission code, and the gap predates spec 172.

Recommended follow-up:
Have the callback report any exception that isn't a `ResourceFailedError`, with a test raising a plain error from admission.

Acceptance criteria:
- A plain exception from admission under a fire-and-forget `start()` is reported once.

## KI-004: D6's other failed children reach no log line or record

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/operations.py
- src/hassette/core/failure_report.py

Issue:
When several children fail in one `start_children_and_wait()` wave, the parent's WARNING and records name only the first. The others appear in their own ERRORs and in the raised exception's message (`detail`), which no log line or record shows.

Why deferred:
Nothing is lost, the trigger is rare (core startup waves use `describe_wave_failure()`), and surfacing it means a new public attribute threaded through the channel.

Recommended follow-up:
Store `detail` on the type and append it to the D3 WARNING and the parent's reason.

Acceptance criteria:
- A two-child failure's parent WARNING names both children.

## KI-005: Cross-thread `start()` redispatch drops any `ResourceFailedError`

Status: open
Recorded: 2026-12-06 (4660)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/resources/lifecycle.py

Issue:
`redispatch_to_loop_thread()` drops every `ResourceFailedError` at DEBUG, and its "refused" wording assumes the only one is a restart refusal. Today `start()` raises no other synchronously.

Why deferred:
Every `ResourceFailedError` is already reported, so dropping one loses nothing; narrowing guards a case no caller produces.

Recommended follow-up:
If a redispatched function ever raises a non-refusal wrapper, narrow the catch on `exc.original`.

Acceptance criteria:
- The debug line's wording matches every exception the catch drops.
