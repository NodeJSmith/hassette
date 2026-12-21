# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: `App.__init__` keeps a `parent` parameter nothing passes

Status: resolved — fixed in #1331 (App.__init__ no longer takes parent)
Recorded: 2026-12-19 (4882)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/app/app.py

Issue:
`AppFactory` never passes `parent`, and `AppTestHarness` no longer sets it (D3). The parameter has no caller and no test, and a caller that passes it builds a parented app, the shape D3 avoids.

Why deferred:
Removing a constructor parameter is outside this ledger's decisions; the user accepted it as a known limitation at the ship-time challenge.

Recommended follow-up:
Remove `parent` from `App.__init__` before v1, or when #1331's `make_app` settles how a test builds an app.

Acceptance criteria:
- `App.__init__` has no `parent` parameter, or a caller that needs it exists and a test pins its behavior.
