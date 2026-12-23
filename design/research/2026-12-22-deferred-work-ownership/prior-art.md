---
topic: "Per-app deferred bus work: listing, ownership and clock choice"
date: 2026-12-22
status: Draft
---

# Prior Art: Per-App Deferred Bus Work

Search used exa-search; no WebSearch fallback. Source read from shallow clones (commits: AppDaemon c8229b46, HA core 454105a4, pyscript 7167c383; NetDaemon, tokio, trio, reactive at HEAD) and raw files from dotnet/runtime and dotnet/extensions `main`.

Links: AD = https://github.com/AppDaemon/appdaemon/blob/c8229b46/appdaemon ; HA = https://github.com/home-assistant/core/blob/454105a4 ; PS = https://github.com/custom-components/pyscript/blob/7167c383/custom_components/pyscript ; ND = https://github.com/net-daemon/netdaemon/blob/HEAD/src

## The Problem

An event bus that debounces handlers or waits out a state hold finishes the dispatch while the work is still pending. Test tools, teardown and failure reports then need to know what an app still has waiting, what is running, and who owns it. (#4736)

## How We Do It Today

- A debounce is a task in the app's `Bus` bucket (`bus/rate_limiter.py`); a duration hold is a task in `BusService`'s bucket (`bus/duration_timer.py`). Each listener has at most one of the two, since `Listener.create` refuses to combine them. Neither exposes a due time.
- Both sleep with `asyncio.sleep` (monotonic). The throttle window reads `time.monotonic`.
- The scheduler already answers "waiting or running" by subtraction: `SchedulerService.pending_work()` is its bucket minus `serve()` and its sleep.
- `Clock.sleep_until` follows wall time, re-reading it at least every 30 s.

## Patterns Found

### 1. Deferred hold is a first-class scheduler entry, grouped by app
- **Used by**: AppDaemon.
- **How it works**: `listen_state(duration=)` calls `sched.insert_schedule` with `__entity`/`__new_state` kwargs; the handle is stored back into the listener's kwargs as `__duration` and cancelled when the value changes again (threads.py ~766-812). The entry lives in `schedule[app][handle]`, is mirrored as an `admin` entity `scheduler_callback.<handle>` (app, execution_time, function, kwargs), and is returned by `get_scheduler_entries()` / `info_timer()`.
- **Strengths**: listable with owner and due time by operators, apps and the admin namespace; teardown is one `schedule.pop(app)`.
- **Weaknesses**: no kind field (`type` is None for duration entries; they are recognised only by the `__entity` kwarg). The entry is removed right after `dispatch_worker` queues the callback, so "running" is not in this record. AppDaemon has no debounce in the code grepped (`debounce` had no hits under appdaemon/).
- **Example**: AD/state.py (around line 370), AD/scheduler.py `insert_schedule`, `exec_schedule`, `get_scheduler_entries`
- **Read**: AppDaemon: AD/state.py, AD/scheduler.py, AD/threads.py

### 2. Deferred hold is a bare loop timer handle held in a closure; no registry
- **Used by**: Home Assistant core; NetDaemon (Rx analogue); pyscript (coroutine-local variant).
- **How it works**: HA automation `for:` stores `unsub_track_same[entity]` / `pending_timers[key]` = cancel callable from `async_call_later` (`loop.call_at(loop.time()+delay)`). `Debouncer` holds one `TimerHandle`. NetDaemon `WhenStateIsFor` is Rx `.Throttle(timeSpan, scheduler)`. pyscript `state_hold` is `true_entered_at = loop.time()` plus `asyncio.wait_for(queue.get(), remaining)`.
- **Listing**: only by walking loop internals. `get_scheduled_timer_handles` returns `loop._scheduled`; HA uses it in production (`_cancel_cancellable_timers`, only `HassJob(cancel_on_shutdown=True)`) and in tests (`verify_cleanup` fails on lingering timers, with `expected_lingering_timers` as an opt-out; `async_fire_time_changed` fires due handles).
- **Strengths**: no bookkeeping to keep in sync; cancel is the handle.
- **Weaknesses**: owner is not recorded on the handle; tests depend on private asyncio attributes and on `handle._args` shape. No operator-facing list of pending holds was found in the files read.
- **Read**: HA: HA/homeassistant/helpers/event.py, helpers/trigger/entity_trigger.py, components/homeassistant/triggers/state.py, helpers/debounce.py, core.py, packages/pytest-homeassistant/.../plugins.py and common.py; NetDaemon: ND/HassModel/NetDaemon.HassModel/StateObservableExtensions.cs; pyscript: PS/decorators/state.py

### 3. Per-owner task registry, cancelled at teardown
- **Used by**: HA config entries, AppDaemon, NetDaemon, pyscript (partial).
- **How it works**:
  - HA: `ConfigEntry._tasks` and `_background_tasks`; on unload it runs `async_on_unload` callbacks, cancels background tasks, waits up to 10 s for both sets and warns about stragglers. Task names carry title, domain, entry_id. Timers are not tracked: the integration must register their unsub with `async_on_unload`. A `Debouncer`'s finish task is created with `hass.async_create_task`, i.e. not in the entry's sets.
  - AppDaemon: `futures[app]` (self-removing via done callback) holds async callbacks and `create_task` tasks. `terminate_app` runs `terminate()`, then clear callbacks, cancel futures, clear services, drop schedule. So tasks a handler starts through the API are owned and cancelled; raw `asyncio.create_task` is not. Queued sync callbacks are guarded by the app `objectid`.
  - NetDaemon: per-app scoped `DisposableScheduler` cancels pending scheduled work on dispose; context disposal drains queued events, then background tasks, then cancels the token. `WhenStateIsFor` defaults to `Scheduler.Default` (obsolete overload), outside the scoped scheduler; its `isCompleted` flag suppresses emit on completion.
  - pyscript: `global_ctx.stop()` stops decorators (which cancel cycle and hold-off tasks); no cancel of already-running action tasks was found there.
- **Strengths**: deterministic teardown.
- **Weaknesses**: only covers what goes through the owner's spawn API.
- **Read**: HA: HA/homeassistant/config_entries.py, helpers/debounce.py; AppDaemon: AD/futures.py, app_management.py, adapi.py; NetDaemon: ND/.../DisposableScheduler.cs, AppScopedHaContextProvider.cs, DependencyInjectionSetup.cs; pyscript: PS/global_ctx.py, function.py

### 4. Failure in the deferred callback is logged under the owner's name at the dispatch wrapper
- **Used by**: AppDaemon, NetDaemon, pyscript; HA only partially.
- **How it works**: AppDaemon logs to `Error.<app>` (both `exec_schedule` and the worker). NetDaemon scopes an `ILogger` to the app's scheduler; `RunAction` catches and logs; `QueuedObservable` catches observer exceptions. pyscript `run_coro` catches and logs, with the AST context naming the script. HA: an exception in a raw timer callback reaches the loop exception handler, which logs "Error doing job" with a source traceback when available; no config-entry attribution there.
- **Note**: stdlib asyncio captures contextvars into `call_at` handles, and .NET `CreateTimer` captures `ExecutionContext` (TimeProvider.cs doc comment), so ambient owner context can survive a timer without a registry.
- **Read**: AppDaemon: AD/scheduler.py, threads.py; NetDaemon: NetDaemonScheduler.cs, QueuedObservable.cs; pyscript: PS/function.py; HA: HA/homeassistant/runner.py

### 5. Monotonic for relative delays, wall for appointments, and re-check for appointments
- **Used by**: HA (`async_call_later`, Debouncer), pyscript (state_hold, hold_off), tokio, trio, .NET TimeProvider, Rx.
- **How it works**: HA binds `loop.time = monotonic`; `call_later` is pure monotonic. Its point-in-time path converts wall to loop delay (`loop.time() + target - time.time()`) and re-arms if it fires early; it does not re-arm on a forward jump, so a forward step makes it late by up to the step (inferred from the code; matches the no-RTC reports above). pyscript uses `loop.time()`/`time.monotonic()`. tokio `Instant` and trio `perf_counter` are monotonic. .NET `GetTimestamp` is `Stopwatch`; `TokenBucketRateLimiter` comments that it avoids `DateTime.UtcNow` because the clock can change. Rx: relative `Schedule(TimeSpan)` goes to an OS timer; absolute times go through a queue with a `SystemClockChanged` handler that re-evaluates everything.
- **Strengths**: relative holds are immune to NTP steps and no-RTC boot.
- **Weaknesses**: on Linux, suspend time is not counted (man page), so holds stretch by the suspend; a due time shown to users must be converted to wall time and moves if the clock steps.
- **Read**: HA: helpers/event.py, runner.py; pyscript: decorators/state.py, timing.py; tokio: tokio/src/time/instant.rs; trio: src/trio/_core/_run.py; .NET: TimeProvider.cs, TokenBucketRateLimiter.cs; Rx: DefaultScheduler.cs, LocalScheduler.TimerQueue.cs

### 6. Wall-clock scheduler for everything, including relative holds
- **Used by**: AppDaemon.
- **How it works**: duration due time is `get_now() + duration` (`datetime.now(utc)` in realtime mode); the loop sleeps `asyncio.sleep(timestamp - now)` (monotonic) and then compares wall `timestamp <= now`.
- **Weaknesses (inferred from the code, no bug report found)**: backward step: hold fires late by the step. Forward step: not noticed until the sleep ends or something kicks the loop; if the loop is kicked, the hold fires early. DST is handled explicitly; clock steps are not detected in scheduler.py.
- **Strengths**: one timeline, one controllable clock (timewarp/time travel moves holds too), wall due time directly listable.
- **Read**: AppDaemon: AD/scheduler.py `loop`, `get_now`; AD/state.py

### 7. One fake clock moves timers; a separate operation models a wall step
- **Used by**: .NET FakeTimeProvider; HA test plugin, tokio and trio (partial).
- **How it works**: `FakeTimeProvider.Advance`/`SetUtcNow` move time and wake timers; `GetTimestamp` derives from the same value; `AdjustTime` changes UTC without affecting outstanding timers (it shifts their wake times), simulating an NTP step (PR https://github.com/dotnet/extensions/pull/5192, search excerpt). HA `async_fire_time_changed(dt)` runs every heap handle whose remaining monotonic time is within `dt - time.time()`, patching the helpers' utcnow/timestamp, and makes `runner.monotonic` freezegun-patchable. tokio `pause`/`advance` controls `tokio::time::Instant` only; trio `MockClock` controls trio's clock only; neither touches the system wall clock.
- **Read**: .NET: FakeTimeProvider.cs; HA: packages/pytest-homeassistant/.../common.py, patch_time.py (grep); tokio: tokio/src/time/clock.rs; trio: _mock_clock.py

### 8. Throttle/rate-limit windows: peers are inconsistent
- **Used by**: HA `Throttle` and `KeyedRateLimit` (wall); pyscript `hold_off` (monotonic); .NET `TokenBucketRateLimiter` (Stopwatch + own Timer).
- **How it works**: HA `Throttle` compares `utcnow()` (follows freezegun; a backward step extends the window). `KeyedRateLimit` stores `time.time()` and then arms `call_later` for the remainder. pyscript `hold_off` uses `time.monotonic()` while the same decorator's time windows use patchable `dt_now()`. .NET's limiter calls `Stopwatch.GetTimestamp()` directly, so FakeTimeProvider does not drive it. tokio: not examined for a rate limiter.
- **Read**: HA: util/__init__.py, helpers/ratelimit.py; pyscript: decorators/timing.py; .NET: TokenBucketRateLimiter.cs

### 9. Accepted limitation: pending holds are memory-only
- **Used by**: Home Assistant (documented); AppDaemon, pyscript, NetDaemon (by code shape: in-memory only, no persistence seen).
- **How it works**: restart or reload discards the wait; HA documents it rather than persisting (#56642 led to a docs warning, https://github.com/home-assistant/home-assistant.io/pull/19476, search excerpt).
- **Read**: HA: secondary: troubleshooting page and issue #56642 search excerpts; AppDaemon: AD/scheduler.py; pyscript: decorators/state.py; NetDaemon: StateObservableExtensions.cs

## Anti-Patterns
- Comparing wall timestamps to decide when a relative delay is due: a backward NTP step stalls the task for the size of the jump (https://philipptheserver.com/posts/clock-jump-scheduler/, a single blog post).
- Deriving "what is pending" from `loop._scheduled`: works for HA's tooling but relies on private attributes and carries no owner.

## Emerging Trends
- Injected time abstraction covering both `UtcNow` and monotonic timestamps with explicit "clock was adjusted" simulation (.NET TimeProvider). Note that library components may still bypass it (the rate limiter above).

## Gaps
- No NTP-step bug report specific to AppDaemon or to HA `for:`/debounce timers was found (exa queries on clock jumps; `gh search issues` on AppDaemon/appdaemon "clock jump" and home-assistant/core returned nothing). The HA reports are about wall-time triggers, not relative delays.
- No peer found that records "waiting on timer" versus "running" as a state on one deferred-work record. Closest: AppDaemon splits them across the scheduler entry (waiting) and worker/futures bookkeeping (running).

## Relevance to Us

- **No peer keeps a waiting-or-running record.** Waiting timers are listed from wherever they live (AppDaemon's scheduler, HA's loop heap), and running work is found through the owner's task set. A single record holding both, as #4736 proposes, is more machinery than any peer carries.
- **Hassette can list waiting timers without a registry**, because every waiting timer belongs to a routed listener that knows its owner. HA can't, which is why its tooling reads `loop._scheduled`.
- **Relative delays are monotonic in every peer but AppDaemon.** Moving debounces and holds onto the wall-time `sleep_until` would follow the one exception.
- **.NET's `TimeProvider` is the closest shape for the clock**: wall time and monotonic timers on one object, and one fake that moves both.

## Recommendation

Derive waiting timers from the listeners that own them and running work from the owner's task bucket. Give the instance clock a monotonic relative sleep, and keep `sleep_until` for appointments. Pending holds lost on restart is a limitation peers accept and document; nothing here changes it.

Coverage is good for AppDaemon, HA, pyscript and NetDaemon (source read). No NTP-step report was found for relative delays, so the risk on that path is read from code, not from an incident.

## Sources

| URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| AD/scheduler.py, state.py, threads.py, futures.py, app_management.py, adapi.py | code | yes | duration holds are ordinary scheduler entries keyed by app | Q1-3 |
| HA/homeassistant/helpers/{event,debounce,ratelimit}.py, helpers/trigger/entity_trigger.py, components/homeassistant/triggers/state.py, core.py, config_entries.py, runner.py, util/__init__.py | code | yes | loop timer handles, no registry; mixed clocks | Q1-4 |
| HA/packages/pytest-homeassistant/pytest_homeassistant/{common,plugins}.py | code | yes | test tooling reads the loop timer heap | Q1, Q3 |
| PS/decorators/{state,timing}.py, function.py, global_ctx.py, decorator.py | code | yes | holds are coroutine locals on loop.time | Q1-3 |
| ND/HassModel/.../StateObservableExtensions.cs, QueuedObservable.cs, AppScopedHaContextProvider.cs; ND/Extensions/.../DisposableScheduler.cs, NetDaemonScheduler.cs | code | yes | Rx operators plus scoped disposal | Q1-2 |
| https://github.com/dotnet/reactive (LocalScheduler.cs, DefaultScheduler.cs, LocalScheduler.TimerQueue.cs) | code | yes (excerpts) | relative = OS timer; absolute = re-evaluated on clock change | Q3 |
| https://github.com/dotnet/extensions/blob/main/src/Libraries/Microsoft.Extensions.TimeProvider.Testing/FakeTimeProvider.cs | code | yes | Advance vs AdjustTime | Q3 |
| dotnet/runtime TimeProvider.cs, TokenBucketRateLimiter.cs | code | yes | Stopwatch for elapsed; limiter bypasses TimeProvider | Q3-4 |
| tokio time/instant.rs, clock.rs; trio _core/_run.py, _mock_clock.py | code | yes | monotonic, pausable | Q3 |
| https://man7.org/linux/man-pages/man2/clock_gettime.2.html | man page | yes | CLOCK_MONOTONIC ignores clock steps and does not count suspend | Q3 |
| https://community.home-assistant.io/t/ha-container-does-not-respect-ntp-time-change-on-host-after-container-is-started/906800 | forum | yes | Pi 5 without RTC: `at:` triggers stay offset after NTP sync (user report, unconfirmed by maintainers) | Q3 |
| https://community.home-assistant.io/t/actions-run-at-wrong-time-after-power-outage/855937 | forum | yes (first part) | no RTC: time automations ran late by exactly the outage length | Q3 |
| https://github.com/home-assistant/operating-system/issues/4134 | issue (closed) | yes | time/sun triggers wrong after power cut; restart fixes | Q3 |
| https://github.com/home-assistant/core/issues/111484 | issue (closed, stale) | yes (first part) | NTP server 67 s ahead: time triggers fired up to 100 min late; cause not established in what was read | Q3 |
| https://github.com/home-assistant/core/pull/39335 | PR (merged) | yes (description) | sun integration looped catching up after forward jump | Q3 |
| https://github.com/AppDaemon/appdaemon/issues/2681 | issue (open) | yes | run_daily off by 1 h after DST (calendar arithmetic, not clock step) | tangential |
| https://www.home-assistant.io/docs/automation/troubleshooting | docs | partial: search excerpt only; fetch returned the first 8000 chars | waiting `for`/delay does not resume after restart | Q5 |
| https://github.com/home-assistant/core/issues/56642 | issue (closed) | search excerpt only | `for:` lost on restart/reload | Q5 |
