# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: `HassetteHarness.reset()` restarts apps before clearing the last test's states

Status: open
Recorded: 2026-12-24 (5035)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_harness.py (`reset`)
- src/hassette/testing/_reset.py (`reset_app_handler`)

Issue:
A restarted app's `on_initialize` reads the previous test's states, through `self.states` and the root `Api`, before they are cleared. The cache half predates this change.

Why deferred:
It needs a harness shared between tests that runs apps and seeds states, which no test does. `AppTestHarness` builds a new root per block. The fix changes the reset order that several test modules share.

Recommended follow-up:
If a shared harness starts running apps that read states at startup, clear the states between stopping the old apps and starting the new ones.

Acceptance criteria:
- After `reset()`, a restarted app's `on_initialize` finds no state seeded before the reset.

## KI-002: The error for removing an unseeded entity also names the fix for a new one

Status: open
Recorded: 2026-12-24 (5035)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/_simulation.py (`previous_state`, `simulate_state_change`)

Issue:
`simulate_state_change(entity, new_value=None)` on an entity that doesn't exist raises, but also suggests `old_value=None` "if this change creates it". Following that for a removal sends an event with no old and no new state.

Why deferred:
The call already fails and names the entity. A message that depends on `new_value`, or a guard on the event, is new code for a rare mistake, and D6 says an event is always sent when `old_value` is given.

Recommended follow-up:
If removal tests become common, leave the "creates it" suggestion out when `new_value` is None.

Acceptance criteria:
- The error for an unseeded removal suggests only seeding the entity.

## KI-003: An event whose new state has no `attributes` fails late

Status: open
Recorded: 2026-12-24 (5035)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/fake_states.py (`apply_event`)

Issue:
`apply_event` stores an event's new state as it is. If a hand-built state dict has no `attributes`, the next simulated change or app write to that entity raises a bare `KeyError`.

Why deferred:
The factories always include `attributes`, and `HassStateDict` marks it required, so a type checker rejects such a dict.

Recommended follow-up:
If hand-built minimal dicts turn up in real tests, reject them in `apply_event` with a message that names the entity.

Acceptance criteria:
- Sending such an event raises `ValueError` naming the entity and the missing key.
