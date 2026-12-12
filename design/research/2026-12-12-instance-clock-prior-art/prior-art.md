---
topic: "Production clock ownership: how a scheduler loop sleeps on an owned clock, where the timezone lives, and which reads go through it"
date: 2026-12-12
status: Draft
---

# Prior Art: Instance-Owned Clock in Production Code

## The Problem

Hassette #4735 gives each `Hassette` instance a clock (now, timezone, sleep and wake), has the scheduler's serve loop sleep on it, and routes time reads through it, so the test harness can inject a controllable clock instead of patching `date_utils.now` under a process-wide lock. `design/research/2026-12-04-harness-drain-and-clock/research.md` already surveyed how *test* clocks are scoped and advanced. This brief covers the production side: what the clock's interface is, who owns it, how code with no handle to the owner finds it, how a sleeping loop gets woken when a fake clock moves, where the timezone lives, and whether event timestamps and TTLs go through the same clock.

## How We Do It Today

- "Now" is a free function, `date_utils.now()` → `ZonedDateTime.now(active_tz())`. The timezone is the module global `_configured_tz`, written by `Hassette.wire_services()` and by each `HassetteHarness` (captured and restored).
- `SchedulerService.serve()` pops due jobs, spawns their dispatch, then sleeps with `asyncio.wait_for(self._wakeup_event.wait(), timeout)`. The timeout is computed from `date_utils.now()` and capped at 30 s. `kick()` sets the event, and every enqueue, reschedule and removal calls it.
- Tests control time by `mock.patch("hassette.utils.date_utils.now")` under `FREEZE_TIME_LOCK`, and fire jobs with `trigger_due_jobs()`, a second consumer of the same heap.
- Some app-visible reads bypass `date_utils.now()`: `HassettePayload.time_fired` (`ZonedDateTime.now("UTC")`), store TTL (`time.time()`), and trigger construction reads `now` before a job is registered.
- Framework telemetry (execution records, sessions, retention, watchdog) uses `time.time()` and `time.monotonic()`.

## Patterns Found

### P1. Owner object holds `now`; the loop sleeps on a cancellable wait that the clock's advance interrupts
- **Used by:** AppDaemon (production), FakeTimeProvider (test double), APScheduler (wakeup event only, no clock).
- **How it works:** AppDaemon's `Scheduler` stores `self.now`. `loop()` computes the delay to the next entry, then `sleep(delay/timewarp)` creates `asyncio.create_task(asyncio.sleep(delay))`. `kick()` cancels that task, and `loop()` treats `CancelledError` as "woken, recompute". In non-real-time mode `self.now` is advanced by `delta` (elapsed wall time times timewarp, or the planned delay). APScheduler uses the same shape with `move_on_after(wait_time): await wakeup_event.wait()`, so anything can wake the loop by setting the event. Apps call `self.get_now()`, which asks `self.AD.sched.get_now()`.
- **Strengths:** One owner, one wake path. A fake clock only needs to set the event or cancel the task after moving `now`. Works with plain asyncio.
- **Weaknesses:** AppDaemon's loop still reads `datetime.now(utc)` for its own bookkeeping (`loop_now`), so the fake `now` and real time mix; its time-travel logic is hard to follow. `kick()` polls `sleep_task is None` with `asyncio.sleep(1)`.
- **Example:** https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/scheduler.py (`loop`, `sleep`, `kick`, `get_now`).
- **Read:** appdaemon `scheduler.py` lines 120-160, 566-730, 799-830; `adapi.py` 2525; apscheduler `async_.py` 1062-1085.

### P2. Fake clock owns the timer registry (CreateTimer / Rx scheduler), so Advance wakes waiters synchronously
- **Used by:** .NET `TimeProvider`/`FakeTimeProvider`, NetDaemon (Rx `IScheduler`/`TestScheduler`), tokio (paused clock inside the driver).
- **How it works:** The clock interface includes the primitive that waits (`CreateTimer`, `IScheduler.Schedule`, the runtime driver's `Sleep` registration), so there is nothing to wake from outside: `Advance` walks the clock's own waiters and fires the due ones (`WakeWaiters()`). The production implementation is a thin pass-through (`TimeProvider.System`, `TaskPoolScheduler.Default`). NetDaemon passes `IScheduler? reactiveScheduler = null` into `NetDaemonScheduler`, and `Now` and `Schedule` come from the same object. In tokio, with the clock paused, the driver's `park_internal` auto-advances to the next deadline when the runtime is idle.
- **Strengths:** No private-API reach-in, no wall/loop time conversion, deterministic ordering. Timezone is a method on the same object (`LocalTimeZone`, `SetLocalTimeZone`).
- **Weaknesses:** Everything must use the clock's timer; any code on raw `asyncio.sleep`/`call_at` is invisible to it. Needs a Python-side equivalent of the timer registry.
- **Example:** https://github.com/dotnet/extensions/blob/main/src/Libraries/Microsoft.Extensions.TimeProvider.Testing/FakeTimeProvider.cs ; https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/Extensions/NetDaemon.Extensions.Scheduling/NetDaemonScheduler.cs
- **Read:** FakeTimeProvider (grep of members, WakeWaiters lines 231-302, SetLocalTimeZone 185); NetDaemonScheduler.cs 1-60; tokio `runtime/time/mod.rs` `park_internal` (opened, grep-level); `secondary:` TimeProvider interface from the FakeTimeProvider overrides, since the base file was not opened.

### P3. Wall-clock target bridged onto loop time, with a patchable module-level time seam and a test that walks `loop._scheduled`
- **Used by:** Home Assistant core.
- **How it works:** Production code schedules `loop.call_at(loop.time() + expected_fire_timestamp - time.time(), cb)`. On firing it compares `time_tracker_timestamp()` to the target and re-arms if early (the loop's monotonic clock can run a little ahead of the wall clock). `time_tracker_utcnow` and `time_tracker_timestamp` are module attributes labelled "For targeted patching in tests". The test helper `async_fire_time_changed` iterates `get_scheduled_timer_handles(hass.loop)`, decides which handles are due using `mocked_ts - time.time()` vs `handle.when() - loop.time()`, patches the two seam functions, and runs `handle._run()`. It never moves the loop clock.
- **Strengths:** Zero change to production signatures; works with real asyncio; the scheduling code is a few lines.
- **Weaknesses:** Depends on asyncio internals (`_scheduled`, `_run`); code that reads `dt_util.utcnow()` outside the patched seam sees real time unless freezegun is also active; a test must know which modules are patched.
- **Example:** https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/common.py (`_async_fire_time_changed`); https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/event.py (`_TrackPointUTCTime`, lines 1340-1375, 1633-1634).
- **Read:** both files opened at the lines cited.

### P4. Ambient clock: module global or runtime context, found with no handle
- **Used by:** HA (`dt_util.DEFAULT_TIME_ZONE`, `dt_util.utcnow`), tokio (`scheduler::Handle::current()` thread-local), pyscript (`dt_util`), APScheduler (`datetime.now(UTC)`), AppDaemon logging (`get_now_sync` is a sync escape hatch because the log formatter has no handle).
- **How it works:** Code that has no owner reference calls a module function (`dt_util.now()`) or asks the runtime context (tokio's `Sleep::new_timeout` calls `Handle::current()`). Tests patch the function or freeze the process clock (freezegun). tokio is the only peer that makes the ambient lookup clock-aware: the context finds a driver whose clock can be paused.
- **Strengths:** No plumbing through every layer.
- **Weaknesses:** One per process (HA's single `DEFAULT_TIME_ZONE`); two instances in one process cannot differ. In Python, `contextvars` would be the tokio analogue and no peer uses it.
- **Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/util/dt.py lines 16, 82-93, 123-129; https://github.com/tokio-rs/tokio/blob/master/tokio/src/time/sleep.rs line 254.
- **Read:** dt.py opened; tokio sleep.rs grep-level only (lines 227-256, 345, 407); `secondary:` the thread-local mechanism for `Handle::current()` rests on tokio docs/knowledge, not on a file I read.

### P5. Constructor DI of the clock, optional with a system default
- **Used by:** NetDaemon (`TimeProvider? timeProvider = null` then `?? TimeProvider.System`; `IScheduler? reactiveScheduler = null`), .NET generally.
- **How it works:** Each consumer takes the clock as an optional ctor argument and defaults to the real one; the host registers one per scope (NetDaemon registers `IScheduler` as `AddScoped`, so one per app).
- **Strengths:** Explicit, greppable, per-instance; no global state.
- **Weaknesses:** Plumbing; a consumer that forgets the parameter silently uses the system clock (NetDaemon's `NetDaemonScheduler` still falls back to `TaskPoolScheduler.Default`, and the connection falls back to `TimeProvider.System`).
- **Example:** https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs line 43-50, 285.
- **Read:** the three NetDaemon files above.

## Anti-Patterns
- **Mixing clocks in one loop (AppDaemon).** `loop()` takes `loop_now = datetime.now(pytz.utc)` for its elapsed calculation while `self.now` is the logical time; the time-travel branch reconstructs elapsed pseudo time from `last_fired`. Hard to reason about and why it needs a separate `get_now_sync` for the logger. Source: scheduler.py 575-608, 822-826.
- **Patching module attributes per-test (pyscript, HA).** Works only for the seams someone remembered to name (`dt_utcnow`, `dt_now`, `time_tracker_*`); any other read goes to real time.
- **Reaching into `loop._scheduled` (HA).** Private API; it works because HA pins its Python version.

## Gaps

- `TimeProvider.cs` itself wasn't opened. Its interface (`GetUtcNow`, `LocalTimeZone`, `GetTimestamp`, `CreateTimer`) comes from FakeTimeProvider's overrides and the .NET docs.
- The tokio driver was read only as far as the `Handle::current()` call sites and `park_internal`.
- Node-RED core was only searched, not read. The evidence that it has no clock abstraction is a third-party node stubbing its own time function and using sinon fake timers.
- Whether freezegun reaches `time.time()` (and therefore `Event.time_fired`) in HA's test suite wasn't confirmed against HA's fixtures.

## Relevance to Us

- **Ownership plus a wake path is what the peers with a clean design share.** AppDaemon (owner holds `now`, the loop sleeps on a wait that `kick()` interrupts), FakeTimeProvider and tokio (the clock owns its waiters, so advancing wakes them) are the models. Hassette already has half of AppDaemon's shape: a serve loop with a kickable wait. What's missing is a clock that can interrupt that wait when it moves. P2 (the clock owns the wait) fits better than P1 (the clock sets the scheduler's event). #4736 wants debounce and duration-hold timers on the same clock, and P2 wakes every sleeper through one path, where P1 would need a separate wake hook per consumer.
- **Hassette needs per-instance scope that no Python peer has.** Concurrent `AppTestHarness` instances in one process are a tested, supported pattern. HA's process-global timezone and AppDaemon's one-AD-per-process both assume a single instance. tokio's ambient context lookup is the closest analogue. In Python that's a ContextVar, and hassette already has one for this: `HASSETTE_INSTANCE`. No Python peer uses `contextvars` for a clock, so this is a departure. It follows hassette's existing ambient-owner lookup rather than adding a new mechanism.
- **HA's approach is the one to avoid.** HA uses module-level patch seams plus a reach into `loop._scheduled`, which is exactly the "patch and reconstruct" shape #4648 and the seam audit argue against.
- **Peers leave event timestamps on wall time, and none route a TTL through the scheduler clock.** HA's `Event.time_fired_timestamp` is `time.time()`. APScheduler, pyscript and Node-RED leave time on wall time and patch it in tests. So routing `time_fired` and store TTL through the instance clock goes past what peers do. It's still required by #4735's acceptance criteria, for a reason peers don't share: hassette's testing toolkit is a public feature, and app-visible time a test can't control is a bug in it. Framework telemetry timestamps and monotonic durations have no such reason. Peers keep them on wall time, and so should hassette.
- **The NetDaemon fallback trap.** NetDaemon's consumers fall back to the system clock when nobody passes one, so a missed wiring silently uses real time. Whatever lookup hassette picks for code without `self.hassette` has to make a missed wiring visible, or document the fallback.

## Recommendation

- The `Hassette` instance owns one clock object (P1's owner, P2's interface). It provides `now()` in the instance's timezone, that timezone, and an awaitable sleep-until that the clock itself can wake.
- Production uses a system clock: `now` is wall time, and sleep-until is a capped loop sleep that re-checks wall time, as HA and pyscript do. The harness uses a manual clock whose advance wakes its own sleepers (FakeTimeProvider's `WakeWaiters`).
- Code without `self.hassette` finds the clock through `HASSETTE_INSTANCE`, not a new ContextVar.
- The timezone lives on the clock, replacing the module global. HA's dual storage isn't worth copying.
- App-visible reads (`time_fired`, store TTL, trigger construction) go through the clock. Telemetry and monotonic reads stay on wall time, as peers do.
- Don't copy HA's `loop._scheduled` walk or AppDaemon's mixed `loop_now`/`self.now` loop.

## Sources

### Reference implementations
- https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/scheduler.py — the scheduler owns `now`, and its loop sleeps on a cancellable task that `kick()` interrupts
- https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/adapi.py — apps reach the clock through the `self.AD` handle
- https://github.com/home-assistant/core/blob/dev/homeassistant/util/dt.py — module-global timezone and `utcnow`
- https://github.com/home-assistant/core/blob/dev/homeassistant/core_config.py — `async_set_time_zone` sets the instance value and the global together
- https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/event.py — wall-clock targets bridged onto `loop.call_at`, with patch seams
- https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/common.py — `async_fire_time_changed` walks `loop._scheduled`
- https://github.com/home-assistant/core/blob/dev/homeassistant/core.py — `Event.time_fired_timestamp` comes from `time.time()`
- https://github.com/custom-components/pyscript/blob/865c5b668f9c761468f9d56c82afcfbcaaae6b3a/custom_components/pyscript/decorators/timing.py — sleeps, then re-checks `dt_utcnow()`
- https://github.com/agronholm/apscheduler/blob/a37e6c970419a29588818dd91bd2052776849b2b/src/apscheduler/_schedulers/async_.py — no injectable clock; a wakeup event plus `move_on_after`
- https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/Extensions/NetDaemon.Extensions.Scheduling/NetDaemonScheduler.cs — Rx `IScheduler` passed into the constructor
- https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs — `TimeProvider` constructor parameter with a system default
- https://github.com/dotnet/extensions/blob/main/src/Libraries/Microsoft.Extensions.TimeProvider.Testing/FakeTimeProvider.cs — `Advance` calls `WakeWaiters`, and the timezone is per instance
- https://github.com/tokio-rs/tokio/blob/master/tokio/src/runtime/time/mod.rs — the paused clock lives in the driver
- https://github.com/tokio-rs/tokio/blob/master/tokio/src/time/sleep.rs — `Handle::current()`, the ambient lookup

### Documentation and discussion
- https://github.com/dotnet/runtime/blob/main/src/libraries/Common/src/System/TimeProvider.cs (not opened) — the `TimeProvider` base interface
- https://github.com/agronholm/apscheduler/issues/293 — the maintainer points users to freezegun rather than adding a clock
- https://discourse.nodered.org/t/capturing-input-messages-with-node-red-node-test-helper-not-working/43596/7 — Node-RED's ecosystem fakes time with sinon
