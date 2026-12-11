# Bus seam audit: dispatch, listener execution, debounce/throttle, idleness

## 1. Verdict

**SEAM (confidence: high for #1346/#4631, which need production rework first; #1329 and #1344 can proceed).**

Production can say "no event in transit and no dispatch task running" (`DispatchTracker`). It cannot say "this app has no bus work pending". When the bus defers work (a debounce delay, a duration hold, a production error handler, a task a handler starts), it hands that work to a bucket the tracker doesn't count, sometimes a bucket owned by the wrong resource, and keeps no record of what the work is. #1346 and #4631 would have to rebuild that picture from task-name strings and private listener fields.

Probe (`probes/bus_deferred_work.py`, run against the current tree under `AppTestHarness`). Each `simulate_state_change` returned normally (no `DrainTimeout`), and at that point:

| Listener | Work still pending when drain returned | Bucket |
|---|---|---|
| handler calls `asyncio.create_task(...)` | child not done | `app.bus.task_bucket` (`probe:raw_child`) |
| `debounce=0.3` | handler not run, `is_dispatch_idle=True` | `app.bus.task_bucket` (`handler:debounce`) |
| `duration=0.3` | handler not run | **`bus_service.task_bucket`** (`bus:duration_timer`) |
| handler raises | `app_failures()` already holds `ValueError('boom')` | n/a |

All three deferred handlers had run after a 0.5 s real sleep. The drain only ever waits on `app.task_bucket`, which was empty in every row.

## 2. Seams found

### S1. Deferred bus work isn't counted or recorded (production seam, blocks #1346 and #4631)

**Flaw.** "Dispatch idle" ends when the outer `bus:dispatch_listener` task finishes. Several paths finish that task while the event's work is still pending, and nothing in production records the pending work as an object with a listener, a kind, and a due time.

- **Debounce.** `RateLimiter.debounced_call` spawns `handler:debounce` and returns immediately (`src/hassette/bus/rate_limiter.py:123-143`). The same task first sleeps and then runs the handler (`:124-138`). You can tell "timer waiting" from "handler running" only by the private `_debounce_task` being cleared (`:134`). The task name carries no listener identity.
- **Duration.** `BusService._dispatch` calls `start_duration_timer` and returns (`src/hassette/core/bus_service.py:641-648`). The code admits this: "Duration timer callbacks are NOT tracked" (`bus_service.py:694`, `core/dispatch_tracker.py:17`). The only signals are a process-wide counter (`duration_hold.py:83-93`, `bus_service.py:541-543`) and per-listener `DurationTimer.is_active` (`duration_timer.py:102-105`), which you can reach only by walking listeners.
- **Production error handlers.** `spawn_error_handler` spawns into the owner's bucket, untracked (`core/command_executor.py:759-772`).
- **Tasks a handler starts.** The handler runs inside `bus:mode_invocation` / `bus:parallel_invocation`, spawned in `app.bus.task_bucket` (`bus/invoker.py:232-249`). `TaskBucket.spawn` sets `CURRENT_BUCKET` to that bucket (`task_bucket/task_bucket.py:214-218`), so a raw `create_task` lands there (probe row 1). The drain watches `app.task_bucket` only (`testing/_simulation.py:672-681`, `704`).

**What it forces.**

- **#1346.** "App-owned, bus-owned, debounce, throttle … explicit behavior" and "structured fields for … suspected timing behavior" can only be built by unioning `app.task_bucket`, `app.bus.task_bucket` and `bus_service.task_bucket`, then classifying tasks by name. The current tooling already does this: the timeout hint string-matches `"debounce" in n` (`_simulation.py:744`). The bucket union also can't avoid long-lived service tasks (`service:serve:BusService`, `bus:listener_miss_flush`), which #1346's own re-review hit. Waiting on `app.bus.task_bucket` would also wait out every debounce window in real time, since the bucket can't tell a sleeping timer from a running handler.
- **#4631.** "Naming each" pending debounce/duration timer means reading `RateLimiter._debounce_task` (private) and walking `bus_service.get_listeners_by_owner(...)` → `entity_watch.timer.is_active`. That rebuilds state production already has but doesn't expose.

Follow-on events from counted work are fine. `send_event` counts from the send (`dispatch_tracker.py:56-66`), so an event a running handler fires keeps the bus busy. Events fired from the uncounted work above are not covered.

**Production fix shape.** Give the bus one per-owner record of deferred work: an entry per pending debounce, hold, or error handler (listener, kind, due-at), created when the work is deferred and removed when it fires or is cancelled. The tracker, or a per-owner view of it, then counts *running* deferred work as busy and exposes *waiting* timers as an enumerable list. The drain waits on the first; #4631 reports the second.

### S2. Duration-hold timers are owned by BusService, not the app (production seam, blocks #4631, touches #1329)

**Flaw.** `add_listener` attaches every duration timer with `task_bucket=self.task_bucket`, which is BusService's own bucket (`core/bus_service.py:186-199`). `DurationTimer.start` spawns `bus:duration_timer` there (`bus/duration_timer.py:184`; probe row 3). `DurationHoldManager` is likewise built on BusService's bucket (`bus_service.py:114-121`). Its immediate-fire catch therefore reports with `bucket_owner(self.task_bucket)`, i.e. BusService, even for an app listener (`bus/duration_hold.py:165-170`). Handler and predicate failures inside a hold are correctly owned (`command_executor.py:467`, `bus_service.py:566-570`). But anything else that escapes `delayed_fire` or `immediate_fire_task` is reported as a framework failure. `has_app_ancestor` (`testing/app_harness.py:573-582`) then filters it out: logged, never raised.

This is the same "inferred, not stated" ownership #4648 fixed for lifecycle tasks, left over on the hold path. #4663 changed `duration_hold.py` but kept the BusService bucket.

**What it forces.**

- **#4631.** "Any task in a task bucket under the app … any duration timer under the app" can't be answered from the app's buckets. The tooling has to pull the app's timers out of a framework bucket by walking listeners.
- **App shutdown.** The app's bucket teardown doesn't cancel these timers; only `Listener.cancel` → `cancel_timer` does.
- **#1329.** Its ownership-based filter misclassifies these rare failures.

**Fix shape.** Spawn the hold timer and immediate fire in the listener's own bucket (`listener.invoker.task_bucket`, the app's `Bus`), as debounce and error handlers already are. Report with that owner.

### S3. Bus timers run on the loop clock, outside harness time control (production seam, mainly #1346's timing diagnostics; also #1342/#1339)

- **Debounce** sleeps with raw `asyncio.sleep` (`rate_limiter.py:125`).
- **Duration** sleeps through a module function documented as a monkeypatch hook ("tests can replace it with a virtual clock", `duration_timer.py:24-29`). The repo's own tests monkeypatch it (`tests/integration/bus/conftest.py:109`). That is test tooling reaching into production.
- **Throttle** takes an injectable `clock`, but `Bus` never passes one (`bus/bus.py:623-630`; `invoker.py:125-155`).
- **Harness time control** patches only `date_utils.now` (`testing/_time_control.py:101-104`, `175-180`).

So the harness can't fire a due debounce or hold deterministically. It can only wait real time or declare the timer lingering. One stale claim in #4631: "an unfired debounce under a frozen clock never completes" is wrong by code reading. `freeze_time` doesn't touch `asyncio.sleep`, so the debounce fires after the real window.

**Fix shape.** Route bus timers through the same clock/timer source the scheduler uses, so a test clock can advance them. This pairs with S1's due-at records.

### S4. Two owners of the handler-failure policy: CommandExecutor vs the harness stub (production seam; doesn't block #1329 but weakens it)

**Flaw.** `CommandExecutor` combines two things in one DB-backed `Service`: the run-and-absorb policy (report, then spawn the error handler under timeout, skipped once the owner has stopped; `command_executor.py:518-570`, `759-772`) and telemetry persistence (`:171-174`). Because of the persistence half, the harness replaces the executor with `harness_dispatch` (`testing/_harness.py:557-576`, `580-600`; `testing/_harness_support.py:97-130`), a second copy of the policy that diverges from production:

- The error handler runs inline, not spawned. In production it lands in `app.bus.task_bucket`, untracked (S1). Under the harness it is covered by the drain.
- The copy enforces no handler or error-handler timeout and doesn't check whether the owner has stopped.
- It reports any `BaseException`, where production reports only `Exception`.

**What it forces.** #1329's ACs ("error handlers still execute", "original failure remains primary") would be implemented and tested against the harness copy, not production. Every later policy change has to be made twice.

**Fix shape.** Separate the execution/failure policy from the record sink (inject the sink), so the harness runs production `execute_handler` / `execute_job` with an in-memory or no-op sink.

### Test-tooling problems, not production seams

- **Drain warning checks the wrong bucket.** It looks at `bus_service.task_bucket` (`_simulation.py:682-694`). That bucket always holds service tasks, so the warning fires on every call, while it never looks at the bucket where app debounce tasks actually sit (`app.bus.task_bucket`). Its advice ("register through App.bus to include them") is also wrong: App.bus debounce isn't drained either. Fixing this is tooling work, but a correct fix depends on S1.
- **Exit-read GC yields.** `collect_unretrieved_task_failures` yields twice so GC-reported task failures arrive (`_harness.py:689-700`). That follows #4663's accepted "unretrieved at GC" criterion (`task_bucket.py:495-530`), not a bus seam. Consequence: any per-call raising of *spawned-task* failures (the ledger's "raise from the call that ran it") is timing-dependent; only failures raised directly in a handler arrive deterministically.

## 3. Issues that are fine as written

- **#1329 (bus half).** A direct handler failure is reported synchronously, with the right owner (the app's `Bus` → `has_app_ancestor` true), inside the counted dispatch task (`_harness.py:569`, `command_executor.py:467`, `bus_service.py:488-500`, `invoker.py:240-249`). The probe saw it in `app_failures()` as soon as `simulate_state_change` returned. Raising it from the `simulate_*` call only needs the harness to note where the failure list ends when the call starts. That is listening, not rebuilding. Failures from deferred work (S1) fall through to the exit read, which the ledger already allows. Caveat: S4 means the error-handler ACs are tested against the stub. The scheduler half follows the same pattern (`trigger_due_jobs` dispatches inline, `_time_control.py:227-252`), but I didn't audit it beyond that.
- **#1344.** `BusService.apply_to_state_cache` writes StateProxy before fan-out, and dispatch is awaited before the inbound count is released (`bus_service.py:366-410`, `714-733`). After any drained simulate, the proxy holds the latest state, so inferring the old state is a plain read of a value production owns. The harness already reads it for attributes (`_simulation.py:170-180`, `227-235`). The open questions (what happens with no seeded state, with a missing attribute) are API choices, not bus seams.
- **Event-level idleness (the base #1346 builds on).** `DispatchTracker` is sound after #4590: exactly-one-claimer inbound counting, counted immediate fires, and counted outer dispatch tasks that await their non-parallel child (`dispatch_tracker.py`, `invoker.py:190-198`). The gaps are all in what it *doesn't* cover (S1), not in what it counts.

## 4. Could not verify

- Debounce and duration behavior under `freeze_time`: code reading only. The probe used real time.
- Whether `RecordingApi` writes (`turn_on`, `set_state`) emit follow-on bus events or StateProxy updates. If they do, they matter for #1344 inference after a handler's own write. Out of the bus scope; not read.
- The scheduler side of #1329 beyond the `trigger_due_jobs` / `job_owner_bucket` path.
- How often S2's misattributed failures (escaping `delayed_fire` or `immediate_fire_task` outside handler and predicate paths) occur in practice. By code they are rare (synthetic-event build, `compute_elapsed`, `remove_listener`).
