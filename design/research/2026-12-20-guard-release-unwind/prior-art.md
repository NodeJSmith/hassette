---
topic: "Removing a handler whose run is still unwinding: synchronous release, repeated removal, teardown barriers"
date: 2026-12-20
status: Draft
---

# Prior Art: Guard release and unwinding runs

## The Problem

PR #4914 made listener and job removal synchronous: `ExecutionModeGuard.release()` cancels the tracked run and returns. `detach()` clears `current_task`, so the guard keeps no handle on the run it is still unwinding. Two failures follow. (a) A second release of the same guard sees no task and resolves the parked `pending_done` dispatch futures at once, while the first cancelled run is still in its `finally`. (b) Harness `reset()` used to wait for cancelled job runs through the future `remove_all_jobs()` returned; now it returns before they unwind.

## How We Do It Today

- `release` / `release_keeping_caller` call `detach()` (sets `released`, clears `pending`, returns the live task or `None`), cancel, then `resolve_after(task, pending_done)`, which resolves at once when the task is `None`.
- `Scheduler.remove_job` is idempotent at its own level (`_dequeued` early return). `Bus.remove_listener` is not: a second call re-runs `BusService.remove_listener` and may queue a second `removed_at` write.
- Harness `reset()` calls `remove_all_listeners()` / `remove_all_jobs()` and awaits nothing after them. The harness already has `drain_task_bucket()` (bus dispatch + `app.task_bucket.pending_tasks()`, bounded by a timeout); `pending_tasks()` counts cancelled-but-unfinished tasks because it filters only on `done()`.
- Spec 182 D9 ratified a synchronous `release()` that nobody awaits, with the owner `TaskBucket` settling cancelled runs at shutdown. Nothing in D1–D12 addresses repeated `Bus.remove_listener` or what `reset()` waits for.

## Patterns Found

### P1. Sync, fire-and-forget removal; no in-flight cancel, no wait (accept and document)
- **Used by:** AppDaemon, APScheduler 3 and 4, Rx.NET/NetDaemon subscriptions, HA `async_listen` unsubs.
- **How it works:** Removal only detaches the registration. A run already in flight is left alone, or cancelled without anyone waiting. Docs or maintainers say so (APScheduler userguide, #390, the Rx StackOverflow answer).
- **Strengths:** Smallest API and no deadlock risk from a handler removing itself. No awaiting inside sync callbacks.
- **Weaknesses:** Leaves your failure (b). Unwinding code can run after the caller believes the handler is gone. Tests need a separate drain.
- **Example:** https://github.com/agronholm/apscheduler/issues/390 , https://stackoverflow.com/questions/41297461/
- **Read:** AppDaemon `appdaemon/scheduler.py` and `state.py` (opened); APScheduler `docs/userguide.rst` ~448-462 (opened), #390 (opened); Rx: `secondary:` StackOverflow answer; NetDaemon `Application.cs` (opened; its subscription disposal is not itself read, so the Rx claim rests on the SO answer); HA `core.py::_async_remove_listener` (opened).

### P2. Double removal is tolerated, with a log (not an exception)
- **Used by:** AppDaemon (warning, `silent=True` to suppress, returns `False`), HA core bus unsub (`_LOGGER.exception` and swallow), NetDaemon tracker `DisposeAsync` (flag, silent no-op), Rx `IDisposable` (conventionally idempotent), asyncio `TaskGroup.cancel()` (idempotent).
- **How it works:** The second call finds the handle gone and returns a falsy result or logs. Nothing raises. AppDaemon returns a bool and offers `silent`. HA's log is noisy (a stack trace for an expected race).
- **Strengths:** Callers racing a removal (retrigger code, shutdown) don't crash. AppDaemon's `bool` lets callers tell "removed" from "already gone".
- **Weaknesses:** The second caller learns nothing about whether unwinding finished. That is exactly your failure (a). Neither project's no-op path says anything about the first run still unwinding.
- **Example:** https://community.home-assistant.io/t/cancel-timer-reporting-invalid-callback-handle/426416
- **Read:** AppDaemon `scheduler.py::cancel_timer` (opened); HA `core.py::_async_remove_listener` (opened); NetDaemon `BackgroundTaskTracker.cs` (opened); forum thread (opened); asyncio docs (opened).

### P3. Awaitable stop that waits for unwinding, with a snapshot of the waited set
- **Used by:** HA core scripts (`_ScriptRun.async_stop`, `Script.async_stop`, `async_unload`), asyncio `Task.cancel()`+`await`, `TaskGroup`, AnyIO cancel scopes.
- **How it works:** Stop is `async` and returns after the run's `_stopped` event fires. `Script.async_stop` snapshots the runs before yielding ("so we don't wait for runs added after") and waits via `asyncio.wait` inside `asyncio.shield`, so a cancelled caller doesn't abandon the drain. `async_unload` flips `_unloaded` first (rejects new runs), then drains, then asserts no runs remain.
- **Strengths:** Gives the post-condition "nothing from this handler is running" for tests and shutdown. Closest match to the execution-mode guard problem. The `_unloaded` flag plus the `RuntimeError` assertion turns the leak into a loud error.
- **Weaknesses:** Needs an async removal path, which is what you gave up. The caller must keep a handle on what it detached. Unbounded waits can hang, so HA relies on cancellation being honored.
- **Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/script.py
- **Read:** HA `helpers/script.py` ~870-885, 2276-2360, 2365-2405 (opened); asyncio `asyncio-task.html` (opened); AnyIO cancellation page (opened, excerpt only, the `TaskGroup` exit-waits claim rests on the asyncio doc for asyncio and on the excerpt for AnyIO).

### P4. Shared barrier future so repeated removal joins the first removal (your fix 1)
- **Used by:** HA core `Entity.async_remove`. NetDaemon `DisposeAsync` is a weaker form (idempotent flag, but the second call returns immediately rather than joining).
- **How it works:** The first caller stores a future (`__remove_future`), runs the teardown, and sets the result or exception. Later callers `await wait_shared_future(future)` and return, so each sees the same completion or failure. `wait_shared_future` uses `asyncio.wait((future,))` instead of `await future`, because awaiting the future directly would cancel it if a waiter is cancelled.
- **Strengths:** Fixes (a) directly: the second remover blocks on the first's unwind. One object serves reset, shutdown and repeated release. Failure propagates to every waiter.
- **Weaknesses:** Needs an async entry point. A sync remove can only return the future/handle for the caller to await, not wait itself. Easy to get wrong with a plain `await future` (cancels the shared future). HA adds a helper for that reason.
- **Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/entity.py (`async_remove`)
- **Read:** HA `helpers/entity.py` ~1508-1530 (opened); `util/async_.py::wait_shared_future` (opened). NetDaemon `BackgroundTaskTracker.cs` (opened) for the weaker form.

### P5. Explicit, bounded drain at lifecycle boundaries only (not at each removal)
- **Used by:** pyscript (`waiter_sync`/`waiter_stop`/`reaper_stop` at shutdown), NetDaemon (`DisposeAsync` with 5s and `WaitAsync(3s)` timeouts), Node-RED (`close` promise raced with 15s timeout), HA (`async_block_till_done` in tests/shutdown, which skips `cancelling()` tasks).
- **How it works:** Per-handler removal stays cheap and non-waiting. The app/flow/test-hass owner has one `await drain()` that waits for tracked tasks, with a timeout that logs and continues.
- **Strengths:** Matches your harness-reset and shutdown needs without making every removal async. The timeout stops one stuck handler wedging a restart.
- **Weaknesses:** The barrier must track the tasks (a registry of in-flight runs). HA's `block_till_done` excluding cancelling tasks means a cancelled-but-still-unwinding task is invisible to it, which is your failure (b) as a built-in property. Timeout-and-continue can hide leaked work. NetDaemon marks the app unloaded even after a timeout.
- **Example:** https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel/Internal/BackgroundTaskTracker.cs ; Node-RED `Flow.js::stopNode`
- **Read:** pyscript `function.py` ~120-200 and `__init__.py` ~476-486 (opened); NetDaemon `BackgroundTaskTracker.cs`, `Application.cs` (opened); Node-RED `Flow.js` ~770-790 and `Node.js` ~314-350 (opened; the `done`-argument sync/async distinction read from `Node.js` close callbacks, not re-verified against Node-RED docs); HA `core.py::async_block_till_done` (opened).

### P6. Remove the registration and cancel the runs as two separate operations
- **Used by:** APScheduler 4 (`remove_schedule` vs job cancellation), pyscript (`task.unique` / `task.cancel` act on running tasks, not registrations).
- **How it works:** "Stop future runs" and "stop current runs" are different calls with different post-conditions, so no one operation has to define both.
- **Strengths:** Each call has a clear contract. Users who want a hard stop ask for it.
- **Weaknesses:** Your API fuses them (removal cancels the in-flight run), so this pattern argues for splitting rather than fixing the fused call.
- **Example:** https://github.com/agronholm/apscheduler (userguide ~452)
- **Read:** APScheduler `async_.py` ~586 and `docs/userguide.rst` ~448-462 (opened); pyscript `function.py` ~228-290 (opened).

## Anti-Patterns

- **Plain `await shared_future` for repeated waiters.** HA's `wait_shared_future` docstring says it cancels the shared future when any waiter is cancelled, which breaks other waiters. Use `asyncio.wait((fut,))` or `shield`. https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/../util/async_.py
- **Test barrier that skips cancelling tasks** (HA `async_block_till_done`). A fixture relying on it won't see a cancelled callback that is still running its `finally`. Fine for HA's use, wrong for a harness that must prove nothing is left.
- **Logging a stack trace on a benign second removal** (HA `_async_remove_listener` uses `.exception`). Noisy for an expected race.

## Gaps

- Rx.NET's own source (`Disposable`/`SerialDisposable`) was not opened. The "Dispose doesn't wait" claim rests on the StackOverflow answer (secondary). NetDaemon's per-subscription disposal was not read, only app-level disposal.
- HA's own automation entity stop path was looked for (`async_will_remove_from_hass` in `components/automation/__init__.py`) and grep found nothing in the clone, so the automation-to-script link is not verified. P3/P4 rest on `helpers/script.py` and `helpers/entity.py` directly.
- AppDaemon behavior on app termination with callbacks in flight (`app_management.py::terminate_app`) was grepped only. Whether it awaits running callbacks is not established.
- Trio's cancel-scope source and blinker were not opened. blinker's `disconnect` was not examined, so no claim is made.
- APScheduler 3 `remove_job` source and `Job` execution tracking were not read; only docs/issue.

## Relevance to Us

- Every peer with synchronous removal (AppDaemon, APScheduler, Rx/NetDaemon, HA bus unsub) neither waits for the in-flight run nor makes removal awaitable. Hassette's D9 already sits in P1; there is no peer pressure to bring back an awaitable removal (P3/P4 need an async entry point, which this PR removed on purpose).
- Failure (a) is narrower than P4's shared barrier: no caller of a second release awaits anything. What breaks is only that `pending_done` resolves early. The guard keeping a reference to the task it detached (instead of forgetting it) and letting a repeated `release` attach `pending_done` to that same task is the minimum fix, and it is P4's idea without the awaitable API. Peers handle repeated removal as a tolerated no-op (P2); making `Bus.remove_listener` return early on an already-removed listener, as `remove_job` does, matches that and also drops the duplicate `removed_at` write.
- Failure (b) is P5: peers put one bounded drain at the lifecycle boundary, not on every removal. Hassette already owns that drain (`drain_task_bucket`), and unlike HA's `async_block_till_done` it does see cancelling tasks. Having `reset()` run that drain after its removals restores the guarantee with no new machinery. Its documented blind spot (tasks in `bus.task_bucket` rather than `app.task_bucket`) is worth checking against where guard runs live.
- None of the fixes on the table builds more than peers do, as long as no awaitable removal or shared-future API is added.

## Recommendation

1. Guard: keep the detached task on the guard so a repeated `release` resolves `pending_done` after that task finishes (fixes a; one field, no API change).
2. Make `Bus.remove_listener` an idempotent no-op for an already-removed listener, matching `Scheduler.remove_job` (P2).
3. Harness `reset()`: run the existing bounded drain after removing listeners and jobs (P5), rather than restoring an awaitable `remove_all_jobs()`.
4. Document once, on the bus/scheduler removal docs, that removal cancels an in-flight run without waiting for it to unwind (P1), which is what peers state.
5. #1099's interleave tests: one event-gated test per path (re-release during unwind) pins (1); no peer evidence bears on more.

## Sources

1. **AppDaemon `scheduler.py` / `state.py`** — https://github.com/AppDaemon/appdaemon (`appdaemon/scheduler.py` `cancel_timer`, `appdaemon/state.py` `cancel_state_callback`). Type: code. **Opened: yes.** `cancel_timer` and `cancel_state_callback` are `async def`, but they only delete the handle from a dict (and the admin entity). They never touch a running callback and return `bool`. A missing handle (including a second cancel) logs a warning unless `silent=True`. Relevance: removal is bookkeeping only. There is no in-flight cancel and no wait.
2. **AppDaemon API docs** — https://appdaemon.readthedocs.io/en/stable/AD_API_REFERENCE.html . Type: docs. **Opened: via search highlight only** (`cancel_timer(handle, silent=False) -> bool`, "silent: suppress warnings if the handle is not found"). Relevance: confirms the documented contract is "idempotent-ish with a warning, bool result".
3. **HA community: "Cancel_timer() reporting Invalid callback handle"** — https://community.home-assistant.io/t/cancel-timer-reporting-invalid-callback-handle/426416 . Type: forum. **Opened: yes (first post).** A user hits the second-cancel warning from ordinary retrigger code. Relevance: shows double-removal happens in real apps and the ecosystem answer is a warning plus `silent`.
4. **HA core `core.py`: `_async_remove_listener`, `async_block_till_done`** — https://github.com/home-assistant/core/blob/dev/homeassistant/core.py (lines ~1896 and ~1062 in the clone). Type: code. **Opened: yes.** The unsub callable is a sync `@callback`. A second call logs `_LOGGER.exception("Unable to remove unknown job listener")` and does not raise. `async_block_till_done` loops over `self._tasks` and skips any task where `cancelling(task)` is true, so a task already told to cancel is deliberately not waited on. Relevance: the closest peer for sync removal. Its test barrier excludes cancelling tasks by design.
5. **HA core `helpers/script.py`: `_ScriptRun.async_stop`, `Script.async_stop`, `Script.async_unload`, restart mode** — https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/script.py (lines ~874, ~2336, ~2358-2390). Type: code. **Opened: yes.** The run-level stop is awaitable: it sets a stop future, then `await self._stopped.wait()` if the run started. `Script.async_stop` collects the runs first, then `await asyncio.shield(create_eager_task(self._async_stop(aws,...)))`, where `_async_stop` is `await asyncio.wait(aws)`. `async_unload` sets `_unloaded` first, stops, then `_async_unload` raises `RuntimeError` if `_runs` is non-empty. Restart mode adds the new run, then `await self.async_stop(spare=run)`. Relevance: this is HA's execution-mode guard. Stop is async and waits for unwinding. The waited set is snapshotted before yielding, and `shield` keeps a cancelled waiter from abandoning the drain.
6. **HA core `helpers/entity.py` `async_remove` + `util/async_.py` `wait_shared_future`** — https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/entity.py (~1508) and `.../util/async_.py` (~51). Type: code. **Opened: yes.** The first `async_remove` creates `self.__remove_future` and runs the removal. Every later call does `await wait_shared_future(self.__remove_future)` and returns. The docstring says awaiting a shared future directly cancels it when a waiter is cancelled, so waiters use `asyncio.wait((future,))` instead. Relevance: this is a first-party example of the "one barrier for repeated release" fix, with the cancellation-safe wait included.
7. **pyscript `function.py` (reaper/waiter), `__init__.py` `hass_stop`** — https://github.com/custom-components/pyscript/blob/master/custom_components/pyscript/function.py (~120-200, 228-290) and `__init__.py` (~476-486). Type: code. **Opened: yes.** `task.unique`, `task.cancel` and the unique-name logic call `reaper_cancel(task)`, which only `put_nowait`s onto a queue. A reaper task does `cmd[1].cancel(); await cmd[1]` and swallows `CancelledError`. The caller does not wait. Shutdown is explicit: `unload_scripts`, then `Function.waiter_sync()`, then `waiter_stop()`, then `reaper_stop()`, which awaits the reaper task. Relevance: removal is fire-and-forget, and a separate drain barrier is used only at shutdown.
8. **NetDaemon `BackgroundTaskTracker.cs`, `Application.cs`** — https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel/Internal/BackgroundTaskTracker.cs and `src/AppModel/NetDaemon.AppModel/Internal/Application.cs`. Type: code. **Opened: yes.** The tracker keeps a `ConcurrentDictionary<Task,...>` and `DisposeAsync` is idempotent (`_isDisposed` flag). It loops `Task.WhenAny(WhenAll(tasks), 5s timeout)` until empty or timeout. `Application.UnloadContextAsync` wraps `ApplicationContext.DisposeAsync()` in `.WaitAsync(3s)`. A timeout logs "takes longer than expected, please check for blocking code" and the app is marked unloaded anyway. Relevance: a bounded, idempotent async barrier at the app level. It is not at the per-subscription level.
9. **StackOverflow "Subscription disposal — does it wait for subscription action to end?"** — https://stackoverflow.com/questions/41297461/ . Type: Q&A. **Opened: yes.** Answer: Rx `Dispose` does not wait. It is only ordered after the action when both run on the same thread. A second question (https://stackoverflow.com/questions/42655958/) asks how to await completion after unsubscribe (**Opened: no**, title only). Relevance: confirms the NetDaemon/Rx subscription `Dispose` is sync, non-waiting and idempotent, which is a documented limitation.
10. **APScheduler 4 `_schedulers/async_.py` + `docs/userguide.rst`** — https://github.com/agronholm/apscheduler (clone at 21a7f5c; `remove_schedule` ~l.586, userguide ~l.448-462). Type: code and docs. **Opened: yes.** `remove_schedule` is `async` and only removes from the data store. The userguide says "removing a schedule does not cancel any jobs derived from it". Jobs are cancelled separately (`JobOutcome.cancelled` -> `JobCancelled`). Relevance: schedule removal and in-flight run cancellation are separate operations, so "remove doesn't wait or cancel" is a documented choice.
11. **APScheduler 3 issue #390** — https://github.com/agronholm/apscheduler/issues/390 . Type: issue. **Opened: yes (first comments).** User expects `job.remove()` to stop the running job. Maintainer asks which stdlib function stops a running thread. Closed, no change. Relevance: a won't-fix documenting "remove doesn't stop in-flight runs". Threads can't be killed, which differs from asyncio.
12. **Node-RED `Flow.js` `stopNode`, `Node.js` `close`** — https://github.com/node-red/node-red/blob/master/packages/node_modules/@node-red/runtime/lib/flows/Flow.js (~l.29, 393, 770-790) and `.../nodes/Node.js` (~l.314-350). Type: code. **Opened: yes.** `node.close(removed)` returns a promise. If a close handler declares a `done` argument it is async, and otherwise it is sync. `stopNode` is `Promise.race([close, 15s timeout])` (`nodeCloseTimeout`, configurable). A timeout or rejection is logged and swallowed, and the flow continues. Relevance: a close contract with a done callback, a timeout, and "carry on after timeout".
13. **Python asyncio docs** — https://docs.python.org/3/library/asyncio-task.html . Type: official docs. **Opened: yes (via exa contents).** `Task.cancel()` only requests cancellation and the coroutine may delay or suppress it. The documented wait pattern is `task.cancel(); try: await task; except CancelledError`. `TaskGroup` "waits for all tasks" and `TaskGroup.cancel()` (3.15) is idempotent and callable after exit. `cancelling()`/`uncancel()` are described as internal machinery. Relevance: platform semantics. The wait is a separate step on a handle you keep.
14. **AnyIO cancellation docs** — https://anyio.readthedocs.io/en/stable/cancellation.html . Type: docs. **Opened: yes (excerpt).** Cancellation goes through cancel scopes. A task group's scope cancel plus `async with` exit is the barrier. Calling `cancel()` on an already cancelled scope is harmless. Finalizers that need `await` must run in a shielded scope. Relevance: structured-concurrency form of "cancel, then the owner's exit waits".
