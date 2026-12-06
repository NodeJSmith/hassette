---
topic: "Errors raised while recording a component's failure state"
date: 2026-12-06
status: Draft
---

# Prior Art: Errors Raised While Recording a Failure State

## The Problem

When a component fails during setup, the framework logs the failure and then records a failed state. In hassette, that second step (`handle_failed`/`handle_crash`) sets the status and then sends a status event, and that send can raise. Spec 171's ship-time challenge found three consequences. The send error replaces the already-reported original on the way out (Finding 3). The init task and `start()` joiners only retrieve exceptions, so that replacement is never logged (Finding 4). And the four report-then-transition sites disagree on whether a send error propagates (Finding 5). The question is whether comparable projects guard this step at all.

## How We Do It Today

- `fail_attempt` (lifecycle.py) calls `report_failure`, then `handle_failed`. A send error propagates, which D1 accepted.
- `initialize_children` (operations.py) logs a WARNING, then calls `handle_failed` unguarded and re-raises the child's exception.
- `run_hooks` (operations.py) wraps `handle_failed` in `suppress(Exception)`, because shutdown hooks must keep going.
- `_serve_wrapper` (service.py) calls `report_service_failure`, then `handle_failed`/`handle_crash`.
- `handle_failed` sets `status = FAILED` before it sends, so a raising send never leaves a stale status.
- `Hassette.send_event` already drops closed-stream errors. What can still raise is an unwired EventStreamService, an unexpected stream bug, or a cancellation, which is a BaseException and so outside every `except Exception`.
- Listeners run on the bus's own tasks, so a subscriber error can't reach the sender.

## Patterns Found

### 1. Guard each subscriber, not the state-set; emit never raises to the emitter
**Used by:** Home Assistant core (also asyncio loop handler)
**How it works:** The state transition itself is plain assignments. The broadcast step isolates every listener/callback in `try/except Exception: log` so one bad subscriber neither raises into the failure-recording path nor starves other subscribers. The failure path in `config_entries.py` has no extra guard.
**Strengths:** Secondary errors can't replace the original or skip the state; the fix sits in the emit primitive, so every caller gets it once; no per-site policy.
**Weaknesses:** Only covers subscriber errors, not an error in the state write or in cleanup before it. `except Exception` does not cover `CancelledError`.
**Example:** https://github.com/home-assistant/core/blob/dev/homeassistant/config_entries.py (`_async_process_on_state_change`); https://github.com/home-assistant/core/blob/dev/homeassistant/core.py (`_async_dispatch`); https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/dispatcher.py
**Read:** config_entries.py ~1247-1275, ~1425-1437; core.py ~1740-1745; dispatcher.py `_generate_job`/`async_dispatcher_send`/`log_exception` (opened, dev).

### 2. Wrap the error-recording/handling hook in try/except and log the secondary error
**Used by:** Protean (explicit, with comment and docs)
**How it works:** After logging the primary failure, call the error hook in its own `try/except Exception: logger.exception("...error_handler_failed")`, then continue. Original already logged; secondary logged separately with its own traceback.
**Strengths:** Smallest explicit machinery for exactly this question; both errors visible; the loop/engine continues.
**Weaknesses:** Written at each site (two in engine.py); the secondary traceback doesn't name the original except by adjacency in the log.
**Example:** https://github.com/proteanhq/protean/blob/main/src/protean/server/engine.py (`engine.error_handler_failed`, `broker.error_handler_failed`)
**Read:** engine.py ~600-620 and ~1405-1425 (opened).

### 3. Accept the limitation: failure state-set is unguarded
**Used by:** AppDaemon, NetDaemon, Home Assistant core (setup/state-set itself)
**How it works:** The except block logs the failure, then sets the failed state with no inner guard. A raise there propagates out of the except block (Python: original is `__context__` of the new error; C#: original is lost from the exception, though already logged). Whatever sits above handles it: AppDaemon's `wrap_async` logs it via `unexpected_block`/`format_exc` (which prints the "During handling of the above exception" chain); NetDaemon has no catch above, so later apps stop loading; HA's `_async_setup_component` and `async_setup` have none either, leaving a stale `SETUP_IN_PROGRESS`/missing `SETUP_ERROR`. No issue/doc discussing this was found in any of them `[no source found]` for a documented decision.
**Strengths:** No extra code; secondary failure is visible as a crash/log rather than hidden.
**Weaknesses:** The component can be left in a stale state; in NetDaemon one app's state-save failure aborts the rest of startup; the secondary error replaces the original on the way out.
**Example:** https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/app_management.py (`start_app`); https://github.com/net-daemon/netdaemon/blob/main/src/AppModel/NetDaemon.AppModel/Internal/Application.cs (`InstanceApplication`)
**Read:** app_management.py 473-482, 1284-1290; exceptions.py 172-217; Application.cs 110-141; AppModelContext.cs 15-30 (opened).

### 4. Teardown paths guard and continue; setup paths propagate
**Used by:** NetDaemon, Home Assistant core, Protean
**How it works:** NetDaemon `UnloadContextAsync` catches all exceptions, logs, nulls the context and returns, while `InstanceApplication`'s catch does not guard. HA's unload logs `Error unloading entry` and still sets `FAILED_UNLOAD` and returns False; the on-state-change callbacks are isolated. Two different policies by phase, not a shared helper.
**Strengths:** Matches the need: teardown must finish; setup failures are allowed to be loud.
**Weaknesses:** Policy lives implicitly at each site; easy to guard one site and miss another (NetDaemon's setup catch is the unguarded one next to the guarded unload).
**Example:** Application.cs `UnloadContextAsync` (64-86) vs `InstanceApplication` (116-141); config_entries.py ~1181-1205
**Read:** both files opened.

### 5. Done-callback / handle exceptions go to a central handler that logs
**Used by:** asyncio (loop `Handle._run`, TaskGroup)
**How it works:** An exception raised from a done-callback is passed to `loop.call_exception_handler`, which logs "Exception in callback ..." by default. A callback that only retrieves (`task.exception()`) silences "never retrieved" for the task but does not log it. TaskGroup logs via the handler only for errors it would otherwise drop.
**Strengths:** A callback raising can't be lost; no custom machinery.
**Weaknesses:** Output is a generic log line with no link to the originating failure; per-callback guards are not provided.
**Example:** https://github.com/python/cpython/blob/main/Lib/asyncio/events.py (`Handle._run`)
**Read:** events.py 89-107 (opened); taskgroups.py (grep of `call_exception_handler` sites only).

### 6. One shared "fail" helper
**Used by:** [no source found] as a deliberate centralization of "log + set state + guard". The closest are HA `__async_handle_config_entry_setup_error` (centralizes logging and reason extraction, then each caller sets state itself at ~1008 and ~1062) and Protean's two copy-pasted try/except blocks. Nobody read centralizes the guarded record-failure step.
**Read:** config_entries.py 762-830, 1000-1062 (opened).

## Anti-Patterns
- Putting the *success* state-save in the same `try` as the setup body (NetDaemon `SaveStateIfStateManagerExist(Running)`): a failure recording success is reported as a setup failure and flips the app to Error.
- Guarding cleanup-before-state (`finally: await _async_process_on_unload`, HA) is absent: a raise there skips the `SETUP_ERROR` state-set, not covered by the broadcast guard.

## Emerging Trends
None found.


## Relevance to Us

- **Accepting the limitation is the peer default (pattern 3), but in the peers the secondary error stays visible.** AppDaemon's top-level handler prints the exception chain, and in NetDaemon the error crashes startup. In hassette the replacement ends at `mark_exception_retrieved` and leaves no log at all. So "accept like the peers do" here means accepting more silence than any of them has.
- **HA puts its guard in the broadcast primitive, not at each site (pattern 1).** Hassette's bus already isolates listeners, so the subscriber half is covered. The other half, the send itself raising, has no guard anywhere.
- **Teardown guards and setup propagates (pattern 4).** `run_hooks` versus `fail_attempt` follows this split, so the divergence matches what peers do. Peers also show its weakness: the policy is implicit at each site, and one site gets missed (`initialize_children` was never decided).
- **Nobody has a shared log-and-transition helper (pattern 6).** Consolidating the pair (Finding 5 B) would go beyond what any peer does. A guard inside the transition primitive would not: that is HA's placement, applied to the send.
- **The fixes being weighed:** a per-site guard at two more sites (Finding 3 A) matches Protean's shape. A reported-signal in the drain (Finding 4 C) matches no peer.

## Recommendation

Two outcomes fit the evidence:

1. **Guard once, inside the transition.** `handle_failed`/`handle_crash` catch a raising send, report it as a failure of its own, and return normally. This uses HA's primitive-level placement and Protean's "log the secondary error" behaviour. Every caller then gets one policy, `run_hooks`' `suppress(Exception)` goes away, and the drain only ever receives exceptions that were already reported.
2. **Accept and document everywhere.** This is what AppDaemon, NetDaemon and HA setup do, and it costs no code. Unlike in those peers, though, the lost error leaves no trace in hassette.

Leaning (1). It is one guard in the place HA would put it, rather than guards at several sites. It removes code from `run_hooks`. And it closes the one silent hole without bringing back a reported-mark.

## Gaps

- No peer documents a decision on this. Their behaviour was read from code.
- Node-RED, OTP `terminate/2`, anyio/trio and pyscript were not opened.

## Sources


- **home-assistant/core `homeassistant/config_entries.py`** (clone, dev). Type: source. **Opened:** yes.
  - Takeaway: setup failure path is `except -> __async_handle_config_entry_setup_error` (logs), then `finally: _async_process_on_unload` (only if not result), then `_async_set_state(SETUP_ERROR)` (lines ~1028-1062). None of the three is wrapped. `_async_set_state` mutates fields, then `async_dispatcher_send_internal(...)`, then `_async_process_on_state_change()` (~1247-1275). The *subscriber fan-out* is guarded per listener: `_async_process_on_state_change` wraps each `func()` in `try/except Exception: self.logger.exception("Error calling on_state_change callback...")` (~1425-1437).
  - Relevance: HA guards the broadcast listeners, not the state-set itself. A raising listener can't stop the state from being recorded or other listeners from running.
- **home-assistant/core `helpers/dispatcher.py`, `core.py` (`_async_dispatch`), `util/logging.py`**. Type: source. **Opened:** yes.
  - Takeaway: dispatcher wraps non-callback targets in `catch_log_exception`; callback targets are called in `try/except Exception: log_exception(...)`. Event bus `_async_dispatch` wraps each listener in `try/except Exception: _LOGGER.exception("Error running job: %s", job)` (core.py ~1740). So HA's emit primitives never raise to the emitter because of a subscriber.
- **home-assistant/core `setup.py` (`_async_setup_component`, ~440-480)**. Type: source. **Opened:** yes.
  - Takeaway: `except (CancelledError, SystemExit, Exception)` does `_LOGGER.exception(...)` then `async_notify_setup_error(...)` then `return False`, all unguarded. If the notification call raised, it would propagate out with the original as `__context__`; no handling exists. `finally` only cancels the warn timer.
- **AppDaemon/appdaemon `app_management.py` + `exceptions.py`** (clone, dev). Type: source. **Opened:** yes.
  - Takeaway: `start_app` (~473-482): `except Exception as e:` logs a one-line warning, then `await self.set_state(app_name, state="initialize_error")` (unguarded; `set_state` at ~198 awaits `AD.state.set_state`), then `raise InitializationFail from e`. The only catch above is `wrap_async` (`safe_start`, ~1284-1290), which calls `user_exception_block` for `AppDaemonException` (walks `__cause__` only, `get_exception_cause_chain`) and `unexpected_block` otherwise (logs `traceback.format_exc()` line by line). It does not care which of the two errors it is.
- **net-daemon/netdaemon `Application.cs`, `AppModelContext.cs`** (clone, main). Type: source. **Opened:** yes.
  - Takeaway: `InstanceApplication` (~116-141): `catch (Exception e) { LogError(e, "Error loading app"); await SetStateAsync(Error); }`. `SetStateAsync(Error)` -> `SaveStateIfStateManagerExistAsync` is unguarded inside the catch, so a throw there escapes `InitializeAsync`; `AppModelContext.InitializeAsync` (line ~27) `await app.InitializeAsync()` in a foreach with no try, so one failed state-save aborts loading of the later apps. Also `SaveStateIfStateManagerExistAsync(Running)` sits inside the same `try`, so a failure *recording success* is logged as "Error loading app" and flips the app to Error. In C# a throw inside `catch` replaces the original (no automatic chain like Python's).
  - Unload path differs: `UnloadContextAsync` catches everything and logs, so teardown continues.
- **proteanhq/protean `server/engine.py`** (clone). Type: source. **Opened:** yes (~600-620, ~1405-1425).
  - Takeaway: after logging a handler failure, the hook that records/handles it is wrapped: `try: handler_cls.handle_error(exc, message) except Exception: logger.exception("engine.error_handler_failed")`, with the comment "A failing error handler must not stop the engine, so the error is logged." Same shape in two sites. Docs state it too: https://docs.proteanhq.com/patterns/classify-async-processing-errors/ (**Opened:** search snippet only).
- **CPython `Lib/asyncio/events.py` `Handle._run`** (clone). Type: source. **Opened:** yes (89-107).
  - Takeaway: an exception from a done-callback is not retrieved silently or re-raised; it goes to `loop.call_exception_handler({'message': 'Exception in callback ...', 'exception': exc})`, i.e. logged by the default handler. `SystemExit`/`KeyboardInterrupt` propagate.
- **CPython `Lib/asyncio/taskgroups.py`**. Type: source. **Opened:** grep only (lines ~150, 267-298: `_on_task_done` uses `call_exception_handler` for errors that would otherwise be lost).
- **Erlang/OTP gen_server docs** https://www.erlang.org/doc/apps/stdlib/gen_server.html. Type: docs. **Opened:** search snippet only. Says a failing callback terminates the process; nothing read about an error inside `terminate/2`. Not used as evidence.
- **Node-RED**: not opened. No claim.
