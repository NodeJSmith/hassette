# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Any cancel of the scheduler's sleep task counts as a wake

Status: open
Recorded: 2026-12-12 (4735)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/scheduler_service.py

Issue:
`SchedulerService.sleep()` treats every cancel of its sleep task as a kick. The sleep task lands in the scheduler's bucket through the loop's task factory, and a bucket past its task-cancel stage cancels late arrivals at once. If `serve()` outlived that stage with `shutdown_event` unset, it would loop, creating and losing a sleep task each iteration, with a WARNING per iteration.

Why deferred:
The window needs `serve()` to survive the stage that cancels it, and the failure is loud. Telling `kick()` apart from other cancellers needs shared state between them.

Recommended follow-up:
If the WARNING flood ever shows up, have `kick()` set a flag that `sleep()` checks, so a cancel without it stops `serve()` instead of waking it.

Acceptance criteria:
- A bucket that cancels the sleep task during shutdown ends `serve()` rather than spinning it.

## KI-002: The factories' wall-time fallback can't tell standalone use from a missing harness context

Status: open
Recorded: 2026-12-12 (4735)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_factories.py

Issue:
`default_timestamp()` falls back to wall time whenever no instance is in context (D2). A factory called from a thread or executor that the harness context didn't reach stamps wall time into a test running on a frozen clock, so with a past `start=` the state's `time_since_last_*` goes negative.

The user-facing statement of the off-context limitation is the warning in `docs/pages/core-concepts/apps/task-bucket.md` (Threads you start yourself have no Hassette instance).

Why deferred:
D2 chose the fallback on purpose, the trigger needs a test that builds events off-context, and a warning would fire on every legitimate standalone use.

Recommended follow-up:
If tests start building events off-context, log a one-time WARNING when the fallback fires.

Acceptance criteria:
- A factory called off-context during a live harness is visible in the test's log.

## KI-003: `Once.trigger_id` omits `if_past`

Status: resolved (fixed in PR #4768 by adding `if_past` to the id)
Recorded: 2026-12-12 (4735)
Source: ship-challenge
Affected files:
- src/hassette/scheduler/triggers.py

Resolution:
`Once.trigger_id` now includes `if_past` and the parsed, zero-padded time (`once:07:05:if_past=tomorrow`). The text below records the issue as it stood.

Issue:
`Once.trigger_id` was built from the spec (`once:<HH:MM>`, D9) but left out `if_past`. Re-registering a same-named `Once` that differs only in `if_past` compares as unchanged, so with `if_exists="skip"` the second registration returns the first job and its `if_past="error"` check never runs.

Why it was deferred at first:
It needs an app to register one job name twice with different `if_past`, and the previous instant-based id had the same gap.

Acceptance criteria:
- Two same-named `Once` registrations that differ only in `if_past` compare as changed.

## KI-004: `ManualClock` and `Clock` have no docs page

Status: open
Recorded: 2026-12-12 (4735)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/__init__.py
- src/hassette/testing/_harness.py

Issue:
`ManualClock` is exported from `hassette.testing`, and `HassetteHarness(clock=...)` takes a `hassette.clock.Clock`, but no docs page mentions either. They're discoverable only from `HassetteHarness`'s docstrings.

Why deferred:
Their only consumer, `HassetteHarness`, isn't on the docs site either, and app tests choose time through `AppTestHarness(start=...)`, which is documented.

Recommended follow-up:
Document both when `HassetteHarness` gets a docs page.

Acceptance criteria:
- The testing docs show how to pass a `ManualClock` or a `Clock` to `HassetteHarness`.

## KI-005: `simulate_event` drops a second same-stamp event for one entity

Status: resolved — fixed by #4765 (design/specs/174-content-state-identity)
Recorded: 2026-12-12 (4735)
Source: ship-challenge
Reason not fixed now: needs-decision
Affected files:
- src/hassette/testing/_simulation.py
- src/hassette/core/state_proxy.py
- src/hassette/state_manager/state_manager.py

Issue:
Under the frozen default clock, two events for one entity built with `create_state_change_event` carry the same `last_updated`. `simulate_event` sends them unchanged, and `StateProxy` drops the second as already seen. Documented in time-control.md and pinned by `test_simulate_event_sends_hand_built_events_unchanged_so_equal_stamps_collide` (now inverted as `test_simulate_event_applies_hand_built_events_with_equal_stamps`).

Why deferred:
The cause is hassette treating `last_updated` as the identity of a state's content, which peers don't do (AppDaemon and NetDaemon overwrite on every event; HA core compares state and attributes). The user chose to change that in its own issue rather than here, and rejected rewriting caller-built events in the harness.

Recommended follow-up:
The follow-up issue on `last_updated` as state identity: move `StateProxy` and `StateManager` to content-based change detection, then delete `stamp_after_stored` and this limitation's docs and pin.

Acceptance criteria:
- The pin test is inverted: both events apply.
- `stamp_after_stored` and the epoch seeding in `tests/integration/bus/helpers.py` are gone.
