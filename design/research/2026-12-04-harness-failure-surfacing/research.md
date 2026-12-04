---
proposal: "Make AppTestHarness surface app failures from startup (#1328), from bus and scheduler handlers (#1329), and from shutdown (#1340) as test failures carrying the original exception, with one defined rule for combining several failures."
date: 2026-12-04
status: Draft
flexibility: Leaning
motivation: "An on_initialize exception reads as a 5 s RUNNING timeout, and a handler, job, or on_shutdown exception leaves the test green. The real error shows up only in the logs."
constraints: "Pre-v1: clean breaks, no compat shims. Framework whose callers live in other repos."
non-goals: "Changing production CommandExecutor isolation. Pytest plugin or fixture redesign."
depth: normal
---

# Research Brief: How a Test Harness Surfaces App Failures

**Initiated by**: prior-art research for #1328, #1329, and #1340: how peer harnesses report startup, handler, and shutdown failures, and how they combine several failures in one operation.

## Bottom line

- **Peers agree on two things:** raise the original exception rather than a timeout or a wrapper, and stop waiting as soon as the app has crashed. Starlette's `TestClient`, asgi-lifespan's `LifespanManager`, Textual's `run_test`, Dramatiq's `StubBroker.join`, Celery's eager mode, and both AppDaemon test libraries all re-raise the user's exception object. None of them aggregates: each surfaces the first failure and drops the rest (HA, Textual, Dramatiq) or stops at the first (AppDaemon libraries). Hassette's `DrainError` already aggregates, so on combining failures there is no peer consensus to follow. The stdlib and trio direction is a strict `ExceptionGroup`: the same type whether one or many failed (trio 0.25 made this the default, `asyncio.TaskGroup` works this way, and pytest 8.4 added `RaisesGroup` for it).
- **#1328 is lighter than the issue suggests.** `start(app)` already returns the joiner task, and its docstring says it "raises the attempt's exception when it fails". Awaiting that task under the readiness timeout gives the original exception with no polling and no terminal-state race, which is asgi-lifespan's pattern. Add the app key with `exc.add_note()` instead of wrapping, so `pytest.raises(RuntimeError)` still matches.
- **#1329's diagnosis is stale, and the fix lives entirely in the harness.** A probe on main shows that direct handler and job exceptions never reach `CommandExecutor`, because the harness stubs it. They crash the `bus:mode_invocation` and `scheduler:mode_invocation` tasks in the app's Bus and Scheduler task buckets, and the drain records only `app.task_bucket`. The fix is to record the failure in `harness_dispatch` (`_harness_support.py`) and raise it from the `simulate_*` call or `trigger_due_jobs` that triggered it. Production code doesn't change.
- **Error handlers should run and the original should still fail the test.** In production an error handler is a notification: `CommandExecutor` logs the failure at ERROR, records it as ERROR, and only then spawns the handler (`command_executor.py` ~489–505). Starlette's `ServerErrorMiddleware` does the same ("We always continue to raise the exception… allows test clients to optionally raise the error"). The harness currently does the opposite: when a handler is registered, `harness_dispatch` swallows the original. Celery's eager-propagate mode skips `on_failure` altogether, and it is the counter-example to avoid.
- **#1340 is also lighter than written.** `app.shutdown()` doesn't raise when `on_shutdown` raises. It returns a `FAILED` outcome (probe), so the `try/except` in `_safe_app_shutdown` isn't what hides the failure; discarding the outcome is. Fail a clean exit when the outcome is anything but `DONE`. When the body already failed, attach the teardown diagnostics to the body's exception with `add_note()` (Starlette's `exc_type is None` guard). The tmpdir criterion is moot: `shutil.rmtree(..., ignore_errors=True)` can't raise.
- **Don't add an opt-out knob yet.** Starlette (`raise_server_exceptions=False`) and Dramatiq (`fail_fast=False`) ship one, so a test can assert on the degraded result. In hassette the drain reaches quiescence before raising, so `with pytest.raises(DrainError):` followed by ordinary assertions already covers that case.

## Current behavior (probe on main, 2026-12-04)

A throwaway script ran four broken apps through `AppTestHarness`:

| App fails in | What the test sees | Where the real error went |
|---|---|---|
| `on_initialize` | `TimeoutError: Timed out waiting for InitApp RUNNING after 5.0s`, `__cause__=None` | ERROR log: "start joiner task 'resource:start:x' finished with an unhandled exception" |
| bus handler (`simulate_state_change`) | returns normally | ERROR log: `[x.Bus.TaskBucket] task bus:mode_invocation crashed` |
| scheduled job (`trigger_due_jobs`) | returns `1` | ERROR log: `[x.Scheduler.TaskBucket] task scheduler:mode_invocation crashed` |
| `on_shutdown` | clean exit | ERROR log from `Lifecycle`: "x failed: ValueError - shutdown failed" |

The user docs describe some of this as intended. `docs/pages/testing/harness.md` ("Testing Startup Failures") and `snippets/testing_startup_failure.py` document the `TimeoutError`. The `DrainError` row in the drain table says "One or more handlers raised an exception", which is true only of tasks those handlers spawn. All three fixes change documented behavior, so all three need docs updates.

## #1328: startup failure

**What peers do**

- **asgi-lifespan** (`_manager.py`): when the app's lifespan crashes, `run_app` stores the exception and sets both the startup and shutdown completion events, "so don't make '.startup()' and '.shutdown()' wait unnecessarily (or they'll timeout)". Then `startup()` runs `raise self._app_exception`, unwrapped. The timeout (`startup_timeout=5`) applies only when the app hangs. `__aenter__` closes its exit stack on failure and re-raises.
- **Starlette `TestClient.__enter__`**: `wait_startup()` calls `self.task.result()` on `lifespan.startup.failed`, which re-raises the original from the lifespan task.
- **Textual `run_test`**: a crash sets `app_ready_event` in a `finally`, and `Pilot._wait_for_screen` races `_exception_event`, so startup doesn't hang. The exception itself is re-raised at context exit ("so test frameworks are aware"), not on entry.
- **HA**: setup failure surfaces as a returned state (`async_setup_component` returns `False`, `ConfigEntryState.SETUP_ERROR`), because "the integration failed to load" is HA's production outcome too. That doesn't carry over to hassette, which treats a failed app as a test failure.
- **appdaemon-testing**: `automation_fixture` calls `initialize()` inline, so the exception propagates raw.

**What this means for hassette**: replace the `wait_for(lambda: app.status == RUNNING)` poll with an awaited `start(app)` joiner under `Timeouts.WAIT_FOR_READY`. Success, failure, and hang each get a distinct result, and nothing races a terminal transition. The issue wants the observation to watch `FAILED`/`CRASHED` states without racing them, which is heavier than this and unnecessary. For "identifies the app", use `add_note(f"AppTestHarness: {app_key} failed during on_initialize")` rather than a new wrapper type. Wrapping would break `pytest.raises(OriginalError)`, which every peer above preserves. One thing to check during the build: that the joiner completes once an `App` reaches RUNNING (probe evidence fits, but it wasn't asserted). Teardown masking during a failed `__aenter__` (`await exit_stack.aclose(); raise`) is the same problem as #1340, so use the same guard there. Then delete `capturing_initialize_errors` in `tests/integration/test_examples_initialize.py`, as the issue comment asks.

## #1329: handler and job failures

**What peers do**

| Peer | Production isolates? | Test surface | When | Several failures | Opt-out |
|---|---|---|---|---|---|
| Starlette `TestClient` | yes (500 response) | original exception | at the request call | one per request | `raise_server_exceptions=False` |
| Dramatiq `StubBroker.join` | yes (dead letter) | first dead letter's original exception, `from None` | at `join()` | first only | `fail_fast=False`, `fail_fast_default`; default flipped to `True` in 2.0 |
| Celery eager | yes | original exception | at `apply()` | n/a | off by default (`task_eager_propagates`) |
| HA `hass` fixture | yes (sync listener errors logged as "Error running job") | exceptions reaching the loop's exception handler | at fixture teardown | first non-ignored only | `IGNORE_UNCAUGHT_EXCEPTIONS` list |
| Textual `run_test` | no (the app exits) | first unhandled exception | at context exit | first only | none |
| appdaemon-testing, Appdaemon-Test-Framework | yes in AppDaemon | raw, callbacks called inline | at `set_state` / `fast_forward` | stops at first | none |
| NetDaemon | `SubscribeSafe`/`SubscribeAsync` log | nothing test-specific | n/a | n/a | n/a |

**Error-handler interplay**: two peers take opposite positions. Starlette's catch-all `ServerErrorMiddleware` runs the 500 handler and then re-raises, so the handler runs and the test still fails. A specific exception handler that returns a response counts as recovered. Celery's tracer does `def on_error(...): if propagate: raise` before `handle_error_state`, so in eager-propagate mode `on_failure` and errbacks never run. Hassette's production semantics match Starlette's catch-all, not Celery: its error handlers receive every exception, the execution is recorded ERROR whether or not one exists, and nothing a handler does turns the failure into success.

**What this means for hassette**

- **Where to capture.** In `harness_dispatch`: catch the handler's exception, record it in a harness-owned collector, run the error handler (record its exception too, after the original), and don't re-raise. Not re-raising matches production (the executor doesn't propagate) and removes the "task crashed" log noise. Because this point sits closer to the handler than any task bucket, nothing gets reported twice, which installing more recorders on the Bus and Scheduler buckets wouldn't guarantee. It also covers every execution mode, since the mode guard's child task calls `executor.execute`, which is the stub. The issue lists `command_executor.py` as affected. It isn't, because the harness never runs the real executor.
- **When to raise.** At the triggering call, as the strong peers do: `simulate_*` raises from its drain once the system is quiescent, and `trigger_due_jobs` checks the collector after its dispatch loop. A failure recorded outside any harness call, such as a job fired by the real serve loop, should fail the test at clean exit. That is the HA and Textual backstop, and it belongs with the #1340 exit check.
- **Combining failures.** Peers offer no model here, because they drop failures 2..N, and the issue's acceptance criteria rule that out. Hassette already chose strict aggregation (`DrainError` is raised even for a single failure). The pre-v1 clean break is to make `DrainError` subclass `ExceptionGroup`, holding the original handler exceptions with the task or listener name added as a note. pytest then prints every sub-traceback, where today the message shows the first and says "(N more — see .task_exceptions)", and `except* ValueError` / `pytest.RaisesGroup(ValueError)` work. Trio's move to strict groups by default (0.25) is the argument against the alternative: raising the raw exception for one failure and a group for several makes the type depend on the count. Direct-handler failures and spawned-task failures go into the same group. The cost: `.task_exceptions` becomes `.exceptions`, and every `except DrainError` in the docs snippets and tests changes.

## #1340: shutdown failure

**What peers do**

- **Starlette**: on `__exit__`, `wait_shutdown()` re-raises the original from the lifespan task (`self.task.result()`). Per request, `close_app` raises a server exception only `if exc_type is None`, so a failure already propagating stays primary. The lifespan path has no such guard.
- **asgi-lifespan**: `__aexit__` registers `shutdown` only when `exc_type is None`, so a failed body skips shutdown entirely. Hassette can't copy that, because its teardown restores process-global state (ContextVar, time patchers, task factory, timezone).
- **HA `verify_cleanup`**: `pytest.fail("Lingering task after test …")` / "Lingering timer…", with `expected_lingering_tasks` / `expected_lingering_timers` parametrize opt-outs. This is the analog of a `ShutdownOutcome` that names `still_running` tasks.
- **pytest itself** reports a teardown error next to a test failure ("1 failed, 1 error") instead of replacing it. That isn't available to a context manager used inside the test body.
- **Python `AsyncExitStack`**: a callback that raises while the body's exception propagates replaces it, leaving the body's exception only in `__context__` (checked locally: `RuntimeError('shutdown')` with context `ValueError('body')`). So the guard has to be written explicitly.

**What this means for hassette**

- Read the `ShutdownOutcome` returned by `app.shutdown()`. On a clean body exit, raise if `result` is `FAILED`, `TIMED_OUT`, or `INCOMPLETE`. If `store.close()` or `harness.stop()` also failed, use the same group type as #1329, so one rule covers every surface: cleanup failures on a clean exit are always raised as one group.
- When the body or startup already failed, run all cleanup, then add each cleanup failure to the propagating exception with `add_note()`. Today they go only to a WARNING log. This is Starlette's `exc_type is None` guard, and it keeps the user's own exception, so `pytest.raises` still works.
- **Original traceback.** `run_hooks()` returns the hook exceptions, but `shutdown_hook_outcome()` (`resources/operations.py:164`) keeps only `type(hook_errors[0]).__name__` in `reason`. Without a change, the harness can raise only a summary (result plus reason), with no original traceback. Peers re-raise the original. The fix is to carry the hook exceptions on `ShutdownOutcome` (a `compare=False` field, merged by `merge_outcomes`). It is the only production change across the three issues, so whether to make it is a decision for you.
- Drop the "distinguish temporary-directory deletion errors" criterion. `_cleanup_tmpdir` calls `shutil.rmtree(data_dir, ignore_errors=True)`, so its `except` is dead code.

## Open questions

- [ ] Should a clean exit fail on a `DONE` outcome with non-empty `still_running` (restart-unsafe)? HA fails on lingering tasks but needs an opt-out list. In hassette this could turn currently green tests flaky. Try it against the test suite before deciding.
- [ ] Should `ShutdownOutcome` carry the hook exceptions (see #1340)? The alternative is a summary-only shutdown failure that points at the logs.
- [ ] Should `DrainError` become an `ExceptionGroup` in the #1329 PR, or in a separate breaking change first? It changes `.task_exceptions` and the docs snippets either way.
- [ ] The probe didn't check that the `start()` joiner resolves at RUNNING for an `App` with children, or what it raises when startup times out rather than failing. Pin both with tests when building #1328.

## Sources

- HA pytest plugin, `hass` fixture exception handler, `verify_cleanup`, `expected_lingering_*`: https://github.com/home-assistant/core/blob/dev/packages/pytest-homeassistant/pytest_homeassistant/plugins.py
- HA core bus listener isolation ("Error running job"): https://github.com/home-assistant/core/blob/dev/homeassistant/core.py
- Textual `run_test` / `_handle_exception`: https://github.com/Textualize/textual/blob/main/src/textual/app.py ; `Pilot._wait_for_screen`: https://github.com/Textualize/textual/blob/main/src/textual/pilot.py
- Starlette `TestClient`: https://github.com/encode/starlette/blob/master/starlette/testclient.py ; `ServerErrorMiddleware`: https://github.com/encode/starlette/blob/master/starlette/middleware/errors.py
- asgi-lifespan `LifespanManager`: https://github.com/florimondmanca/asgi-lifespan/blob/master/src/asgi_lifespan/_manager.py
- Dramatiq `StubBroker.join(fail_fast=…)`: https://github.com/Bogdanp/dramatiq/blob/master/dramatiq/brokers/stub.py
- Celery `task_eager_propagates`: https://docs.celeryq.dev/en/stable/userguide/configuration.html ; tracer `on_error`: https://github.com/celery/celery/blob/main/celery/app/trace.py
- appdaemon-testing `set_state`: https://github.com/nickw444/appdaemon-testing/blob/master/appdaemon_testing/hass_driver.py ; Appdaemon-Test-Framework scheduler mock: https://github.com/FlorianKempenich/Appdaemon-Test-Framework/blob/master/appdaemontestframework/appdaemon_mock/scheduler.py
- NetDaemon `SubscribeSafe` / `SubscribeAsync`: https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel/ObservableExtensions.cs
- Trio 0.25.0 strict exception groups default: https://trio.readthedocs.io/en/stable/history.html ; https://github.com/python-trio/trio/pull/2886
- pytest 8.4 `RaisesGroup`: https://docs.pytest.org/en/8.4.x/how-to/assert.html
- Earlier hassette survey of user-facing test tooling (no overlap with failure surfacing): `design/research/2026-05-30-test-tooling-prior-art/research.md`
