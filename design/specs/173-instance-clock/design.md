# Design: Give each Hassette instance its own clock and drive the scheduler from it

**Date:** 2026-12-12
**Status:** built
**Mode:** sketch
**Issues:** #4735
**Prior art:** design/research/2026-12-12-instance-clock-prior-art/prior-art.md, design/research/2026-12-04-harness-drain-and-clock/research.md

## Summary

"Now" has no owner. Production reads it through the free function `date_utils.now()` (`src/hassette/utils/date_utils.py:59`). The timezone is a module global, `_configured_tz`, written by `Hassette.wire_services()` (`src/hassette/core/core.py:189`) and captured and restored by every `HassetteHarness` (`src/hassette/testing/_harness.py:100-105, 501`). Tests control time with `mock.patch("hassette.utils.date_utils.now")` under a process-wide `FREEZE_TIME_LOCK` (`src/hassette/testing/_time_control.py`).

The scheduler has two consumers of one job heap. `SchedulerService.serve()` (`src/hassette/core/scheduler_service.py:102-118`) sleeps on real time, capped at `MAX_SLEEP_SECONDS` (30 s). Any `kick()` wakes it, and it spawns dispatches into its own task bucket. The test-only `trigger_due_jobs()` (`src/hassette/core/scheduler_dispatch.py:510-542`) pops from the same heap. The seam audit's probe (`design/audits/2026-12-11-testing-milestone-seams/probes/scheduler_serve_race.py`) shows `trigger_due_jobs()` returning 0 when `serve()` took the job first.

This change makes the clock an object. Production gets a system clock with wall time, the configured timezone, and a sleep capped at 30 s that re-checks wall time. Test harnesses get a manual clock whose advance wakes whatever is sleeping on it. The scheduler sleeps on the clock, so it is the only consumer of the heap. The timezone moves onto the clock and the `_configured_tz` global is deleted. Every read that currently goes through `date_utils.now()`, `active_tz()` and the `date_utils` conversion helpers follows the clock: the scheduler and its job queue, triggers, `App.now()`, the state `time_since_last_*` properties, duration-hold elapsed time, app lifecycle flags, and the testing factories. The harness's time-control API is rebuilt on the manual clock, with no `mock.patch` and no lock.

**Where the new pieces live:**
- One `Clock` class goes in a new module, `src/hassette/clock.py`. It implements wall-time `now()`, `tz` and `sleep_until()`, and "the system clock" in this ledger means an instance of it. There's no separate Protocol or ABC: this is .NET's `TimeProvider` shape (challenge finding).
- `ManualClock(Clock)` overrides those methods and replaces `_TestClock` in `src/hassette/testing/_time_control.py`.
- The instance's clock is an attribute of `Hassette` (`src/hassette/core/core.py`), built from `config.timezone`.
- The scheduler's wait goes through the clock in `SchedulerService.sleep()`, as one sleep task that `kick()` cancels (D3). The sleep task is created with `asyncio.create_task`, so the loop's task factory adds it to the scheduler's bucket; `pending_work()` excludes it, with `serve()`, by identity. `kick()` (in the `SchedulerDispatch` mixin, `scheduler_dispatch.py:44-46`) changes from setting `_wakeup_event` to cancelling that task, and `_wakeup_event` (`scheduler_service.py:77`) and `calculate_sleep_time` are deleted.
- `SchedulerService` (`src/hassette/core/scheduler_service.py`) gains read-only views of state it already has, `has_due_job(now)` (the heap holds a job due at or before now), `next_fire_time()` (the heap's earliest fire time) and `pending_work()`, plus a counter of dispatches started (D4). There are no test hooks in `serve()`, which stays the only thing that pops the heap.
- The stepping loop and the settle check (D4, D5), as `advance_time` and `set_time`, live on `HassetteHarness` (`src/hassette/testing/_harness.py`). Both raise `TypeError` when the harness's clock isn't a `ManualClock` (the Posture's "advancing a system clock raises"). It owns both the clock and the `SchedulerService`, and it reads only the public views above and `ManualClock.next_deadline()`. It never inspects `serve()`'s Task. Framework tests call them there, and `tests/support/scheduler_dispatch_helpers.py` switches from `SchedulerService.trigger_due_jobs` to them.
- `AppTestHarness`'s `TimeControlMixin` (`src/hassette/testing/_time_control.py`) keeps the public `advance_time` and `set_time` and forwards to its `HassetteHarness`, as its `trigger_due_jobs` forwards today.
- `HassetteHarness` gains a `clock=` parameter (D6). With none given, it builds `ManualClock(start=wall-now, tz=config.timezone)`. `AppTestHarness` takes `start=` (D8) and builds `ManualClock(start=start, tz=config.timezone)` for its `HassetteHarness`. `ManualClock`'s `tz` defaults to the system timezone when built directly. The harness passes the clock to `HarnessHassette` (`src/hassette/testing/_harness_resources.py`), so a test's configured timezone keeps applying, as `_harness.py:105` does today.
- `Once` and `CronTrigger` resolve against the time passed in at registration (`first_run_time(current_time)`) instead of reading now in their constructors. `parse_entity_time` takes the caller's `current_time` (its only caller, `EntityTime`, already has it), so nothing in `scheduler/triggers.py` or `scheduler/classes.py` reads the clock itself (D9).
- `ManualClock`'s public surface for tests is `set(instant)` (wake every sleeper due by then) and `next_deadline()`.
- The clock lookup (D1) is one function used by `date_utils`. It reads `HASSETTE_INSTANCE.get(None)`. With no instance, timezone conversion returns the system timezone directly and only current-time reads raise, so parsing never raises for lack of an instance and never pays for a raised-and-caught exception. The factories' fallback helper (D2) lives in `src/hassette/testing/_factories.py`.

**Out of scope** (by posture):
- `HassettePayload.time_fired`'s default (`ZonedDateTime.now("UTC")`), app store TTL, framework telemetry timestamps, and monotonic durations stay on wall time, as they do in peer frameworks. `time_fired` on events received from HA keeps HA's timestamp. Stamps made through `date_utils.now()` follow the clock by delegation: the testing factories (D2) and the duration-hold adapter's synthetic event (`core/duration_hold_adapters.py:44`). #4735's acceptance criteria are edited to match when this ledger is ratified.
- Debounce and duration-hold sleeps stay on loop time; #4736 moves them onto this clock's sleep. Until it does, duration holds keep mixing clocks: elapsed time comes from the clock, the remaining wait from the loop.
- #1346 owns the drain contract.
- #1339 owns the combined advance-and-drain helper and its name.

**Acceptance-criteria moves on ratification:**
- Out of #1339 and into #4735: the stepping-versus-single-fire decision, and "returns the number of jobs fired".
- Out of #1342 and into #4735: the start instant chosen before `on_initialize` (D8). #1342 no longer needs #1330 for it.

## Posture

- **Failure handling:** Fail loudly. Misuse raises: advancing a system clock, a negative or non-finite advance, or moving time backwards. No fallbacks or retries.
- **Compatibility:** Break freely (pre-v1, no shims). The public testing API (`freeze_time`, `advance_time`, `trigger_due_jobs`) changes shape. That gets a `BREAKING CHANGE:` footer and a migration section in `docs/pages/testing/time-control.md`, not a compatibility layer.
- **Scope:** Only what the mechanism forces: the production clock, the scheduler as the single consumer, the reads that go through `date_utils.now()` and the timezone helpers following the clock, and the harness on a manual clock. Awaiting fired jobs and the stepping order are decided here because the mechanism determines them. `time_fired`, store TTL and telemetry stay on wall time.
- **Rollout:** Ship outright in one PR.
- **Hardening:** Project defaults. Clock moves and scheduler wakeups get DEBUG logging, nothing more.
- **Concurrency:** Not a goal. Production is one live `Hassette` per process. Nothing is built so that time-controlled harnesses can run concurrently in one process. If D1's lookup gives each harness its own clock at no extra cost, that's kept, not engineered.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: How does code without `self.hassette` find the clock?

**Situation:** State models (`models/states/base.py:152-166` `time_since_last_*` properties), triggers (`scheduler/triggers.py:93, 251`, `scheduler/classes.py:49`), the `date_utils` conversion helpers that parse every state's timestamps, and the testing factories all read "now" or the timezone, and none of them holds a `Hassette` reference. Today they call the module function and read the module global. That needs a replacement that production and the harness both use.

**Deciding factor:** Fewest moving parts that production and tests share, with no test-only machinery.

**Options:**
- **A:** Each `Hassette` owns `self.clock`. Module code resolves it through the existing `HASSETTE_INSTANCE` ContextVar (`src/hassette/context.py:19`). With no instance in context (unit tests that build state models, a thread an app started itself), it falls back to a system clock with wall time and the system timezone. `_configured_tz` and the harness's capture and restore are deleted.
- **B:** A process-wide "current clock" lives in `date_utils`. `Hassette.wire_services()` installs the system clock. The harness installs its manual clock and restores the previous one on exit, and raises if another harness has already installed one.
- **C:** Same as A, but with no instance in context everything raises instead of falling back.
- **D (C split):** Same as A for lookup. With no instance in context, current-time reads (`date_utils.now()`, and anything that needs the clock's sleep) raise `HassetteNotInitializedError`. Timezone conversion (`active_tz()` and the `date_utils` conversion helpers) uses the system timezone, which is what happens today when `config.timezone` is unset.

| | A | B | C | D |
|---|---|---|---|---|
| Globals left | None | One clock global, plus capture and restore | None | None |
| A missing link for the current time | Silently uses wall time | Silently uses the installed clock | Raises | Raises |
| Threads an app starts itself | Fall back to wall time | See the right clock | Raise | `now()` raises; timezone conversion uses the system tz |
| Building typed state models with no Hassette (public `make_typed_state`, hautomate's `test_bedtime_state.py`, about 19 framework test files) | Works | Works | Breaks (parsing timestamps needs a timezone) | Works |
| Concurrent harnesses, each with its own clock | Free | Second one raises | Free | Free |
| Code added | `Hassette.clock` and a single lookup function | Install and restore, plus a guard | Like A, plus no-instance callers to fix | Like A |
| What peers do | tokio: ambient runtime context. AppDaemon: owner handle | HA: module global, one instance per process | None found | None found |

The one supported case with no instance is parsing models, and it needs only the timezone. No supported path needs the current time without an instance: the CLI, the client and the web layer don't call `now()` outside the running instance, and hautomate starts no threads of its own. Falling back to wall time would only ever hide a wiring bug.

**Recommendation:** D. Current time with no instance always means a missing link, so it fails loudly. The timezone fallback keeps standalone model parsing working with today's behavior.
**Pick A instead if** you'd rather nothing raise and the gap be documented. **Pick B instead if** apps commonly start their own threads that read `now()`. **Pick C instead if** you want building a model to require an instance or an explicit timezone.
**Reversibility:** easy (the lookup function is the only place that decides)
**Ratified:** Chose D (instance-owned clock looked up through `HASSETTE_INSTANCE`, where a current-time read with no instance raises and timezone conversion with no instance uses the system timezone) over a wall-time fallback (A), a process global (B) and raising everywhere (C), to make a missing link fail loudly where nothing legitimate needs it, accepting that a thread an app starts itself converts timezones in the system zone. The sync and threading docs say so and point to the sync executor or `contextvars.copy_context().run(...)` (challenge finding). Also accepted as a known limitation (challenge finding): if a harness's teardown reset of `HASSETTE_INSTANCE` is suppressed and the value reaches a later test's context, standalone code there resolves the dead harness's clock. This happens only in tests, a `HassetteHarness` built there fails loudly with "already set" (an `AppTestHarness` doesn't, since `context.use()` always sets), and production has one instance per process. Two more limitations were accepted in the re-challenge. Framework code reached through the sync facades (`self.scheduler.sync.run_in(...)` and the like) from a thread an app started itself runs without an instance, because `TaskBucket`'s thread-to-loop bridges carry the calling thread's context: its current-time reads raise and its timezone conversion uses the system zone, and the threading docs say so in the same sentence. And the `BREAKING CHANGE:` footer doesn't list `date_utils.now()` raising outside an instance, since no supported path calls it there and `App.now()` is unchanged.

### D2: What do the public test factories use for default timestamps when there's no instance?

**Situation:** `make_state_dict` defaults `last_changed`, `last_updated` and `last_reported` to `date_utils.now()`, and `create_hass_event` stamps `time_fired` the same way (`src/hassette/testing/_factories.py:169` and `:57`). `create_hass_event` backs `create_state_change_event`, `create_call_service_event` and `make_full_state_change_event`. Both are public, and the docs present them as usable without a harness (`docs/pages/testing/factories.md`). hautomate's `tests/test_bedtime_state.py` calls them standalone. Under D1, `now()` with no instance raises.

**Deciding factor:** Standalone factory use keeps working without loosening D1's rule for production code.

**Options:**
- **A:** The factories read the instance clock when there is one and fall back to wall time otherwise. The fallback lives only in the test factories.
- **B:** The factories raise like everything else, and standalone callers pass timestamps explicitly.

| | A | B |
|---|---|---|
| hautomate's `test_bedtime_state.py` | Works | Breaks |
| Inside a harness, defaults follow the harness clock | Yes | Yes |
| D1's no-fallback rule in production code | Intact | Intact |

**Recommendation:** A. A factory's default timestamp only means "some recent time", and these helpers exist for tests.
**Pick B instead if** "no instance, no current time" should hold even in test helpers.
**Reversibility:** easy
**Ratified:** Chose A over B, so standalone factory use keeps working while production code still raises, accepting one deliberate wall-time fallback. To prevent drift, one private helper in `testing/_factories.py` serves both factories: it resolves through D1's lookup and falls back only on `HassetteNotInitializedError`, reading the same system-clock class production uses rather than calling `ZonedDateTime.now()` a second way. The helper replaces `date_utils.now()` at the two read sites, `create_hass_event` (`_factories.py:57`) and `make_state_dict` (`:169`), so every factory built on them is covered, including `create_call_service_event` and `make_full_state_change_event`. A composite factory (`create_state_change_event`) reads the helper once and passes that stamp to `make_state_dict` (through its existing `last_changed`, `last_updated` and `last_reported` parameters) and to `make_full_state_change_event`, which gains an optional `time_fired` parameter and forwards it to `create_hass_event`, which gains one too, so all the default timestamps from one call are equal.

### D3: How does a moving clock wake whatever is sleeping on it?

**Situation:** `serve()` sleeps with `asyncio.wait_for(self._wakeup_event.wait(), timeout)`, and the timeout is computed from wall time (`scheduler_service.py:152-190`). Moving the time value doesn't wake it, which is half of the race. #4736 will put debounce and duration-hold timers on the same clock, and they need the same wake behavior.

**Deciding factor:** One wake mechanism that #4736's timers reuse without new hooks.

**Options:**
- **A:** The clock owns the waiting (pattern P2 in the prior-art brief). It has `async sleep_until(deadline)`. The system clock does a loop sleep capped at 30 s and re-checks wall time, keeping today's protection against wall-clock jumps. The manual clock registers each sleeper and wakes the ones that are due when it moves. `serve()` waits on whichever finishes first: `clock.sleep_until(next_run)` or its kick event.
- **B:** The clock has only `now()` and the timezone, plus an "on moved" callback list. The scheduler registers `kick` with it (P1, AppDaemon's shape).
- **C:** The clock has only `now()` and the timezone. The harness calls `scheduler_service.kick()` after it advances.
- **D (from the challenge):** Same as A, but `serve()` keeps one sleep task, `clock.sleep_until(next_run)`, where `None` means sleep until woken, and `kick()` cancels that task. That's AppDaemon's shape. The manual clock drops a cancelled sleeper. There is no race between the sleep and a kick event.

| | A | B | C | D |
|---|---|---|---|---|
| #4736 timers can reuse it | Directly | Each needs its own callback | No; the harness must know every sleeper | Directly |
| Wall time and loop time mixed in the scheduler | No; the clock hides it | Yes, as today | Yes, as today | No |
| New interface surface | One method | A callback registry | None | One method |
| Wait tasks per `serve()` iteration | Two (the sleep races the kick event) | One | One | One |
| What peers do | FakeTimeProvider, tokio, Rx | AppDaemon (kick) | HA (walks `loop._scheduled`) | AppDaemon (kick cancels the sleep), with P2's clock-owned sleepers |

**Recommendation** (pre-challenge; the Ratified line is what holds): A. The sleepers live in the clock, so advancing wakes all of them through one path. #4736 then needs only `clock.sleep_until`.
**Pick B instead if** you want the clock to stay a value object and are willing to give each future sleeper its own wiring. **Pick C instead if** #4736 is dropped and the scheduler stays the clock's only sleeper.
**Reversibility:** easy (internal interface)
**Ratified:** Chose D (the clock owns `sleep_until`, `serve()` holds one sleep task that `kick()` cancels, and the manual clock wakes due sleepers and drops cancelled ones) over A's race between the sleep and the kick event, move callbacks (B) and harness-driven kicks (C), so the scheduler and #4736's timers share one wake path with one wait per iteration, accepting that cancelled sleepers must deregister cleanly. Settled in the challenge's re-evaluation of the advance protocol. This relies on one invariant, which the build keeps and a comment in `serve()` states: `serve()` never suspends between popping the heap and spawning the dispatches, and it doesn't suspend while holding the heap lock (`FairAsyncRLock` doesn't suspend when it's free, and every locked section in `job_queue.py` is synchronous). So a due job is always either in the heap or a pending task in the scheduler's bucket, and no kick can land in a gap where `serve()` is between reading the heap and sleeping (challenge re-run).

### D4: How does advancing time run the jobs that became due, and how does the caller wait for them?

**Situation:** Once the clock wakes `serve()`, advancing time does fire jobs. `serve()` spawns each dispatch into `SchedulerService.task_bucket`, which the harness drain doesn't watch (`testing/_simulation.py:651-673`). The issue asks that a test can advance and then await the jobs that became due, with no second consumer.

**Deciding factor:** One consumer of the heap, and the same code path in production and tests.

**Options:**
- **A:** `serve()` keeps running under the harness and stays the only consumer. The scheduler exposes an awaitable "settled" point, defined in "What settled means under A" below. The harness's advance moves the clock and then awaits that point.
- **B:** Under a manual clock the harness doesn't start `serve()`. Advancing calls the scheduler's single `run_due(now)` step, the same body `serve()` runs on each wake, and awaits its dispatches inline. That's still one consumer, because `serve()` isn't running.
- **C:** `serve()` stays the only consumer and the advance doesn't wait. Waiting for dispatched jobs goes to the drain (#1346), which would have to watch the scheduler's bucket.

**What "settled" means under A** (defined in the challenge's re-evaluation). This is the peer definition from the drain brief: no runnable scheduler work. After every clock move, the harness yields to the loop and re-checks until both of these hold at once. Both are read from what the scheduler owns, never inferred from `serve()`'s Task flags (challenge finding):
- `has_due_job(now)` is false: the heap holds no job with a fire time at or before the clock's now.
- `pending_work()` is empty: the scheduler's task bucket has nothing pending besides `serve()`. That includes guard releases, removals and manual triggers as well as dispatches (`scheduler_service.py:385, 468, 545`), so the check is conservative.

Re-checking until stable catches chained work: a handler's `run_in(0)`, and a repeating job that re-enqueues (and kicks) before it runs (`scheduler_dispatch.py:212-221`). A dispatch that raised is simply done. A finished dispatch means the job's invocation has finished, because `dispatch_and_log` awaits it through the execution-mode guard (`scheduler_dispatch.py`, `run_job_with_guard`). `SchedulerService.task_bucket` also holds the long-lived `serve()` task (`resources/service.py:137`), so `pending_work()` is the bucket's pending tasks minus that one. The number of jobs fired is the change in the scheduler's dispatches-started counter across the advance.

- **Work waiting on the clock inside a job** counts as settled (the peer rule). Nothing a job runs sleeps on the clock in this change, so the rule is stated here and #4736 builds the mechanism when it adds the first such sleeper. App code calling `hassette.clock.sleep_until` is documented as unsupported until then.
- **No bounds.** A job that waits on real time (`asyncio.sleep`, `bus.wait_for(timeout=...)`) holds the settle open for that real duration. A trigger that keeps returning past times steps once per virtual second, with the existing WARNING each time (`scheduler_dispatch.py:204-210`). The test runner's timeout catches a hang, and #1346/#1339's drain owns any combined timeout. Peers (HA, Go, trio) put no timeout on advancing. Both limits are documented in the time-control docs.

| | A | B | C |
|---|---|---|---|
| Consumers of the heap | 1 | 1 | 1 |
| Tests exercise `serve()`'s sleep and wake | Yes | No | Yes |
| A job due when it's registered (`run_in(0)`) fires without an advance | Yes (a kick wakes `serve()`) | No, until the next advance | Yes |
| The caller can await what fired | Yes | Yes | Only after #1346 |
| New mechanism | A settled point on the scheduler | A split of the `serve()` body | None here |
| What peers do | tokio, FakeTimeProvider (the real loop keeps running and the advance wakes it) | AppDaemon-Test-Framework (the scheduler is replaced in tests) | HA (three calls) |

**Recommendation:** A. Production and tests run the same loop, a job due at registration behaves the same in both, and the probe becomes a regression test for real code. The settled point is the only new mechanism. It's also the answer to "returns the number of jobs fired".
**Pick B instead if** a settled signal across concurrent dispatch tasks turns out to be fragile, and you'd accept that tests don't exercise `serve()`'s wake path. **Pick C instead if** you want #4735 to stay purely production-side and leave all waiting to #1346.
**Reversibility:** hard (it shapes the harness API that #1339 and #1346 build on)
**Ratified:** Chose A (`serve()` stays the only consumer, and the advance awaits settled, defined above as a fixpoint over existing state and checked by the harness) over a harness-driven `run_due` (B) and leaving the wait to #1346 (C), so tests run the same loop as production and can await what fired, accepting read-only views and a dispatch counter on `SchedulerService`, no timeout on an advance, and the in-job clock-sleeper mechanism deferred to #4736. The definition and its owner were settled in the challenge's re-evaluation of the advance protocol. The re-challenge replaced the parked-task check with the heap's own state (`has_due_job(now)`), because a Task's cancelled and done flags lag behind `kick()` and could report settled with a job still due. That relies on D3's no-suspension invariant.

### D5: Does an advance step through each due time, or jump straight to the target?

**Situation:** A job runs every 60 s and the test advances one hour. Today `trigger_due_jobs` takes one snapshot at the target time, so the job fires once. In production, `IntervalTrigger.advance_past` (`scheduler/triggers.py:361-373`) skips missed periods after a real clock jump or stall, so a jump fires once there too. #1339 raised this question, and under D3/D4 the clock's advance is what answers it.

**Deciding factor:** A test that says "an hour passes" behaves the way an hour of normal running would.

**Options:**
- **A:** Step. Repeatedly move the clock to the next due time at or before the target (the Ratified line gives the exact step), wait until things settle, and stop when nothing is due before the target, then move to the target. The job fires 60 times, each at its own scheduled time.
- **B:** Jump. Move to the target once and settle. Each due job fires once, and repeats skip the missed periods, the same as production after a stall.
- **C:** Step by default, with a `jump` option (or a separate set-time operation) for B.

| | A | B | C |
|---|---|---|---|
| Matches an hour of normal running | Yes | No | Yes (default) |
| Can test production's behavior after a stall or clock jump | No | Yes | Yes |
| API surface | One operation | One operation | Two |
| Runtime for frequent jobs over long advances | Grows with the number of fires | Constant | A by default |
| What peers do | ADTF `fast_forward`, Rx `AdvanceBy`, FakeTimeProvider, tokio | HA `async_fire_time_changed` (callers loop it to make up for the single fire) | None found with both |

**Recommendation:** C, with the jump provided by the operation that sets an absolute time (see D8) rather than a flag. Stepping is what every peer that combines advance and run does. A set-time operation already exists to cover the jump case, so it costs no new surface.
**Pick A instead if** you don't want setting the time to fire anything (see D8). **Pick B instead if** you'd rather match production's skip-missed behavior and let tests loop when they want per-period fires.
**Reversibility:** easy now, hard once users write tests against it
**Ratified:** Chose C (advancing steps through each due time, and setting an absolute time is the jump) over step-only (A) and jump-only (B), so an advance behaves like normal running and the stall case stays testable, accepting runtime that grows with the number of fires on long advances, with no step cap. The stepping loop lives on `HassetteHarness`, and `TimeControlMixin` forwards to it (Summary, "Where the new pieces live"): set the clock to the earliest of `next_fire_time()`, `next_deadline()` and the target (the heap is read too, because `serve()`'s new sleeper may not be registered yet when settle returns), settle, repeat while something is due before the target, then set the target and settle.

### D6: What clock does each harness use by default?

**Situation:** Today both harnesses run on wall time until a test calls `freeze_time`. With a manual clock, time moves only when the test moves it, so a `run_in(0.5)` followed by a real `asyncio.sleep(1)` never fires. In hassette, about 30 `HassetteHarness`-based test files use the scheduler without freezing, and 3 `AppTestHarness` files schedule without freezing. In hautomate, a few test files wait on real time: `test_bedtime.py` waits on real time in several places, and `test_light_flash`, `test_cameras_cast`, `google_home`, `travel_status` and `garage_proximity` have 1-2 each. Most of hautomate's time-sensitive tests already freeze (104 `freeze_time` calls).

**Deciding factor:** Tests are deterministic by default without breaking the framework's own real-time scheduler tests.

**Options:**
- **A:** Both harnesses use a manual clock that starts frozen at wall-now when the harness is built.
- **B:** `AppTestHarness` uses a frozen manual clock. `HassetteHarness` (framework-internal) uses the system clock unless a clock is passed in.
- **C:** Both use the system clock. Freezing swaps in a manual clock while running: `serve()` gets kicked so it re-sleeps on the new clock (today's semantics, minus the patch).

| | A | B | C |
|---|---|---|---|
| App tests deterministic by default | Yes | Yes | No |
| Framework real-time scheduler tests keep working | No (~30 files to migrate) | Yes | Yes |
| App tests relying on real-time firing break | Yes (bedtime and about 5 others) | Yes (same) | No |
| The instance's clock can change while it runs | No | No | Yes (swap at freeze) |
| A start instant before `on_initialize` becomes trivial | Yes | Yes | No |
| What peers do | Go, tokio, ADTF, FakeTimeProvider (frozen from the start) | Same, for the app-facing harness | HA (wall time until frozen) |

**Recommendation** (pre-challenge; the Ratified line is what holds): B. App tests get the deterministic default every peer except HA uses, and the clock never changes on a running instance. Framework tests of the real `serve()` timing keep the system clock. The hautomate tests that rely on real-time firing migrate to advancing time, which the migration docs cover.
**Pick A instead if** you want one default for both harnesses and accept migrating the framework's scheduler tests. **Pick C instead if** breaking hautomate's real-time tests costs more than a clock that can be swapped while running.
**Reversibility:** hard (once released, changing the default changes what users' tests see)
**Ratified:** Chose A (both harnesses default to a manual clock frozen at wall-now when constructed) over an app-only default (B) and system-until-frozen (C), so there is one deterministic default and no clock swap on a running instance, accepting migration of about 30 framework test files and hautomate's real-time tests. `HassetteHarness` gains a `clock=` argument, so the few framework tests that exercise the system clock's real sleep can pass one; the rest migrate to advancing time. A framework test that wants a chosen start passes `clock=ManualClock(start)`. `start=` (initial now) and `clock=` (which kind of clock) answer different questions, so each harness keeps the one it needs (challenge finding).

### D7: What does the public firing API look like?

**Situation:** Today `AppTestHarness` has a sync `advance_time()` that doesn't fire anything, plus an async `trigger_due_jobs()` (`testing/_time_control.py`), and `SchedulerService.trigger_due_jobs()` serves both harnesses and `tests/support/scheduler_dispatch_helpers.py`. Under D4, advancing fires the due jobs, so `trigger_due_jobs` has nothing left to do except "settle what's already due".

**Deciding factor:** One obvious way to make time pass and see its effects.

**Options:**
- **A:** `advance_time(...)` becomes async: it steps, fires and settles, then returns the number of jobs fired. `trigger_due_jobs` is deleted from `AppTestHarness` and `SchedulerService`. `await harness.advance_time()` with no arguments (a zero advance) settles whatever is already due.
- **B:** Same as A, but `trigger_due_jobs()` stays, renamed or not, as "settle what's due now" without moving time.
- **C:** `advance_time` stays sync and fire-and-forget, and a separate `await harness.settle()` waits for what fired.

| | A | B | C |
|---|---|---|---|
| Ways to make time pass | 1 | 1, plus a settle-only | 2 calls every time |
| Can forget to await what fired | Only where a type checker or `filterwarnings = error` covers the tests (hassette's suite does; hautomate's doesn't) | Same as A | Yes |
| hautomate changes | 30 `advance_time` calls gain `await`, 24 `trigger_due_jobs` calls deleted | `await` added; 24 calls stay | 24 calls renamed to `settle` |
| Leaves room for #1339's helper | Yes (the helper adds the drain) | Yes | Yes |
| What peers do | ADTF, Rx, FakeTimeProvider (advance fires) | Same | HA (separate tick and fire) |

**Recommendation:** A. Advancing already fires jobs, so making it awaitable and returning the count is the whole API. A zero advance covers "settle what's due" with no second name.
**Pick B instead if** "settle without advancing" reads as a different intent and you want it named. **Pick C instead if** you want `advance_time` to stay sync for tests that assert in between, at the cost of a forgettable second call.
**Reversibility:** hard once released
**Ratified:** Chose A (`advance_time` becomes async, fires and settles, and returns the number of jobs fired, and `trigger_due_jobs` is deleted from `AppTestHarness` and `SchedulerService`) over keeping a settle-only name (B) and a sync advance plus `settle()` (C), so there is one way to make time pass, accepting that hautomate's call sites change and that a missed `await` only warns (`RuntimeWarning`) unless the suite escalates warnings or type-checks its tests. The migration section gives the catch: `grep -rn "advance_time(" | grep -v await`, then one run with `-W error::RuntimeWarning`. Keeping the name over a rename that would fail loudly was chosen in the re-challenge.

### D8: How does a test set an absolute time, and does a start instant arrive in this change?

**Situation:** `freeze_time(instant)` today means "patch now() to this instant". It can only be called after the harness is entered, so jobs registered in `on_initialize` are scheduled against wall time (#1342's probe). Under D6, an app harness's clock is already frozen, so "freeze" now just means "set". #1342 wants a start instant chosen before `on_initialize` and assumed it needed #1330's staged startup. Once the clock exists at harness construction, a constructor argument is enough (research brief §b).

**Deciding factor:** Pick the start time the way peers do, before the app starts, with no staged startup.

**Options:**
- **A:** Add a constructor argument, `AppTestHarness(App, config=..., start=Instant(...))`, defaulting to wall-now. Rename `freeze_time(instant)` to `set_time(instant)`. It sets an absolute time and settles, firing each due job once (the jump from D5). Moving backwards raises. #1342's start-instant criterion moves here, and #1342 stops depending on #1330 for it.
- **B:** Keep the name `freeze_time(instant)` with the same set-and-settle meaning. No constructor argument; the start instant stays with #1342 and #1330.
- **C:** Same as A, but setting time moves the clock without settling and fires nothing. Only `advance_time` fires.

| | A | B | C |
|---|---|---|---|
| Jobs registered in `on_initialize` see the chosen time | Yes | No (still after entry) | Yes |
| The name matches what it does | Yes | No (it's always frozen) | Yes |
| hautomate changes | 104 calls renamed (mechanical) | None | 104 renamed |
| Provides D5's jump | Yes | Yes | No |
| What peers do | FakeTimeProvider `startTime` + `SetUtcNow`; tokio `start_paused`; NetDaemon `AdvanceTo` before construction | HA freezer `move_to` | FakeTimeProvider `SetUtcNow` (which fires timers, so not quite C) |

**Recommendation:** A. A constructor start instant is the peer norm, and it's nearly free once the harness builds its clock. "Freeze" stops meaning anything when the clock is always frozen. The rename is a mechanical find-and-replace.
**Pick B instead if** you'd rather not touch 104 hautomate call sites in this change and leave the start instant to #1342. **Pick C instead if** you want exactly one operation that fires jobs, and the jump case tested some other way.
**Reversibility:** hard once released
**Ratified:** Chose A (a `start=` constructor argument defaulting to wall-now, and `freeze_time` renamed to `set_time`, which sets an absolute time, settles, fires each due job once, and raises if moved backwards) over keeping `freeze_time` (B) and a set that fires nothing (C), so jobs registered at startup see the chosen time and #1342 stops needing #1330 for it, accepting a rename of 104 hautomate call sites. The migration docs point calls that only set the initial time to `start=`. Folding `set_time` into `advance_time(to=...)` was considered and rejected, because it would blur D5's step-versus-jump split (challenge finding). `set_time` and `start=` take an `Instant` or a `ZonedDateTime` and convert either to the clock's `tz`, so `now()` is always in the clock's zone and the zone has one source. A `ZonedDateTime` in another zone names the same instant but no longer carries its own zone, so a test that relies on local wall-clock times (`Once("07:00")`, `Daily`) sets `timezone` in its harness config. The migration section says so, since hautomate's Chicago-zoned calls run with no `timezone` configured (re-challenge).

### D9: When does a trigger read "now": when it's constructed, or when its job is registered?

**Situation:** `Once(at="07:00")` reads `date_utils.now()` in its constructor (`scheduler/triggers.py:251`) to pick today or tomorrow, and it raises for `if_past="error"` there too. `CronTrigger` validation (`scheduler/classes.py:49`) and the `parse_entity_time` helper (`triggers.py:93`, which calls `today_at`) also read now when constructed. Under D1, a trigger built inside an app's context reads the instance clock, so the normal case works. A trigger built outside any instance context (at module level, as a class attribute, or in a config validator) now raises `HassetteNotInitializedError`, where today it silently reads wall time. `Once` also keeps a stale day if it's registered much later than it was built.

**Deciding factor:** A trigger means the same thing whenever it's registered.

**Options:**
- **A:** Leave construction-time reads as they are. They follow the clock through D1, and building a trigger outside any instance context raises.
- **B:** Defer the reads. `Once` stores the spec and resolves today or tomorrow, plus the `if_past="error"` check, in `first_run_time(current_time)`, which the scheduler already calls with the clock's now (`scheduler/scheduler.py:676`). Cron validation parses without needing now (it validates against a fixed base).

| | A | B |
|---|---|---|
| A trigger built outside any instance context | Raises at construction | Works; resolves when registered |
| A trigger built long before it's registered | Stale day possible | Correct |
| When `if_past="error"` raises | At construction | At `schedule()` |
| Code change | None | `Once` and `CronTrigger` internals |
| `Once`'s identity | `once:<instant>`, fixed at construction | `once:<HH:MM>`, spec-based like `After`, `Every`, `Cron` and `EntityTime` |
| What peers do | None found | AppDaemon `run_once(cb, "07:00")` resolves the time at the registration call; it has no separate trigger object |

**Recommendation:** B. The trigger then resolves against the clock the scheduler actually uses, so building a trigger never needs an instance and D1's raise can't fire from a module-level `Once(...)`. The change is small and contained to two classes. Raising at `schedule()` is where the user's await already surfaces registration errors.
**Pick A instead if** the `if_past="error"` raise at construction is a contract users rely on, for example in a config validator that builds triggers early.
**Reversibility:** easy
**Ratified:** Chose B (`Once` and `CronTrigger` resolve against the time passed in at registration, and `parse_entity_time`, the `today_at` helper `EntityTime` uses, takes its caller's `current_time`, through `first_run_time(current_time)`, and validate cron syntax against a fixed base) over construction-time reads (A), so a trigger means the same thing whenever it's registered and never needs an instance to be built, accepting that `if_past="error"` now raises at `schedule()` rather than at construction. `Once` stores only its spec and resolves like `After`, keeping nothing after `first_run_time`, so a `Once` object stays immutable and safe to share across registrations and app instances. Its `trigger_id` becomes spec-based, like every other trigger's: `once:<HH:MM>` for a string input and `once:<ISO instant>` for a `ZonedDateTime` input. `trigger_detail` is unchanged. A same-named `Once("07:00")` re-registered while the first is still pending therefore compares as unchanged, as `After` already does, and the comment at `triggers.py:301-302` that justified an instant-based id is removed (re-challenge).

## Assumed

- `SyncExecutor.submit()` runs the callable in a copy of the submitting context, so a value looked up through `HASSETTE_INSTANCE` reaches `AppSync` handlers on worker threads. Evidence: `src/hassette/core/sync_executor.py:202-215` (`copy_context()` + `ctx.run`). A test pins this, per #4735's acceptance criteria.
- Each harness sets `HASSETTE_INSTANCE` before any of its components start, and tasks spawned from there inherit it, so `serve()`, its dispatches and every timestamp parsed during startup resolve the instance's clock and timezone, and concurrent `AppTestHarness` instances under `asyncio.gather` each resolve their own. This is a build change, not a fact today: `AppTestHarness` builds its `HassetteHarness` with `skip_global_set=True` and enters `context.use(HASSETTE_INSTANCE, ...)` only after `harness.start()` (`src/hassette/testing/app_harness.py:306-334`). Under D1 that ordering would make every current-time read in `serve()` and its dispatches raise, and would convert startup timestamps in the system zone. The build moves the `context.use` entry to before `harness.start()`, and before `exit_stack.push_async_callback(harness.stop)`, so the reset unwinds after `stop()` and teardown still resolves the instance. `HassetteHarness` without `skip_global_set` already sets it in its constructor (`src/hassette/testing/_harness.py:103-104`). Evidence for inheritance: `tests/integration/test_app_harness_concurrency.py`.
- Every scheduler read of "now" already goes through `date_utils.now()`. Making `date_utils.now()` and `active_tz()` delegate to the resolved clock therefore moves the scheduler, `App.now()` (`app/app.py:307-309`), the state `time_since_last_*` properties, the duration-hold adapter's synthetic event stamp and elapsed time (`core/duration_hold_adapters.py:44, 71`), `app_lifecycle_instances.py:513` and the testing factories (`testing/_factories.py:57, 169`) with no per-site edits. Evidence: the grep in the seam audit (`design/audits/2026-12-11-testing-milestone-seams/scheduler.md`, Seam B), re-run 2026-12-12.
- The 30 s cap in `MAX_SLEEP_SECONDS` exists to re-check wall time after clock jumps or a suspend. The system clock's sleep keeps it, and a manual clock never needs it. Its tests in `tests/unit/core/test_scheduler_service_sleep.py` move with it to the system clock. Evidence: `scheduler_service.py:31, 176-190`.
- The `queued`-mode deadlock documented on `trigger_due_jobs` (`scheduler_dispatch.py:519-525`) comes from awaiting dispatches one after another in a single loop. `serve()` spawns dispatches concurrently, so the deadlock goes away when `trigger_due_jobs` is deleted. A test pins queued-mode jobs settling across an advance. Evidence: the docstring at `scheduler_dispatch.py:519-525`; spawning at `scheduler_service.py:115-116`.
- Production keeps exactly one live `Hassette` per process. Evidence: CLAUDE.md "Rules that bite everywhere", `.claude/rules/core-startup.md` (Process model).
- The audit's probe (`design/audits/2026-12-11-testing-milestone-seams/probes/scheduler_serve_race.py`) turns into a regression test: register a job, advance past it, register a second job, and the count of fired jobs is consistent.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- Components that hold `self.hassette` (`Scheduler`, the `SchedulerDispatch` mixin, the job queue, `App.now()`, the app-lifecycle `flagged_at` stamps) read `self.hassette.clock` directly; the `date_utils` context lookup serves only code without a reference: D1's own split, and mocks with no instance in context keep working.
- `AppTestHarness(timezone=...)` added: D8 says tests that rely on local wall times set `timezone` in the harness config, and `AppTestHarness` had no way to set `HassetteConfig.timezone`.
- `create_state_change_event` passes the shared stamp as `last_changed`/`last_updated` but not `last_reported`, which it never set before; passing it would add a key to every factory-built state.
- The `dispatch_at_fire_time` test helper takes the job off the heap before moving the clock, so `serve()` doesn't fire it a second time.
- `TestNowImportInvariant` (`tests/unit/core/test_framework_injection_points.py`) deleted: it guarded `mock.patch` of `date_utils.now`, which no longer exists.
- `ManualClock`'s default start is wall time truncated to the whole second: fire times round to the second, so a fractional start made `run_in(job, 1)` plus `advance_time(seconds=1)` miss about half the time.
- The sleep task lands in the scheduler's bucket through the loop's task factory, so `pending_work()` excludes it by identity rather than relying on it being outside the bucket.
- `simulate_state_change` (and `simulate_attribute_change` through it) stamps the new state at the clock's time, or one microsecond after the entity's stored `last_updated` when the clock hasn't passed it; `create_state_change_event` gains `timestamp=` for this. Under D6's frozen default, consecutive changes otherwise got equal stamps, and `StateProxy` (and `StateManager`'s cache) drop a state no newer than the stored one. Chosen by the user over raising on an unmoved clock and over relaxing the production checks; relaxing `last_updated` as content identity is left for its own issue. Framework tests that send events directly seed at the epoch (`tests/integration/bus/helpers.py` `seed`) or advance the clock.

## Addendum

- 2026-12-12 (PR #4768 review): D9's `Once.trigger_id` now carries the parsed, zero-padded time and `if_past` (`once:07:05:if_past=tomorrow`; a `ZonedDateTime` input uses its UTC instant), so equivalent spellings match and an `if_past`-only change compares as changed (closes KI-003). Harness `last_updated` stamps are now UTC in Home Assistant's format, because `StateProxy` compares the strings and local-offset stamps sorted wrongly across a DST fall-back.
- 2026-12-13 (#4765, spec 174): `last_updated` is no longer state identity. `StateProxy` applies every event and takes the fetched state on a re-sync, and the harness stamps seeds and simulated changes with its clock's time. The Build section's notes on `stamp_after_stored`, newer-stamp drops, and epoch seeding in the bus `seed()` helper, and the sentence above about `StateProxy` comparing stamp strings, describe the code before that change.
