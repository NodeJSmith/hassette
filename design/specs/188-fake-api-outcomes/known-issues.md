# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An uncaught missing-response or unusable-result error is listed twice in `app_failures()`

Status: open
Recorded: 2026-12-24 (1351)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/fake_api.py
- src/hassette/testing/app_harness.py

Issue:
`FakeApi` reports a missing-response error (D4) or an unusable function result (D7) and then raises it. If the app doesn't catch it, the handler or hook it fails reports the same exception again, so `harness.app_failures()` lists it twice. The error raised at the block's exit reads correctly.

Why deferred:
Both errors mean the test is set up wrong, so a test that expects one and counts the list is unlikely, and the wrong count is visible. Fixing it adds a special case to `app_failures()` that every reader carries.

Recommended follow-up:
If it comes up in a real test, have `app_failures()` drop an entry owned by the `FakeApi` when another owner reported the same object.

Acceptance criteria:
- `harness.app_failures() == [error]` for a missing-response error the app doesn't catch, and two handlers failing with one configured exception are still both listed.
