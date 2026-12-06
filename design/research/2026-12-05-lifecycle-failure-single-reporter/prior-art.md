---
topic: "Reporting a shared lifecycle-setup failure exactly once"
date: 2026-12-05
status: Draft
---

# Prior Art: Reporting a Shared Lifecycle-Setup Failure Exactly Once

## The Problem

One failed `initialize()`/`start()` attempt can have several observers: the hook runner, the shared coordinator task, every caller joined to that task (shielded joiners, a fire-and-forget `start()` plus a direct await), and a parent whose own setup awaited the child. Each observer sees the same exception, and if each one logs it, a single failure turns into several ERRORs. Hassette currently hides this with a per-exception "already reported" mark (`_REPORTED_ATTR`, issue #4660 / spec 170 KI-001). This survey asks how comparable projects end up with one report per failure without a mark like that.

## How We Do It Today

The lifecycle code has four places that can report one init failure:

- `run_hooks` → `handle_failed`, which reports and sets FAILED
- `report_when_done` on the init coordinator task
- `report_when_done` on each `start()` joiner
- the `except` in `AppLifecycleInstances.initialize_instance`, which also attaches the "timed out while starting" note

Shutdown follows the same pattern. The body task's done-callback and the coordinator's `except` both report the same exception, the coordinator re-raises into its own done-callback, and `shutdown_batch` reports a child's shutdown exception again. When a child's `initialize()` fails inside its parent's init body, the parent's coordinator receives the same exception object. In every one of these cases, `deliver_failure`'s mark lets the first report through and drops the rest, including any later report's note.

## Patterns Found

### 1. The owner of the state transition is the only reporter; joiners get a state or bool
**Used by:** Home Assistant core (setup + config entries), NetDaemon, AppDaemon (partly)
**How it works:** The code that runs the hook and decides the component's resulting state wraps it in one catch, logs there, records failure as state/return value (`False`, `ConfigEntryState.SETUP_ERROR`, `ApplicationState.Error`), and does not re-raise. The shared future carries a bool, so concurrent callers have no exception to log. HA's `wait_shared_future` is how extra callers join.
**Strengths:** Single reporter by construction; no "already reported" marker; joiners can't double log; cancellation of a joiner doesn't hurt the others.
**Weaknesses:** Callers can't get the traceback or chain their own context; a parent must infer the cause from state.
**Example:** home-assistant/core setup.py lines ~191-216 (owner) and ~467-483 (catch + `_LOGGER.exception`); config_entries.py `__async_handle_config_entry_setup_error`; NetDaemon Application.cs `InstanceApplication`.
**Read:** HA setup.py, util/async_.py, config_entries.py (opened, dev branch); NetDaemon Application.cs (opened, main); AppDaemon app_management.py (opened, dev).

### 2. Shared future used only for abnormal exits; owner retrieves it to silence "never retrieved"
**Used by:** Home Assistant core
**How it works:** In `async_setup_component`'s `except BaseException`, the owner calls `future.set_exception(err)`, then `await future` inside `contextlib.suppress(BaseException)`, with the comment "Clear the flag as its normal that nothing will wait for this future", then re-raises. Normal failures never reach this path since they were converted to `False`.
**Strengths:** Uses asyncio's own retrieved-flag correctly, no custom attribute; extra waiters still see the exception.
**Weaknesses:** Easy to get wrong; relies on `Future.result()` clearing `__log_traceback` (futures.py lines 98-102, 209-213).
**Example:** home-assistant/core setup.py ~205-221.
**Read:** setup.py (opened), CPython futures.py (opened).

### 3. Layered exception wrapping with a single swallowing logger at the top
**Used by:** AppDaemon
**How it works:** Inner layers raise typed exceptions chained with `from` (`InitializationFail from e`, `AppStartFailure from exc`) and may emit a one-line warning without a traceback. One decorator (`wrap_async`) at the outermost per-app call logs the full chain and swallows it. Parent/dependent apps are not given a traceback; one aggregate warning lists "prevented" apps.
**Strengths:** One traceback per failure; chain preserves context; dependents reported as a single list.
**Weaknesses:** Each failure still produces two or three log lines (the warning at `start_app`, the traceback block, the aggregate); dedupe is by convention.
**Example:** app_management.py `start_app` (~473-482), `_create_and_start_apps` (~1272-1290); exceptions.py `wrap_async` (204-217).
**Read:** app_management.py and exceptions.py (opened, dev).

### 4. Parent reports "dependency failed" once, child reported itself
**Used by:** Home Assistant core, AppDaemon
**How it works:** HA `_async_process_dependencies` gathers dependency setups (each returns bool, each already logged its own error), then logs ONE error naming the failed dependencies ("Unable to set up dependencies of 'X'... failed: [...]"). Failed after-dependencies are only debug-logged. AppDaemon skips dependents and warns once with the list.
**Strengths:** Child logged once, parent logged once, and the parent's line names the child instead of repeating the traceback.
**Weaknesses:** So the answer to "child failure, parent setup awaits it" is both, one entry each at different levels of detail. A reader sees two lines per failure.
**Example:** setup.py `_async_process_dependencies` (~250-310).
**Read:** setup.py (opened); app_management.py (opened).

### 5. Worker/task owner catches, stores, reports once; awaiters get a wrapper exception on request
**Used by:** Textual workers
**How it works:** `Worker._run` catches `Exception`, stores it in `_error`, logs, and calls `app._handle_exception(WorkerFailed(err))` if `exit_on_error`. The underlying task never raises, so no "never retrieved". `wait()` raises `WorkerFailed` again for any awaiter.
**Strengths:** Reporting site is the runner; `exit_on_error=False` lets the caller own the report.
**Weaknesses:** An awaiter that doesn't catch `WorkerFailed` can cause a second report; there is no dedupe, the opt-out flag is the control.
**Example:** textual/worker.py ~358-390 and ~423-452.
**Read:** worker.py (opened, main).

### 6. Structured propagation to the parent (exception groups) with a loop-handler last resort
**Used by:** asyncio.TaskGroup (trio/anyio nurseries behave similarly [not opened])
**How it works:** Children's exceptions are collected, re-raised once from the group's exit; the loop exception handler is used only when an error would otherwise be dropped.
**Strengths:** Exactly one reporter (whoever catches the group) by construction.
**Weaknesses:** Requires the structure be a tree; doesn't fit "several joiners to one shared start".
**Read:** taskgroups.py (opened).

### 7. Timeout reported by the setup runner, never by the waiter
**Used by:** Home Assistant core, NetDaemon
**How it works:** HA wraps only the integration's setup call in `async_timeout`; the `TimeoutError` branch logs "Setup of 'X' is taking longer than N seconds. Startup will proceed without waiting any longer" and returns False, in the same function as the exception branch (so one report either way). Separate `call_later` warning at SLOW_SETUP_WARNING (soft) is cancelled in `finally`. NetDaemon logs a warning at 5 s but keeps awaiting, "so we do not miss errors", so a late failure is still reported by the single catch.
**Strengths:** Timeout and failure share one catch, so can't both log.
**Weaknesses:** HA's timeout cancels the hook and returns False; NetDaemon's soft timeout leaves the hook running.
**Example:** setup.py ~467-476; Application.cs `InstanceApplication` ("Continue to wait even if timeout is set").
**Read:** setup.py, Application.cs (opened).

## Anti-Patterns
- Awaiting a shared future directly from each joiner: a cancelled joiner cancels the shared future (HA added `wait_shared_future` for this; docstring in util/async_.py).
- A per-component log at the owner plus a done-callback on the shared task that also logs: not found in any peer; every peer has one catch site.

## Gaps
- No peer uses a per-exception "already reported" marker; asyncio's `__log_traceback` is a per-future retrieved flag (the nearest analogue, and it only controls the "never retrieved" log).
- Node-RED has no shared in-flight start; it just catches and prints. pyscript, anyio/trio source not opened. No project found that documents duplicate logs as an accepted limitation; AppDaemon silently accepts 2-3 lines per failure.

## Relevance to Us

- **Every peer has a single reporter, and it's the code that sets the failed state.** HA's `_async_setup_component` and `ConfigEntry.async_setup`, and NetDaemon's `InstanceApplication`, each have one catch that logs and records the state. In Hassette, `handle_failed` already pairs the report with the FAILED transition, so it's the natural single reporter. The coordinator done-callback, the joiners and the caller's `except` are the extra reporters peers don't have. The anti-pattern the research names, an owner that logs *plus* a done-callback on the shared task that also logs, is exactly the duplication the mark covers for.
- **In peers, joiners never get anything to report.** HA's joiners receive a bool through `wait_shared_future`. Hassette's joiners re-raise the exception, which is public behaviour: `await app.initialize()` raises. Hassette can keep that behaviour and still have one reporter, as long as joiners and callers don't report what they receive from the attempt. Their only job is to report failures that originate with them: an admission refusal raised before the attempt exists, or the caller's own timeout.
- **Parent and child each get one line, and only the child's carries the traceback.** HA and AppDaemon log the child's error with its traceback, then log one parent line that names the failed dependency. Nobody repeats the traceback for the parent. Without a mark, Hassette needs a structural way to tell "my own body failed" apart from "a child I awaited failed".
- **The timeout is reported by the code that owns the timeout,** in the same `try` as the exception branch, so only one of the two can log. In Hassette that's `initialize_instance`, which already owns the `fail_after`.
- **The mark itself has no peer.** asyncio's per-future "retrieved" flag is the closest thing, and it only controls the "exception was never retrieved" log.

## Recommendation

Make the code that sets the FAILED state the single reporter for failures inside the attempt, as HA and NetDaemon do. Joiners and callers re-raise without reporting, except for failures they cause themselves (an admission refusal, or a timeout from the caller's own scope). For a child that fails inside its parent's setup, follow HA: the child reports its own failure with the traceback, and the parent either records one line naming the child or nothing, but never repeats the traceback. Put the timeout report in the scope that owns the timeout. Drop the mark entirely; no peer carries one.

Coverage gaps: I didn't open anyio, trio or pyscript. Node-RED has no shared in-flight start to compare against.

## Sources

**Reference implementations**
- https://github.com/home-assistant/core/blob/dev/homeassistant/setup.py: shared setup futures, a single catch-and-log, the parent "dependencies failed" line, and timeout handling
- https://github.com/home-assistant/core/blob/dev/homeassistant/util/async_.py: `wait_shared_future`, which lets a joiner wait without cancelling the shared future
- https://github.com/home-assistant/core/blob/dev/homeassistant/config_entries.py: one setup error handler that logs, stores the state and returns nothing
- https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/app_management.py and `exceptions.py`: chained wrappers with one swallowing logger at the top
- https://github.com/net-daemon/netdaemon/blob/main/src/AppModel/NetDaemon.AppModel/Internal/Application.cs: one catch that logs and sets the Error state
- https://github.com/python/cpython/blob/main/Lib/asyncio/futures.py: the per-future retrieved flag
- https://github.com/python/cpython/blob/main/Lib/asyncio/taskgroups.py: collects child errors and re-raises them once
- https://github.com/Textualize/textual/blob/main/src/textual/worker.py: the runner catches and reports once, and `wait()` re-raises `WorkerFailed`
- https://github.com/node-red/node-red/blob/master/packages/node_modules/@node-red/runtime/lib/flows/Flow.js: no shared start, so nothing to compare
