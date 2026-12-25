# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An assertion that gives one target key twice ignores the keyword id

Status: resolved (PR #5043: `target=` together with a target-key keyword raises `ValueError`)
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

## KI-002: `significant_changes_only=False` never reaches Home Assistant

Status: resolved (#5041: `False` is sent as `0`, and the default is now `True`)
Recorded: 2026-12-23 (1347)
Source: pre-commit-review
Reason not fixed now: behavior-change
Affected files:
- src/hassette/api/entity_data.py

Issue:
`get_history` and `get_histories` with `significant_changes_only=False` leave the parameter out of the request. Home Assistant treats a missing `significant_changes_only` as on (`query.get("significant_changes_only", "1") != "0"`), so the app gets significant changes only, whatever it passes. This predates the change: the old `ApiResource.get_history_raw` did the same.

Why deferred:
The ledger moves the history request without changing what apps get back.

Recommended follow-up:
Send `significant_changes_only=0` when the app passes False, and decide whether that default is the one apps should get.

Acceptance criteria:
- `significant_changes_only=False` reaches Home Assistant as `0`.
