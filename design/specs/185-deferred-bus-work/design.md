# Design: List each app's deferred bus work, own hold timers in the app, and run bus timers on the instance clock

**Date:** 2026-12-22
**Status:** built
**Mode:** sketch
**Issues:** #4736
**Prior art:** design/research/2026-12-22-deferred-work-ownership/prior-art.md, design/research/2026-12-04-harness-drain-and-clock/research.md

## Summary

A dispatch finishes while its work is still pending in three cases: a debounce, a `duration=` hold, and tasks the handler or its error handler leaves running. Production can't say what an app still has waiting or running. Hold timers also belong to `BusService` instead of the app, and bus timers ignore the instance clock, so a test can only wait them out in real time.

After this change an app's waiting timers can be listed (listener, kind, due time), its running bus work can be listed, hold timers belong to the app, and advancing a harness's clock fires debounces and holds and reopens throttle windows.

**The largest break for test suites:** harnesses run on a frozen `ManualClock` by default, so in a test a debounce or hold fires, and a throttle window reopens, only when the test moves the clock. Waiting in real time no longer does it. That ends the recipe `docs/pages/testing/harness.md` gives today, polling with `wait_for` for a debounced handler's effect; the replacement is `advance_time`.

**Where the pieces live:**
- **Elapsed-time reading, and a sleep until a deadline on it:** `Clock` (`src/hassette/clock.py`), overridden by `ManualClock` (`src/hassette/testing/_time_control.py`), in the form D3 gives. Debounce (`src/hassette/bus/rate_limiter.py`) and holds (`src/hassette/bus/duration_timer.py`) sleep on it. The module function `sleep_for_hold` and the test clock that monkeypatches it (`HoldClock`, `tests/integration/bus/conftest.py`) are deleted.
- **Throttle window:** `RateLimiter` reads elapsed time from the instance clock (D6). `Bus` passes the clock when it builds the listener's invoker (`HandlerInvoker.create`, `src/hassette/bus/invoker.py`), which already forwards one to `RateLimiter`.
- **The timer both use:** one internal class in a new module under `src/hassette/bus/` (D7). `RateLimiter` and `DurationTimer` each hold one.
- **Hold ownership:** hold timers, immediate fires, and a hold's cancel listener run in the listener's own bucket (`listener.invoker.task_bucket`). `BusService.add_listener` stops passing its own bucket, and `DurationHoldManager` (`src/hassette/bus/duration_hold.py`) loses its `task_bucket`.
- **Waiting and running work:** see D1, and D2 for where callers reach it. The harness's advance needs the waiting timers of every bus at once, so the `Bus` argument is optional on the `BusService` method that lists them: without one it covers every bus, by walking the router's listeners.
- **Process-wide idleness:** `DispatchTracker` (`src/hassette/core/dispatch_tracker.py`) counts fired runs (see Assumed for busy and waiting). The shared timer (D7) does the counting; `BusService` gives it the tracker at registration, where it already attaches the hold timer. The count ends when the run's task ends, whatever happens to the listener meanwhile: unlike the near-miss reporter, `Listener.cancel()` doesn't unbind it. `BusService.on_shutdown` then also waits for those runs before the last near-miss flush.
- **The process-wide active-timer counter** (`DurationHoldManager.duration_timers_active` and its decrement callback) is deleted. The shutdown log line that reads it counts waiting holds from the listeners.
- **The advance** (`HassetteHarness`, `src/hassette/testing/_harness.py`): D5 says when a step is finished (`wait_for_scheduler_settled`) and where the next step lands (`_next_wake_time`).
- **The drain** (`drain_task_bucket`, `src/hassette/testing/_simulation.py`): see D4. Its warning about `BusService`'s bucket is deleted, since only service tasks are left there.

**Docs that change:** `docs/pages/testing/harness.md` (draining, debounce), `docs/pages/testing/time-control.md` (what an advance fires and waits for; its claim that a `set_time` jump matches production after a sleep or clock jump holds only for scheduled jobs), `docs/pages/testing/concurrency.md` (what a `DrainTimeout` names), and the docstrings of `simulate_*`, `drain_task_bucket`, `advance_time` and `set_time`.

**Out of scope:** failing a test on leftover work (#4631), the drain's name, contract and structured errors (#1346), the combined advance-and-drain helper (#1339), scheduler jobs' relative delays (#5008), `bus.wait_for(timeout=...)` and handler timeouts (they stay on real time), raw tasks started by scheduled jobs, and any CLI, web or telemetry view of waiting timers.

## Posture

- **Failure handling:** Loud, with no retries or fallbacks. A failure that escapes a hold or an immediate fire is reported against the listener's owner.
- **Compatibility:** Break freely (pre-v1, no shims). Test-suite breaks go in the PR's `BREAKING CHANGE:` footer and `docs/pages/testing/` with how to migrate: bus timers no longer firing in real time under a harness, and what `simulate_*`, `drain_task_bucket`, `advance_time` and `set_time` wait for.
- **Scope:** Minimal: listing, ownership, the clock, and the existing drain using them.
- **Rollout:** One PR, no flag.
- **Hardening:** Project defaults. Production timing of debounces and holds must not get worse.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: How does production know what an app has waiting and what is running?

**Situation:** Once a debounce or hold is armed, nothing public says it exists. The issue proposes a per-app record with an entry for each debounce, hold and error handler, added when work is deferred and removed when it finishes. Facts found since make that less necessary (Assumed has the evidence): each listener has at most one waiting timer, which ends with the listener, and once holds move, whatever else is in an app's `Bus` bucket is running bus work.

**Deciding factor:** No second copy of state that has to be kept in step.

**Options:**
- **A:** Derive both. Each listener reports its own waiting timer (kind, due time, task) or none. An app's waiting timers are read from its listeners, and its running work is its `Bus` bucket's pending tasks minus those timers.
- **B:** Keep a record of waiting timers per `Bus`, added on arming and removed on firing or cancelling. Running work is the bucket minus the record.
- **C:** Keep a full record per `Bus`, as the issue proposes: an entry for each debounce, hold and error handler, with a waiting or running state.

| | A | B | C |
|---|---|---|---|
| State to keep in step | None | One set | One set with state changes |
| Can miss a waiting timer | Only if a removed listener can still arm one | If a path forgets to add or remove | Same as B |
| Sees raw tasks a handler starts | Yes | Yes | No, needs the bucket as well |
| Running work says which kind it is | No, task name only | No, task name only | Yes |
| Pattern already in the codebase | `SchedulerService.pending_work()` | None | None |
| What peers do | AppDaemon lists holds from where they live | None found | None found |

**Recommendation:** A, because the listener already owns the timer and the bucket already owns the tasks. It needs one rule: a removed listener never arms a timer. `BusService._dispatch` checks that today and the immediate-fire path doesn't, so the check moves to `DurationHoldManager.start_duration_timer`, which both go through. A debounce already refuses once its listener is removed (`RateLimiter.call`).
**Pick B instead if** timers should outlive their listeners one day. **Pick C instead if** you need running work labelled by kind, not just listed by task.
**Reversibility:** easy (callers see two lists either way)
**Ratified:** Chose deriving both lists (A) over a stored list of waiting timers (B) or a full record (C), to avoid a second copy of state that has to be kept in step, accepting that running work is listed by task and not labelled by kind.

### D2: Where do callers ask for it?

**Situation:** The harness needs an app's waiting timers and running work now, and #4631 needs both next. `Bus` has a similar method, `get_listeners()`. But `Bus` is `self.bus` in every user's app, so a method there is public API, and it also appears on the generated sync facade.

**Deciding factor:** Keep the public surface small without making the harness reassemble the answer.

**Options:**
- **A:** Two methods on `Bus`, next to `get_listeners()`: the waiting timers, and the running tasks. Their docstrings call them diagnostics.
- **B:** Two methods on `BusService` that take a `Bus`. App authors aren't pointed at them.

| | A | B |
|---|---|---|
| Added to `self.bus` | Two methods, plus the sync facade | Nothing |
| Sits with the data it reads | Yes, listeners and bucket are the `Bus`'s | No, reads both through the `Bus` it's given |
| Matches existing code | `Bus.get_listeners()`, `SchedulerService.pending_work()` | `BusService.get_listeners_by_owner()` |
| Later CLI or web view can use it | Yes | Yes |
| What peers do | AppDaemon exposes `info_timer` and `get_scheduler_entries` to apps | HA has no public list |

**Recommendation:** B, because no app needs this yet, and making it public later is easy while removing it isn't.
**Pick A instead if** you want app authors to read their own pending timers now.
**Reversibility:** easy from B to A, hard from A to B
**Ratified:** Chose two methods on the internal BusService (B) over public methods on Bus (A), to keep self.bus small while no app needs this, accepting that the methods read their data through the Bus they are given.

### D3: Do debounces and holds follow the wall clock or elapsed time?

**Situation:** The issue says to move both onto the instance clock, whose only sleep is `Clock.sleep_until`. That follows wall time: if the system clock steps forward 10 minutes, a 5-minute hold ends within 30 seconds. Today both use `asyncio.sleep`, which measures elapsed time and ignores clock steps.

**Deciding factor:** Production timing must not get worse (Posture).

**Options:**
- **A:** Add an elapsed-time reading to `Clock`, and a sleep until a deadline on that reading. In production they are `time.monotonic` and an ordinary loop sleep, as today. On `ManualClock` the sleep wakes when the test has moved the clock that far, and every move counts as elapsed time, `set_time`'s jump included. There a timer's listed due time and its wake deadline are the same moment exactly, so advancing by the delay always fires it. The deadline is worked out when the timer is armed, not when its task first runs, so a clock moved right after arming (`set_time`) still counts from the arming. It takes a deadline and not a number of seconds because a timer's task starts after the timer is armed, so a duration would count from the wrong moment. `sleep_until` stays for times of day.
- **B:** Compute a wall-clock due time and use `sleep_until`.

| | A | B |
|---|---|---|
| Correct across a system clock step | Yes, as today | No, a regression |
| Time asleep during a machine suspend | Not counted, as today | Counted |
| New `Clock` operations | Two, a reading and a sleep | None |
| Tests can fire timers | Yes | Yes |
| #5008 can build on it | Yes | No |
| What peers do | HA, pyscript, tokio, trio, .NET | AppDaemon |

**Recommendation:** A, because B would let a clock correction fire "door open for 10 minutes" early. The listed due time is wall time, worked out when the timer is armed, so it's an estimate if the clock steps.
**Pick B instead if** holds should count time the machine spent suspended.
**Reversibility:** easy
**Ratified:** Chose an elapsed-time (monotonic) reading and a sleep until a deadline on it (A) over a wall-clock due time with sleep_until (B), to keep production timing right across system clock steps, accepting that suspended time isn't counted and that a listed due time is an estimate if the clock steps.

### D4: Does the drain wait for tasks a handler leaves running?

**Situation:** `simulate_*` and `drain_task_bucket` wait for handlers, error handlers, and tasks started with `self.task_bucket.spawn(...)`. A task a handler starts with plain `asyncio.create_task(...)` lands in the app's `Bus` bucket, which the drain doesn't read, so the call returns with it pending. The issue's criteria say the drain should read the new listing.

**Deciding factor:** A test sees the same result whichever way a handler starts a task.

**Options:**
- **A:** The drain also waits for the app's running bus work from D1. A `DrainTimeout` names the tasks still running.
- **B:** The drain keeps its current boundary, and #1346 decides.

| | A | B |
|---|---|---|
| `create_task` and `self.task_bucket.spawn` behave alike | Yes | No |
| Existing tests that could change | A handler that starts a never-ending raw task now times out | None |
| Meets the issue's drain criterion | Yes | No |
| Left for #1346 | Name, contract, structured errors | Those plus this boundary |
| What peers do | HA waits for tracked tasks and has an explicit background kind; Go and trio wait for everything spawned | None found |

**Recommendation:** A, because it matches how `self.task_bucket.spawn` already behaves, including the timeout for a task that never ends.
**Pick B instead if** you want every drain change to land together in #1346.
**Reversibility:** easy
**Ratified:** Chose having the drain wait for the app's running bus work (A) over leaving its boundary to #1346 (B), so a test sees the same result however a handler starts a task, accepting that a handler that starts a never-ending raw task now times the drain out.

### D5: When a test advances the clock, does it wait for the handlers that fire?

**Situation:** `advance_time` steps to each due time and waits for scheduled jobs and error handlers there, but not for bus handlers that jobs trigger. The docs tell users to call the drain afterwards. With debounces and holds on the clock, the advance also fires bus handlers directly. If it doesn't wait for them, it moves on while they run: a hold that fires at 5 s and calls `run_in(2)` would schedule its job from the end of the advance instead of from 5 s.

**Deciding factor:** Work fired at a step happens at that step's time.

**Options:**
- **A:** Each step waits for all bus dispatch as well: fired debounces and holds, and handlers of events that jobs send. This is the wait `simulate_*` already uses. The app's leftover tasks are still the drain's job.
- **B:** Each step waits for fired debounces and holds only. Handlers of events that jobs send stay un-waited.
- **C:** No waiting. Tests call the drain afterwards.

| | A | B | C |
|---|---|---|---|
| Follow-up work is timed from the right step | Yes | For timers only | No |
| Number of rules to remember | One | Two | One |
| Can hold an advance open | Any handler awaiting something the test, or a later step of the same advance, supplies | Only a fired timer's handler, in the same two cases | No |
| New mechanism | None, reuses the dispatch count | A second count | None |
| Effect on #1339 (advance and drain) | Only leftover app tasks remain | Little | None |
| What peers do | AppDaemon's test framework runs callbacks inline | None found | HA and .NET need a separate wait |

**Recommendation:** A, because it is one rule and reuses the wait that exists. The hang risk is the one already accepted for jobs, and it has two forms: a handler awaiting something the test supplies after the advance, and a handler awaiting something a later step would produce, such as a hold's handler that awaits its own `run_in(30)` fallback. `time-control.md` documents both, for jobs as well as handlers. There is no time limit, as spec 173 D4 decided for jobs.
**When a step is finished:** all of these are true at once, with no yield between the checks: no scheduled job is due, no waiting bus timer is due, no scheduler work or error handler is running, and bus dispatch is idle. Each can start the others (a handler calls `run_in(0)`, a job sends an event), so waiting for them one after another isn't enough. This extends spec 173 D4's definition of settled. Due bus timers are read from the waiting timers themselves (D1), because one the clock has just woken isn't counted as dispatch until its task resumes. `set_time` waits the same way after its single jump. Neither returns while a timer due by the new time hasn't run.

**Where the next step lands:** the earliest of the next job's fire time, the next sleeper on the clock (on either of its readings), and the earliest due time among all waiting bus timers. The timers are read directly because one that was just armed may not be asleep on the clock yet, and the advance would jump past it.

**Pick B instead if** existing tests rely on asserting before a job's event handlers finish. **Pick C instead if** you'd rather #1339 own all waiting.
**Reversibility:** hard (test suites come to rely on what an advance waits for)
**Ratified:** Chose waiting for all bus dispatch at each step (A) over waiting for fired timers only (B) or not at all (C), so work fired at a step happens at that step's time under one rule, accepting that a handler waiting on something the test supplies after the advance, or on something a later step of the same advance would produce, holds the advance open with no time limit.

### D6: Does the throttle window follow the instance clock too?

**Situation:** `throttle=60` drops events for 60 seconds after a run, measured with `time.monotonic`. Nothing sleeps, so the issue only mentions it in passing. Under the harness, advancing the clock fires debounces and holds but wouldn't reopen a throttle window: a test would need 60 real seconds. `RateLimiter` already accepts a clock function, but `Bus` never passes one.

**Deciding factor:** All three timing options behave the same way in a test.

**Options:**
- **A:** Use D3's elapsed-time reading for the throttle.
- **B:** Leave the throttle on real time and document it.

| | A | B |
|---|---|---|
| `advance_time` reopens the window | Yes | No |
| Production behavior | Unchanged | Unchanged |
| Tests that wait out a throttle in real time | Must advance instead | Unchanged |
| New `Clock` operations beyond D3's | None | None |
| What peers do | HA's `Throttle` follows its test clock | .NET's rate limiter and pyscript use real time |

**Recommendation:** A, because it is a few lines and leaves no timing option that a test has to wait out.
**Pick B instead if** existing tests that wait out a throttle in real time should keep working.
**Reversibility:** easy
**Ratified:** Chose an elapsed-time reading on Clock for the throttle window (A) over leaving it on real time (B), so a test can move all three timing options the same way, accepting that tests that wait out a throttle in real time must advance the clock instead.

### D7: Do debounces and holds share one timer class?

**Situation:** Debounce (`RateLimiter`) and hold (`DurationTimer`) each have their own version of the same routine: keep one task, sleep, check for a late cancel, forget the task before running the handler. This change gives both the same new duties: fix the due time when armed, sleep on the instance clock, report what is waiting, and count the fired run in `DispatchTracker` until it ends.

**Deciding factor:** Each timer rule is written once.

**Options:**
- **A:** One small internal timer class does arm, cancel, due time, waiting or fired, and the fired-run count. `RateLimiter` and `DurationTimer` each hold one and keep only what differs: replacing a pending delivery for debounce, the cancel subscription and predicate check for hold.
- **B:** Keep the two implementations separate, and list here the duties each must meet.

| | A | B |
|---|---|---|
| Places each timer rule is written | One | Two |
| Existing duplicate logic | Removed from both | Stays, and grows |
| New types | One internal class | None |
| How a listener reports its waiting timer (D1) | Same object for both kinds | One reader per kind |
| Places the fired-run count can leak | One | Two |
| Size of the rewrite | Larger, both timers are restructured | Smaller |
| What peers do | NetDaemon's hold is Rx's general quiet-period operator; .NET timers share `CreateTimer` | HA keeps `Debouncer` and `for:` separate, each over the loop's timers |

**Recommendation:** A, because both classes are being opened anyway and the new duties are identical.
**Pick B instead if** this PR should touch the two timers as little as possible.
**Reversibility:** easy
**Ratified:** Chose one shared internal timer class (A) over two separate implementations (B), so each timer rule is written once, accepting a larger rewrite of both timers in this PR.

## Assumed

- A bus timer that has fired is busy until its run ends, and one still waiting is not. Evidence: #4736 asks for running deferred work to count as busy; the peers in the prior-art briefs treat a sleeping timer as idle; D4 and D5 depend on it.
- A listener has at most one waiting timer. Evidence: `Listener.create` raises on `duration` with `debounce` or `throttle` (`src/hassette/bus/listeners.py`).
- Cancelling a listener cancels its timer, and every removal path cancels. Evidence: `Listener.cancel`; `BusService.remove_listener` and `remove_listeners_by_owner` (`src/hassette/core/bus_service.py`).
- An app's `Bus` bucket holds only that app's bus work. Evidence: the `spawn` calls under `src/hassette/bus/` and in `CommandExecutor.spawn_error_handler`; `BusService`'s dispatch, serve and flush tasks use its own bucket.
- A raw `asyncio.create_task` in a handler joins the app's `Bus` bucket. Evidence: a copy of the audit's probe with the stale `await`s removed, run on 2026-12-22, showed `probe:raw_child` there.
- The app's `Bus` cancels its listeners and then its bucket when it stops, so hold timers moved there are cancelled with the app, and a hold's handler that refuses to stop makes that app's shutdown incomplete rather than `BusService`'s. Evidence: `Bus.on_shutdown` (`src/hassette/bus/bus.py`) for the listeners, `Resource._run_task_bucket_shutdown_stage` (`src/hassette/resources/base.py`) for the bucket.
- Nothing a scheduled job runs sleeps on the instance clock after this change either: debounces and holds are their own tasks. The "waiting on the clock inside a job" mechanism that spec 173 D4 left to this issue is therefore still not needed. A job that waits indirectly, on something a later debounce or hold would do, holds the advance open the same way D5 accepts for handlers. Evidence: the only `Clock` sleepers are `SchedulerService.sleep`, the debounce and the hold.
- The audit's probe (`design/audits/2026-12-11-testing-milestone-seams/probes/bus_deferred_work.py`) no longer runs, because it awaits registration calls that are now synchronous. To show the acceptance criterion it needs that fix, the new listing in place of `duration_timers_active` and bucket task names, and `advance_time` in place of its real sleep. Evidence: `TypeError: 'Subscription' object can't be awaited` on 2026-12-22.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- A superseded or cancelled wait ends as a cancelled task instead of swallowing `CancelledError`, and `BusTimer` keeps no "cancelled" flag: asyncio delivers a cancellation at the task's next step even when its sleep has already ended, so a late cancel can't be missed (`tests/unit/bus/test_bus_timer.py` pins it).
- `DurationTimer.completed` is deleted. Only tests read it, and `await_dispatch_idle` and `advance_time` now cover what they waited for.
- `cancel_if_left_state` evaluates nothing when no hold is waiting. Before, an event still in flight after the hold fired ran the predicate, and a raise there was recorded against a hold that was already over.
- `HassetteHarness.wait_for_scheduler_settled` is renamed `wait_until_settled`, because it now waits for the bus too. Nothing outside `_harness.py` called it.
- `HandlerInvoker.create` raises `ValueError` for a debounce or throttle without a clock, so a caller that forgets it can't get real time by default.
- An advance that has waited 10 real seconds on one step logs one warning naming what is running, then keeps waiting. Chosen by the user at the ship-time challenge; D5's "no time limit" stands. `BusService.running_work` takes an optional `Bus` for it, as `waiting_timers` does, and handler, job and error-handler task names carry the name of what they run.
- `DrainTimeout`'s count reads "app tasks pending" instead of "task_bucket pending", since it now covers running bus work, including the handler runs themselves.
