# Seam audit: production code under the Testing API Redesign milestone

**Date:** 2026-12-11 · **HEAD:** `fd9572550` (main) · **Scope:** the four production areas the open *Testing API Redesign* issues build on.

## Why

#4648 found that `AppTestHarness` work stalled because test tooling was compensating for two production flaws: task ownership was inferred rather than stated, and failures left through scattered side channels. #4663 fixed those. This audit asks the same question of the rest of the milestone, per area: **can the issues be built by the test tooling listening to or plugging into production, or would the tooling have to reconstruct, mirror, patch globals, or race production state?**

Each area was read by one reviewer; every probe below was rerun on main while writing this report and reproduced. Area detail, with file:line evidence: [scheduler.md](scheduler.md), [bus.md](bus.md), [api.md](api.md), [state.md](state.md). Probes are in [probes/](probes/) (run with `PYTHONPATH=. uv run python <probe>`).

## Verdicts

| Area | Verdict | Blocks |
|---|---|---|
| Scheduler and time source | **Seam**, high confidence | #1342, #1339 |
| Bus dispatch and drain | **Seam**, high confidence | #1346, #4631 (#1329 weakened) |
| `Api` and its test double | **Seam**, write path only, ~65% confidence | #1349, #1351 |
| `StateManager` and seeding | **Clean** (fix is in test tooling) | — |

Free to proceed as written: #1329 (bus half), #1330, #1344, #1345, #1347, #1348, #1350, #1352, #1353, #1357, #4623, plus #1359 and #1335/#1331 (not audited; no production dependency found).

## Seams

### 1. Nothing owns "now", and the scheduler can't be driven by a test clock

- **Two consumers of the job heap.** `SchedulerService.serve()` keeps running under the harness, sleeps on real time, and wakes on any `kick()` (every enqueue/reschedule/remove). The test-only `trigger_due_jobs()` pops from the same heap. Probe `scheduler_serve_race.py`: after `advance_time(120)` with a 60 s job due, registering any unrelated job wakes `serve()`, which runs the job in its own bucket; `trigger_due_jobs()` returns 0 and the drain never waits for the run.
- **"Now" is process-global.** 21 production reads go through `date_utils.now()`, controllable only by `mock.patch` under a process-wide lock; the timezone is a module global written by every `HassetteHarness`. App-visible reads bypass even that: event `time_fired`, app store TTL (`time.time()`), and `Once`/cron triggers that capture time at construction.
- **Bus timers** (debounce, duration holds) sleep on the loop clock, so a test can only wait them out in real time.

**Production fix shape:** each `Hassette` instance owns a clock (now, timezone, sleep/wake). The scheduler sleeps on it so advancing the clock drives the scheduler's own single dispatch path, which callers can await; bus timers and the bypassing reads use the same clock. Peer precedent: .NET `TimeProvider`/`FakeTimeProvider.Advance`, tokio's paused clock.

### 2. The bus can't say "this app has no work pending"

`DispatchTracker` correctly reports "no event in transit". But debounce delays, duration holds, production error handlers, and tasks a handler starts are handed off untracked, and nothing records them beyond a task-name string. Probe `bus_deferred_work.py`: `simulate_state_change` returned with a debounce, a duration hold and a handler's child task all still pending; the drain watches only `app.task_bucket`, which was empty.

Duration-hold timers also live in **`BusService`'s** bucket, not the app's — the inferred-ownership flaw #4648 fixed elsewhere, left on this path. They can't be listed per app, aren't cancelled with the app's bucket, and the rare failure escaping them is attributed to the framework, so the harness logs it and never raises.

**Production fix shape:** one per-owner record of deferred bus work (listener, kind, due-at), created when work is deferred and removed when it fires or is cancelled. The drain waits on running entries; #4631 reports waiting ones. Hold timers spawn in the listener's own bucket. Pairs with seam 1: due-at records plus a clock-owned sleep let advancing time fire them.

### 3. The harness runs copies of production policy instead of production

- **Handler execution.** Because `CommandExecutor` bundles the run-and-absorb policy with telemetry persistence, the harness replaces it with `harness_dispatch` (`testing/_harness_support.py`), a second copy that runs error handlers inline rather than spawned, enforces no timeouts, skips the owner-stopped check, and reports any `BaseException`. #1329's error-handler criteria would be built and tested against the copy.
- **App start.** `AppTestHarness` re-runs production's instance start by hand: `start_app(app)` then the private `app.integration._commit_declarations()` (`app_harness.py:370-374`), without the admission check, failure reporting and shutdown-on-commit-failure that `app_lifecycle_instances.py:150-164` does. Restored values (#4623) arrive at that commit, so every change to production's ordering must be copied.

**Production fix shape:** separate `CommandExecutor`'s policy from its record sink (inject the sink) so the harness runs production execution with an in-memory sink; expose instance start as one production step the harness calls.

### 4. `Api` writes decide what they are and how they end inside each method

Each write normalizes inline (drops `None` data, merges targets HA-style, records `turn_on`/`notify`/counter actions as `call_service`) and picks its caller-visible outcome from the delivery mode (fire-and-forget can only raise `CommandNotSentError`; a rejection becomes a WARNING). Both leave the method only as a telemetry side effect, each site resolving its record by hand. Probe `api_record_shape.py`: the double records `call_service(..., entity_id="light.x", brightness=None)` with `target=None, brightness=None` where production records `target={'entity_id': ['light.x']}`, no data; and `turn_on` as `"turn_on"` where production records `call_service light.turn_on`. #1349 would add a third record shape; #1351 would restate the delivery rules.

**Production fix shape:** a write builds a description (kind, operation, normalized target/data, delivery mode) and hands it to one send step that owns recording and outcome mapping; the double overrides only what Home Assistant did. Smaller variant: extract normalization and the delivery/outcome rule as shared functions.

**Open design question** (why confidence is ~65%): if the assertion vocabulary is deliberately "the method the app called" rather than "the write HA received", the `turn_on` vs `call_service` split is a choice. The normalization and delivery-mode mirrors remain either way. Prior art (`design/research/2026-12-11-test-double-call-vocabulary/prior-art.md`) answers it: peers with a real recording double record the write the system received, so the seam stands.

## Test-tooling corrections to existing issues (no production change)

- **#1517 is too narrow.** Root cause: the harness fabricates `last_updated` (epoch for every seed, frozen `now()` for every simulation) while production rightly treats it as the version. Probe `state_stale_view.py` reproduces #1517 and a sibling: two simulations at one frozen instant — production drops the second, so the handler sees 74.0 while `self.states` says 73.0. Fix: one harness-owned version clock, strictly increasing per entity, stamping seeds and simulations. Optional production hardening: `DomainStates` checks raw-dict identity before `last_updated`.
- **#1342's text** frames the work as harness-side; it should make the production clock (seam 1) the deliverable.
- **#4631** claims an unfired debounce under a frozen clock never completes; it does, after the real window (`freeze_time` doesn't touch `asyncio.sleep`).
- **#1347:** `App.__init__` uses `isinstance(self.api, Api)` to mean "a double records nothing" (`app.py:182`); a `FakeApi(Api)` flips it.
- **`FakeApi` reads:** production reads already funnel through `get_state_raw`/`get_states_raw`. The double re-implements every composed read and has drifted (`get_states` raises on a conversion failure production skips). Override the primitives and inherit the rest; the research brief's "fake overrides every public method" parity check would lock the duplication in.
- **Drain warning** inspects `bus_service.task_bucket` (always non-empty) instead of `app.bus.task_bucket`, so it fires on every call with wrong advice. Correct fix depends on seam 2.

## Not verified

Whether a ContextVar-resolved clock reaches `AppSync` handlers on worker threads; whether `FakeApi(Api)` constructs cleanly under the harness; whether helper CRUD can share a single send step (`HelperClient.update` reads before writing). Details in the area files.
