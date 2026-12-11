# Seam audit: scheduler and time source

## 1. Verdict

**SEAM, high confidence.** The scheduler's wake loop is a second, real-time-driven consumer of the job heap, and it races the harness's `trigger_due_jobs()` (a throwaway probe reproduced this on main). Also, "now" has no owner: production reads it through a process-global free function that tests can control only by `mock.patch`, and several app-visible time reads bypass even that.

## 2. Seams found

### Seam A: the serve loop and `trigger_due_jobs` are two consumers of one heap, and the clock can't wake the loop

**Flaw.** `SchedulerService.serve()` pops due jobs from the shared heap and *spawns* each dispatch as a fire-and-forget task in the service's own bucket (`src/hassette/core/scheduler_service.py:112-118`). It sleeps on `asyncio.wait_for(self._wakeup_event.wait(), timeout=...)`, a real-time timeout computed from `date_utils.now()` and capped at 30 s (`scheduler_service.py:162-190`). The only things that wake it early are `kick()` calls, which fire on every enqueue, reschedule and removal (`src/hassette/core/scheduler_dispatch.py:44-51`, `scheduler_service.py:327`). Advancing the clock doesn't wake it, because the clock is a value the loop reads and has no way to signal the loop.

For tests, production carries a second path. `trigger_due_jobs()` pops from the same heap and *awaits* each dispatch inline. Its docstring says it is "Intended for controlled test dispatch" (`scheduler_dispatch.py:510-541`). The two paths differ in completion semantics (spawned versus awaited), and nothing stops both from running at once. The harness leaves `serve()` running: `_start_scheduler` adds a real `SchedulerService` (`src/hassette/testing/_harness.py:600`), and `Service` spawns `serve()` in the bucket (`src/hassette/resources/service.py:137`).

**Probe evidence** (`probes/scheduler_serve_race.py`). The probe froze the clock, called `run_in(job_a, 60)`, then `advance_time(seconds=120)`.
- With nothing else enqueued, `trigger_due_jobs()` returned 1.
- With one unrelated `run_in(job_b, 3600)` registered after the advance (as app code doing anything scheduler-related would), the kick woke `serve()`. It popped and spawned `job_a`, so `trigger_due_jobs()` returned **0** even though `job_a` ran: `kick=True trigger_due_jobs returned 0; jobs that ran: ['a']`.

A job that `serve()` dispatches lands in `SchedulerService.task_bucket`. `drain_task_bucket` waits only on bus dispatch and `app.task_bucket` (`src/hassette/testing/_simulation.py:651-673`), so the harness can't await it.

**What it forces:**
- **#1339 (advance-and-run).** The helper's "returns the number of jobs fired" and "drain resulting work" both depend on which consumer wins the race. A stepping helper (set the clock to each due time, fire, repeat) makes it worse: each step re-enqueues repeating jobs, and every re-enqueue kicks `serve()`. Tooling can avoid the race only by cancelling the private `_serve_task`, swapping `sleep()`, or reconstructing which jobs `serve()` took. Those are the patch-and-reconstruct moves #4648 warns about.
- **#1342.** If the per-harness clock is frozen at construction, which is the brief's recommended default (`design/research/2026-12-04-harness-drain-and-clock/research.md:68`), every harness test runs in this mode, not only the ones that call `freeze_time`.

**Production fix shape.** Have the scheduler wait on its clock (for example, the clock provides `sleep_until(t)` and wakes sleepers when it moves). That leaves one dispatch path that also reports what it dispatched and lets a caller await those runs. An advance then drives the scheduler's own loop, and `trigger_due_jobs` stops being a parallel test-only consumer. Peer precedent: .NET's `TimeProvider` and `FakeTimeProvider.Advance`, and tokio's paused clock. In both, the clock owns timers, so advancing fires them (research.md:20-21).

### Seam B: "now" has no owner. It is a process-global free function, the timezone is process-global, and some reads bypass both

**Flaw.** Production reads wall time through `date_utils.now()` → `ZonedDateTime.now(active_tz())` (`src/hassette/utils/date_utils.py:59-64`). The timezone lives in a module global, `_configured_tz` (`date_utils.py:5-22`), and two places write it: `Hassette.wire_services()` (`src/hassette/core/core.py:189`) and `HassetteHarness.__init__` (`_harness.py:101-106`, restored at `:536`). There is no per-instance clock to inject. Today the only control is the one `freeze_time()` uses: `unittest.mock.patch("hassette.utils.date_utils.now")`, guarded by a process-wide `threading.Lock` (`src/hassette/testing/_time_control.py:31`, `:104`, `:157-176`).

**Call sites.** 21 production reads go through `date_utils.now()`. 14 of them are in the scheduler: `scheduler.py:676,756,763`, `triggers.py:93,251`, `classes.py:49`, `job_queue.py:101`, `scheduler_service.py:112,186`, and `scheduler_dispatch.py:184,204,210,486,534`. The other 7 are `app.py:309` (`App.now()`), `models/states/base.py:152,159,166` (state `age` properties), `duration_hold_adapters.py:44,71` and `app_lifecycle_instances.py:513`. That funnel is a good chokepoint. But `_time_control.py:101-103` claims "All production code accesses now() via the module attribute", and that is false for app-visible reads:
- `src/hassette/events/base.py:116`: every Hassette-originated event's `time_fired` defaults to `ZonedDateTime.now("UTC")`, so a frozen clock doesn't affect it.
- `src/hassette/store/wrapper.py:202,212` and `src/hassette/store/sync.py:76,100`: app store TTL expiry uses `time.time()`. A test that freezes time and advances past a TTL won't see the entry expire.
- Some triggers capture "now" at construction instead of using the `current_time` that `first_run_time(current_time)` receives: `Once` (`triggers.py:251`, then `first_run_time` returns the stored `_fire_at` at `:278-280`), `CronTrigger` validation (`classes.py:49`) and the `today_at(date_utils.now(), ...)` parse helper (`triggers.py:93`). A trigger built outside the harness's clock scope, or before the clock is set, bakes in wall time.

**What it forces:**
- **#1342.** "Two harnesses at different frozen instants" and "app and scheduler time reads observe the harness clock" can't be met by tooling alone. The likely shortcut is a harness-side ContextVar clock with `date_utils.now` still patched process-wide to read it. That is still a global patch, and it repeats #4648's inferred-ownership pattern (an owner guessed from ambient context, not stated). The bypassing reads above would also stay on wall time. The timezone global adds cross-talk: concurrent harnesses are a tested, supported pattern (`tests/integration/test_app_harness_concurrency.py`), and each `HassetteHarness` captures and restores `_configured_tz` with no coordination. Interleaved enter and exit can restore the wrong zone, which matters once #1342's timezone and DST tests run under different zones.
- **#1339.** The stepping semantics the research calls for (fire a repeating job once per period crossed, at its own time) means setting the clock to each due time, so the helper needs a settable clock that production actually reads. `IntervalTrigger.advance_past` deliberately skips missed periods (`triggers.py:361-373`), so stepping can't come from the trigger side.

**Production fix shape.** Have the `Hassette` instance own a clock (now plus timezone, and the sleep and wake primitive from Seam A). Production reads it through `self.hassette` where it has one, and `date_utils.now()` and `active_tz()` delegate to the current instance's clock. Route `time_fired`, store TTL and construction-time trigger reads through the same clock. The harness then passes in a controllable clock and patches nothing. In code without `self.hassette` (state models, triggers), lookup goes through the existing `HASSETTE_INSTANCE` ContextVar (`src/hassette/context.py:19`). That reuses one ambient value already required, and avoids adding a second inferred one.

### Not seams (ordinary tooling work)

- **Next due time for stepping.** `trigger_due_jobs` throws away the next fire time that `pop_due_and_peek_next` already returns (`scheduler_dispatch.py:535`, `_next_run`). Returning it is a small change.
- **Start instant before `on_initialize`.** Once Seam B exists, this is a constructor argument (research.md:68). It doesn't need #1330's staged startup.
- **Sleep scope.** Debounce (`bus/rate_limiter.py:125`, `asyncio.sleep`) and duration holds (`bus/duration_timer.py:24-29`, `sleep_for_hold`, which the test suite monkeypatches at `tests/integration/bus/conftest.py:109`) sleep on loop time. Duration holds also mix clocks: elapsed time comes from `date_utils.now()` (`duration_hold_adapters.py:71`) while the remaining wait sleeps on loop time. #1342's last criterion already lets these stay out of scope if they're documented. They become in scope only if #1346 or #1339 adopts "timers are settled, and advancing fires them", and Seam A's clock-owned sleep is where they would plug in.

## 3. Issues fine as written

None are fully clean.
- **#1342** has the right intent, but its text frames the work as harness-side ("replace process-global time patching with a harness-scoped clock"). It should explicitly make the production clock (Seam B) the deliverable and list the bypassing reads, or it will likely ship as a smarter global patch. Its criteria are otherwise sound, including not claiming control over monotonic time or sleeps.
- **#1339**'s stepping-versus-single-fire decision and its naming are ordinary design work, gated on #1346 as the issue says. Its "returns the number of jobs fired" and "drain resulting work" criteria are unreliable until Seam A is fixed.

## 4. Not verified

- Whether a clock resolved through a ContextVar reaches sync handlers on `SyncExecutor` threads. The research brief infers this from a docstring (research.md:31). I didn't trace it.
- Whether `app.task_bucket` drains cover invocations that run in `app.scheduler.task_bucket` (`scheduler_dispatch.py:378-380`) when `trigger_due_jobs` dispatches the job. I verified only that `serve()`-spawned dispatches land in `SchedulerService.task_bucket`.
- The `queued`-mode deadlock under a frozen clock that `trigger_due_jobs`'s docstring describes (`scheduler_dispatch.py:519-524`). I didn't reproduce it.
- Why the harness's stub executor (`_harness.py:579-597`, `harness_dispatch`) replaces production's `CommandExecutor.execute`. That belongs to the failure and executor area, not time. I note it only as a possible mirror for whoever audits that area.
