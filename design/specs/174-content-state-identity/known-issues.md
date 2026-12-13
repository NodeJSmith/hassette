# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: Queued events can step an entity back after any sync commit, with no log

Status: open
Recorded: 2026-12-13 (4765)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/state_proxy.py
- src/hassette/core/websocket_io.py

Issue:
The receive loop resolves a `get_states` result directly, while `state_changed` events reach `StateProxy.apply_state_change` only when the bus dispatches them. Events still queued when a sync commits apply after it, so an entity can read an older value until the next queued event for it lands. This happens after every sync commit: the periodic poll (`state_proxy_poll_interval_seconds`), a reconnect, and startup. After the initial commit, apps can read during `on_initialize` while older events are still queued. Events journaled during a sync and replayed over the fetch can step an entity back the same way; that predates this change. No log line marks an event applied out of order.

Why deferred:
D1 accepts the transient. It heals in milliseconds once the bus drains, loses no data, and AppDaemon accepts the same window. Closing it needs new mechanism in the receive loop that no peer carries.

Recommended follow-up:
If a real app hits it (a job reading an entity as off just after a reconnect), add a receive-sequence fence: give each event a monotonically increasing receive sequence, record the sequence when the sync's result arrives, and drop lower-sequence events in `apply_state_change` and in journal replay. That also closes the journal-window case. It needs no stamp parsing.

Acceptance criteria:
- A test queues an older event behind a sync result for one entity, and after the commit and the drain the entity never reads the older value.
- The journal-replay case is covered by the same fence.

## KI-002: Harness-seeded states read as just changed, so an immediate duration listener registered after `set_state` waits the full duration

Status: open
Recorded: 2026-12-13 (4765)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/testing/app_harness.py
- src/hassette/core/duration_hold_adapters.py

Issue:
`AppTestHarness.set_state` stamps `last_changed` with the harness clock's time (D4), so `compute_elapsed` reads a seeded state's elapsed time as zero. A listener registered with `immediate=True` and a `duration=` after `set_state` therefore starts a full-length hold instead of firing at once, as it did when seeds carried the epoch stamp. `set_state` has no way to seed an older `last_changed`.

Why deferred:
It needs one calling order (registering the listener after seeding) that apps rarely use, since they register in `on_initialize`. The test fails visibly rather than passing wrongly, and `advance_time` before registering is the workaround. A `last_changed` keyword on `set_state` would collide with an attribute of that name.

Recommended follow-up:
If users hit it, document the `advance_time` workaround on the time-control page, or add a way to seed an older state (a keyword on `set_state` that can't collide with attribute names).

Acceptance criteria:
- A harness test can seed a state that reads as held for a chosen duration, and an `immediate=True` duration listener registered afterwards fires at once.
