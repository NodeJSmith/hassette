---
proposal: "Settle what AppTestHarness's drain means (#1346) and how its clock is owned and advanced (#1339, #1342, #661), using how peer test harnesses define 'settled' and scope test clocks."
date: 2026-12-04
status: Draft
motivation: "The drain contract is undefined: it warns on every simulate call because of always-live service tasks, and tests await private app attributes. Time control is process-global and only callable after startup, so jobs created in on_initialize are scheduled against wall time."
constraints: "Pre-v1: clean breaks, no compat shims. Framework whose callers live in other repos."
depth: normal
---

# Research Brief: Harness Drain Semantics and Clock Ownership

**Initiated by**: prior-art research for #1346 (drain contract), #1339 (advance-and-run), #1342 (per-harness clock) and #661 (autojump clock).

## Bottom line

- **Peers agree that "settled" excludes pending timers.** HA's `async_block_till_done`, trio's `wait_all_tasks_blocked`, Go's `synctest.Wait` and tokio all treat work that is sleeping on a timer as idle. Advancing time is what fires it. Hassette's drain does the opposite: it waits out an app-level debounce in real time, and its docstrings tell users to pass a `timeout=` larger than the debounce window. #1346 should define debounce, throttle and duration-hold windows as *settled, reported as pending timers*. Then #1339's advance is what fires them. For that to work, those sleeps have to run on the harness clock. PR #4590's `sleep_for_hold` seam already does this for duration holds.
- **Peers decide what counts as work where it is created, not per operation.** HA splits `async_create_task` (block_till_done waits for it) from `async_create_background_task` (it does not), inside one `hass` per test. Go and trio include everything spawned inside the bubble or run. No peer tracks causality per simulated event. #1346's "operation identifiers" direction is heavier than anything peers do. One harness runs one app, the same boundary as HA's one `hass` per test. So the boundary can be ownership: the app's bucket, plus bus work spawned for the app's listeners, minus long-lived service tasks. Hassette already has the machinery: the harness installs `make_task_factory`, which files even a raw `asyncio.create_task` under the ambient `CURRENT_BUCKET`.
- **Move the lingering-task warning to context exit and diff it against a baseline.** HA's `verify_cleanup` snapshots `asyncio.all_tasks()` at setup and fails only on tasks *new* at teardown. Timers marked `cancel_on_shutdown` are exempt, and a marker opts a test out. That approach meets #1346's "report leaked work without treating service tasks as leaks", and it removes today's warning on every simulate call.
- **Hassette's timeout diagnostics are already richer than any peer's.** HA has no drain timeout at all: it logs pending tasks at DEBUG every 60 s and relies on pytest-timeout. Textual raises a bare `WaitForScreenTimeout`. #1346's structured-fields criterion goes past what peers offer. Keep it, but it isn't the hard part.
- **Outside HA, peers combine advance and run (#1339).** AppDaemon-Test-Framework's `fast_forward`, NetDaemon/Rx `AdvanceBy`, .NET `FakeTimeProvider.Advance` and tokio's `advance` each fire due work as part of advancing. HA uses three calls, the same as hassette: `freezer.tick()`, then `async_fire_time_changed()`, then `async_block_till_done()`. The 2026-05-30 brief said HA's helper does both; it doesn't move the clock. The combining peers also **step through due times**: a repeating job fires once per period crossed, at its own timestamp. Hassette's `trigger_due_jobs` snapshots once at the final time, so `advance(hours=1)` with `run_every(60)` fires once. #1339 doesn't address this, and it is the decision that matters more than the name.
- **Per-instance clocks are the norm (#1342), and every peer picks the time before startup.** Rx/NetDaemon, FakeTimeProvider, trio, Go, tokio and looptime all scope the clock to an instance, a run or a loop. Only freezegun and time-machine are process-global, and HA accepts that by running tests one at a time per xdist worker. Every peer sets the clock before the code under test starts: NetDaemon calls `AdvanceTo` before constructing the app, FakeTimeProvider takes it in its constructor, tokio has `start_paused`, and Go and AppDaemon-Test-Framework start at a fixed 2000-01-01. Hassette is the outlier with "wall time until you call `freeze_time`". A constructor argument is enough, so #1342 doesn't need #1330's staged startup. Its `blocked_by #1330` link may be stronger than necessary.
- **Autojump (#661) is possible on asyncio but isn't worth it now.** aiotools' `VirtualClock` does it in about 50 lines by patching `loop.time` and `selector.select`, and looptime does it in a mature form. Both virtualize *loop* time, though, while hassette's scheduler reads the wall-clock `date_utils.now()`. Autojump also needs heuristics in any asyncio harness that uses threads: looptime has 42 no-op cycles, executor syncing and an `idle_timeout`. Without them, the drain's own timeout jumps to expiry while a sync handler is still running on the executor. The peers that make autojump clean (trio, Go, tokio) own their runtime. A stepping advance helper plus harness-clock sleeps gets most of the payoff deterministically. Answer #661's investigation question as "yes, but no", and park it.

## Hassette today (facts the issues don't state)

- `make_task_factory` (`src/hassette/task_bucket/task_bucket.py:515`) is installed by the harness (`src/hassette/testing/_harness.py:382`). It registers every new task in the ambient `CURRENT_BUCKET`, so a raw `asyncio.create_task` inside an app handler lands in `app.task_bucket` and the drain sees it. `CURRENT_EXECUTION_ID` (`src/hassette/context.py:36`) is already a per-handler/job id that spawned subtasks inherit. Together these come close to the "causality" #1346 asks for.
- Ownership by inheritance stops at the bus. Handler tasks are spawned from the bus dispatch loop's context, not the `simulate_*` caller's context, so a ContextVar set by the caller doesn't reach them unless the event carries it. (Inferred from the dispatch design in PR #4590. Not traced line by line.)
- App-level debounce runs `asyncio.sleep(debounce)` inside an app-bucket task (`src/hassette/bus/rate_limiter.py:125`), so the drain waits it out in real time. Throttle already takes an injectable `clock`. Duration holds go through the swappable `sleep_for_hold` (`src/hassette/bus/duration_timer.py:24`).
- `trigger_due_jobs` takes one snapshot of due jobs at the current frozen time, and repeats re-enqueued during dispatch are skipped (`src/hassette/testing/_time_control.py`, docstring).
- `freeze_time` patches the single seam `hassette.utils.date_utils.now`, which every scheduler read goes through (`scheduler_service.py:112,186`, `scheduler.py:676`, `triggers.py`). One seam makes scoping cheap.
- `TaskBucket.run_in_thread` delegates to `SyncExecutor.submit`, which its docstring says "handles context propagation". A ContextVar-held clock should therefore reach sync handlers. The test #1342 asks for would confirm it.
- In hautomate, `tests/test_bedtime.py:154,180` awaits `harness.app._current_task` after a drain. That task is spawned with `self.task_bucket.spawn(...)` (`bedtime.py:460`), so the drain should already cover it. The private await may be left over from the race #4590 fixed. Deleting it and running the test would settle that.

## (a) What "settled" means

| Peer | Name | Waits for | Timers / debounce | On timeout |
|---|---|---|---|---|
| HA core | `hass.async_block_till_done(wait_background_tasks=False)` | Loops until `hass._tasks` is empty, skipping the current task and cancelling ones. Background tasks are included only with the flag. | Not waited for. Debouncer uses `loop.call_later`. Tests fire it with `async_fire_time_changed` | No timeout. A DEBUG log of pending tasks every `BLOCK_LOG_TIMEOUT` (60 s) |
| HA core teardown | `verify_cleanup` (autouse) | Diffs tasks against the set at setup | Lingering `TimerHandle`s fail the test unless the job is `cancel_on_shutdown`. `expected_lingering_tasks/timers` markers opt out | `pytest.fail("Lingering task after test ...")` |
| trio | `trio.testing.wait_all_tasks_blocked(cushion)` | Every task in the run is blocked | A task sleeping counts as blocked | None (caller wraps it) |
| Go 1.25 | `synctest.Wait()` | Every goroutine in the bubble is "durably blocked". Mutex or I/O waits are not durable. | A sleep is durable, so it counts as settled | None |
| Textual | `pilot.pause()` / `wait_for_scheduled_animations()` | A snapshot barrier: messages queued *at call time* are processed. Then a CPU-idle heuristic (`process_time` vs `monotonic`) | Animations have their own method | `WaitForScreenTimeout`, no detail |

What carries over to hassette:
1. **A timer is not work.** Every runtime-level peer says this. "Settled" should mean no event in transit and no *runnable* owned work. Owned work that is sleeping on the harness clock counts as settled and goes in the result or diagnostics as pending timers.
2. **The boundary is ownership decided at spawn, plus an explicit background class.** HA's create_task/background_task split corresponds to hassette's app-owned work versus service loops. The bus bucket currently mixes the two. The fix is to classify at spawn: bus work done for an app's listener goes to (or is tagged for) that app, and long-lived service tasks are marked background. A global "all buckets empty" check is wrong for the reason #1346 gives.
3. **Report lingering work once, at exit, as a baseline diff.** Take the baseline after startup reaches `RUNNING`.
4. **Names:** `block_till_done`, `wait_all_tasks_blocked`, `Wait`, `pause`. No name has won out. `drain()` fits hassette's existing `DrainFailure`/`DrainTimeout`/`DrainError`, so the exceptions don't need renaming.

## (b) How clocks are scoped and set

| Peer | Scope | Set before start | Advance runs due work | Autojump |
|---|---|---|---|---|
| HA core | Process-global (freezegun `freezer` fixture; the dev docs say "never patch datetime yourself") | `freezer.move_to()` before setup | No. `async_fire_time_changed(dt)` runs loop `TimerHandle`s due by `dt`, with `utcnow` patched to `dt` | No |
| AppDaemon-Test-Framework | Per `HassMocks` scheduler | Default 2000-01-01. `sim_set_start_time` raises once any callback is registered | `fast_forward(n).minutes()` steps callback by callback, setting `now` to each run time and refiring repeats | No |
| AppDaemon (runtime) | Instance config `starttime`/`timewarp` | Yes, a startup option | Real scheduler, accelerated | Time warp only |
| NetDaemon / Rx | `TestScheduler` instance injected into the app constructor | `AdvanceTo(...)` before `new App(..., scheduler)` | `AdvanceBy` runs each item at its own virtual time | No (`Start()` runs everything) |
| .NET `FakeTimeProvider` | Instance | Constructor `startTime` | `Advance` fires timers (the docs' periodic counter reaches 3) | `AutoAdvanceAmount` per read |
| trio `MockClock` | Per `trio.run` | Yes | `jump()` | `autojump_threshold` |
| Go `synctest` | Per bubble; goroutines join by spawn ancestry | Fixed 2000-01-01 UTC | Implicit | Yes, when the bubble is durably blocked |
| tokio | Per current-thread runtime | `start_paused = true` | `advance()` fires sleeps | Yes, when the runtime has no work |
| looptime | Per event loop; loop time only, not wall time | `start=` marker | Implicit | Yes, with `noop_cycles=42`, executor syncing, `idle_timeout` |
| aiotools `VirtualClock` | Per loop (patches `loop.time` and `selector.select`) | Starts at 0 | Implicit | Yes |
| freezegun / time-machine | Process-global | Decorator or context | No | No. freezegun needs `real_asyncio=True` to keep loops working |

What carries over to hassette:
1. **Scope the clock the way Go scopes a bubble.** Hold a mutable per-harness clock object in a ContextVar that `date_utils.now()` reads, and set it in `__aenter__` before any service spawns. Every harness task inherits it, and advancing mutates the shared object, so tasks spawned earlier see the change too. This follows the ContextVar pattern already in `src/hassette/context.py`, and it removes `FREEZE_TIME_LOCK`. Code outside any harness falls back to wall time.
2. **Take the clock in the constructor.** `AppTestHarness(App, config=..., now=Instant(...))`, or something equivalent, fixes the on_initialize bug without staged startup. Whether the default should be frozen at construction time (Go/ADTF/tokio style) or wall time until frozen (HA style) is a real choice. A frozen default makes `advance_time` work without `freeze_time`, but it changes behavior for tests that currently rely on real `run_in` firing.
3. **Step through due times when advancing.** Repeat: find the earliest due job up to the target, set the clock to its time, run it, drain. Stop when nothing is due before the target, then set the clock to the target. ADTF, Rx and FakeTimeProvider all work this way. HA's single firing per call is the exception, and its users call it repeatedly to make up for it.
4. **Put debounce and duration sleeps on the harness clock.** This is what joins (a) and (b). Once they sleep on the harness clock, the drain can treat them as settled and the advance helper fires them. #4590's `sleep_for_hold` seam is the precedent. Generalize it to a harness-clock `sleep()` that the rate limiter uses too.

## Recommendations per issue

- **#1346: lighter than written.** Define settled as no event in transit, no runnable app-owned work, and harness-clock timers reported rather than awaited. Draw the boundary by ownership at spawn plus a background marker for service tasks. Drop the per-operation identifiers, which no peer uses. Replace the per-simulate warning with an exit-time baseline diff, modeled on HA's `verify_cleanup`. Name it `drain()`. Expect one behavior change: tests that currently rely on simulate waiting through a debounce will need an advance.
- **#1339: heavier on semantics, lighter on API.** Peers outside HA have only the combined form. Pre-v1, consider making `advance_time` itself async: step, run, drain. Keep `trigger_due_jobs` for "run what's due now", and drop the opt-out flag. The main decision is whether advancing steps through due times or uses a single snapshot. Stepping matches the combining peers.
- **#1342: as written, minus the blocker.** A ContextVar clock object created at construction, with a start-time argument, removes the lock and the dependency on #1330. Keep the criterion for executor threads and pre-existing tasks, and add one for harness-clock `sleep()`.
- **#661: answer and park.** Yes, asyncio loop time can be hooked (aiotools, looptime). It isn't worth doing while the scheduler reads wall time and sync handlers run on threads. Reopen if tests still need real sleeps after harness-clock sleeps and stepping advance land.

## Sources

- HA `async_block_till_done`, `async_create_background_task`, `BLOCK_LOG_TIMEOUT`: https://github.com/home-assistant/core/blob/dev/homeassistant/core.py
- HA `async_fire_time_changed` (now in the in-repo `pytest-homeassistant` package): https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/common.py
- HA `verify_cleanup`, lingering markers, freezegun patches: https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/plugins.py
- HA Debouncer (`call_later`): https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/debounce.py
- HA test guidance ("Use the freezer fixture"): https://contributors.home-assistant.io/core/development/tests/
- AppDaemon-Test-Framework `time_travel` and scheduler mock: https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/appdaemontestframework/appdaemon_mock/scheduler.py
- AppDaemon `starttime`/`timewarp`: https://appdaemon.readthedocs.io/en/latest/CONFIGURE.html
- NetDaemon scheduler testing with `TestScheduler`: https://netdaemon.xyz/docs/user/extensions/extensions_scheduling/
- .NET FakeTimeProvider: https://learn.microsoft.com/en-us/dotnet/core/extensions/timeprovider-testing
- trio MockClock and `wait_all_tasks_blocked`: https://trio.readthedocs.io/en/stable/reference-testing.html
- Go `testing/synctest`: https://pkg.go.dev/testing/synctest, https://go.dev/blog/testing-time
- tokio `pause`, `start_paused`: https://docs.rs/tokio/latest/tokio/time/fn.pause.html, https://docs.rs/tokio/latest/tokio/attr.test.html
- looptime README, nuances, configuration: https://github.com/nolar/looptime (docs/nuances.rst, docs/configuration.rst)
- aiotools `VirtualClock`: https://github.com/achimnol/aiotools/blob/main/src/aiotools/timer.py
- Textual Pilot `pause`, `_wait_for_screen`, `wait_for_idle`: https://github.com/Textualize/textual/blob/main/src/textual/pilot.py, https://github.com/Textualize/textual/blob/main/src/textual/_wait.py
- freezegun `real_asyncio`: https://github.com/spulec/freezegun/blob/master/README.rst

Searches used `exa-search`. Two pages it couldn't crawl (looptime's and whenever's readthedocs) were read from the repositories' raw sources instead. pyscript wasn't surveyed separately: its tests run on HA's `hass` fixture.
