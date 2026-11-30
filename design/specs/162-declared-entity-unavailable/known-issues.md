# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A switch `Declaration` built directly without `initial` starts unknown

Status: open
Recorded: 2026-11-30 (4464)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/integration/declarations.py

Issue:
`Declaration.initial` defaults to `None`, which for a switch now means "start unknown". `add_switch` passes its own default, `False`. A switch `Declaration(...)` built by hand without `initial` therefore starts unknown, while one from `add_switch` starts off.

Why deferred:
`Declaration` isn't exported from `hassette.integration`, and its docstring explains the two defaults. A guard would need a separate "unset" value, because `None` now legitimately means "start unknown".

Recommended follow-up:
If `Declaration` becomes a public, exported type, give a switch's `initial` one owner: an explicit unset sentinel, or require `initial` on switch declarations.

Acceptance criteria:
- A switch declaration built without choosing `initial` either fails loudly or starts in the same state as `add_switch`'s default.

## KI-002: Rolling back logs a reset WARNING for each switch left unknown or unavailable

Status: open
Recorded: 2026-11-30 (4464)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/integration/declarations.py

Issue:
Releases before this change reject `None` for a switch. After a downgrade, every switch row stored with a NULL value (from `set(None)`, `initial=None` or `set_unavailable()`) fails spec 157 D12's `fits` check on the first start. It resets to `initial` with one "doesn't fit its changed declaration" WARNING per switch.

Why deferred:
It happens only on a downgrade, warns once per switch (the commit writes the reset back), recovers by itself, and loses nothing that was valid on the older version.

Recommended follow-up:
If downgrades become a supported path, mention this when curating the release changelog.

Acceptance criteria:
- The release notes for the version that ships this say what a rollback does to unknown or unavailable switches, or the limitation is dropped as no longer relevant.

## KI-003: No record of when an entity became unavailable or available again

Status: open
Recorded: 2026-11-30 (4464)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/integration_service.py

Issue:
Neither `set_unavailable()` nor `IntegrationService.set_job` logs a change of availability. Only the current state is visible (DB row, WS message, handle), so "when was this sensor unavailable" has no answer on hassette's side.

Why deferred:
It matches `set()`, which doesn't log each write either, and the app can log its own reachability checks. Nobody has hit the debugging case yet.

Recommended follow-up:
If availability flaps need debugging on a real install, add a DEBUG (or INFO) log in `set_job` when `is_unavailable` changes.

Acceptance criteria:
- A change in an entity's availability leaves a log line naming the instance, the key and the new state.

## KI-004: Toggles to an unavailable switch still reach `on_toggle` from non-HA sources

Status: open
Recorded: 2026-11-30 (4464)
Source: ship-challenge
Reason not fixed now: needs-decision
Affected files:
- src/hassette/core/integration_service.py
- src/hassette/testing/_integration_simulation.py

Issue:
`admit_command` doesn't check `is_unavailable`. Home Assistant skips commands to an unavailable entity (with hass-hassette#93), but hassette's REST endpoint, `hassette-client`, an older hass-hassette and the harness's `simulate_switch_toggle` still deliver them. A harness test can bring an unavailable switch back by toggling it, a path HA never takes.

Why deferred:
Peers leave this gate to HA's service layer: Node-RED's runtime applies any command HA sends without checking its own `available`, ESPHome devices run any command they receive, and MQTT runtimes handle the command topic regardless of availability. Rejecting in hassette would be stricter than any peer and would block deliberate commands from REST, `hassette-client` and the web UI. #4536 proposed it and was closed as not planned. This build documents the difference in `simulate_switch_toggle` and `docs/pages/testing/harness.md`.

Recommended follow-up:
None planned. Revisit only if app authors are bitten by harness tests that recover an unavailable switch through a toggle.

Acceptance criteria:
- A decision to gate commands on availability is recorded with its reason, or this entry stays as the record that it isn't gated.
