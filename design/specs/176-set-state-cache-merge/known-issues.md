# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: An `immediate=True` listener registered right after `set_state` can fire twice for one write

Status: resolved — no longer applicable: the reply write-back (`store_write_reply`) was removed on 2026-12-15, so the cache gains a write only when its `state_changed` event arrives and a synthetic `immediate=True` event can no longer see the new state early.
Recorded: 2026-12-14 (4814)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/bus/duration_hold.py
- src/hassette/core/state_proxy.py

Issue:
`store_write_reply` puts a successful `set_state`'s reply in the state cache before its `state_changed` event arrives. An `on_state_change(..., immediate=True)` registered on the same entity in that window builds its synthetic event from the cache, so it sees the new state, and then the real event for the same change arrives. Nothing dedups the two, so a predicate such as "changed to X" matches both and the handler runs twice. Before the write-back, the synthetic event in that window carried the old state.

Why deferred:
The user accepted it as a rare-case limitation in the ship-time challenge: the window is the time until the echo lands, the consequence is one extra handler call, and removing it needs dedup machinery between immediate fire and the event stream.

Recommended follow-up:
If an app hits it (seeding an entity in `on_initialize` and then subscribing with `immediate=True`), dedup the immediate fire against the first real event for the same state, for example by remembering the synthetic event's state dict and skipping a real event whose `new_state` is equal to it.

Acceptance criteria:
- A test calls `set_state`, registers an `immediate=True` listener on the same entity before applying the echo, applies the echo, and the handler runs once.
