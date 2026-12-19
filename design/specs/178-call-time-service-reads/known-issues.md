# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A failure early in run_forever() leaves the event channel open

Status: open
Recorded: 2026-12-18 (4880)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/core.py

Issue:
`Hassette.run_forever()` opens the event streams as its first step, but only its `on_initialize` call is routed through `_fail_startup()` → `shutdown()`. If anything between the open and that guarded call raises (the loop watchdog's start or the block-IO guard install), `run_forever()` exits with the channel open and nothing closes it; anyio warns at GC. `main` had the same leak on that path, since the streams were created at construction.

Why deferred:
The user accepted it as a rare-case limitation at the ship-time challenge (Finding 5): it needs run-start setup code to raise, follows an exception that already propagates loudly, and loses no events.

Recommended follow-up:
If it ever shows up, move `open_streams()` to just before the `try: await self.on_initialize()` block (nothing between them sends a status event), update D1's "first step" wording, and change `test_run_forever_opens_streams_before_reading_any_service` to assert the open happens before `on_initialize`.

Acceptance criteria:
- A raise from run-start setup before `on_initialize` leaves the channel unopened or closed.
