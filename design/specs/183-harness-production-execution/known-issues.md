# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A test can't seed anything before the app's startup RUNNING handler runs

Status: resolved — `AppTestHarness(start_app=False)` arranges before the start (#1330)
Recorded: 2026-12-22 (4737)
Source: ship-challenge
Reason not fixed now: out-of-scope
Affected files:
- src/hassette/testing/app_harness.py

Issue:
An app under `AppTestHarness` gets its own RUNNING event during entry (D4), so an `on_app_running` or `on_app_state_changed` handler runs before the test can call `set_state()`. A handler that reads an unseeded entity through `self.api` raises, and the test fails at exit even if the test seeds the entity later. D4 stated the cost only as "sees two" events. `on_initialize` already had the same limit.

Why deferred:
#1330 adds the phase where a test arranges state before the app starts. The user chose not to document the limit, because the next release waits for #1330.

Recommended follow-up:
Build #1330. If a release goes out before it, document the limit in `docs/pages/testing/harness.md` next to the app's own status events.

Acceptance criteria:
- A test can seed entity state that an `on_app_running` handler reads on the app's startup RUNNING event.
