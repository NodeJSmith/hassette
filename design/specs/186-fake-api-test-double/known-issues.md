# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An assertion that gives one target key twice ignores the keyword id

Status: open
Recorded: 2026-12-23 (1347)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/api_call.py

Issue:
`assert_not_called("turn_on", target={"entity_id": "light.a"}, entity_id="light.b")` checks only `light.a`, so it passes even when the app turned on `light.b`. `target` replaces the keyword, as it does in a real service call.

Why deferred:
It needs one assertion that names the same target key both ways with different ids, which nobody has a reason to write. A check for it would be permanent code.

Recommended follow-up:
If a test is ever misled by this, raise `ValueError` in `pop_expected_target` when a key is given both ways.

Acceptance criteria:
- An assertion that gives one target key in `target=` and as a keyword raises `ValueError`.
