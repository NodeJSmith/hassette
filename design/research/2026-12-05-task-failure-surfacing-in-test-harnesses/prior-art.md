---
topic: "How async test harnesses decide which background-task failures fail a test, and when they read them"
date: 2026-12-05
status: Draft
---

# Prior Art: Task Failure Surfacing in Async Test Harnesses

## The Problem

A test harness for an async framework has to decide which crashed background tasks fail a test, when it looks for them, and whose tasks they are. Get it wrong and a failing app passes green, or a test that correctly handled an exception fails anyway. Hassette PR #4636 hit all three: the test body's own `asyncio.wait_for` task (Python 3.11) was counted as an app failure, framework services' teardown failures during the final harness stop were never read, and a RUNTIME failure during app shutdown was never read. Each proposed fix added one more read at one more exit step.

## How We Do It Today

On PR #4636's branch (`1328-1329-1340`), production calls `Hassette.report_failure(source, exc, kind, label=...)` at about ten swallow sites: `TaskBucket._done`, bus and scheduler predicates, triggers, and the teardown steps. The harness's `RecordingHassette` collects the reports. `AppTestHarness` reads `RUNTIME` reports at exit, before teardown, and `TEARDOWN` reports after app shutdown, and every report fails the test. Task ownership comes from `make_task_factory`: a task created outside `TaskBucket.spawn()` goes into the global `Hassette.task_bucket`, whether the app, the framework or the test body created it. A probe showed that an app's raw `asyncio.create_task()` in `on_initialize` lands there too.

## Patterns Found

### P1. Loop exception handler = "unretrieved only" criterion
- **Used by**: Home Assistant core; anyio pytest plugin; AppDaemon (production, log only); stdlib `Future.__del__` as the source of the signal.
- **How it works**: install `loop.set_exception_handler` for the test; append `context["exception"]`; raise at a read point. A task counts only if nobody retrieved its exception (awaited it, called `.exception()`/`.result()`, or used `gather(return_exceptions=True)`) before it is garbage collected, or the stdlib reports it explicitly (Runner shutdown).
- **Strengths**: free answer to Q1 and Q3. A `wait_for` task whose exception the test body caught is already retrieved, so it is never reported; no origin tagging needed. Teardown that gathers with `return_exceptions=True` is automatically excluded.
- **Weaknesses**: timing-dependent (reported at `__del__`/GC, so a crash can surface after the read point or in the next test); a task nobody awaits and nobody drops stays silent until GC; swallowed-by-design failures are invisible; context may lack `"exception"` (HA wraps it in a synthetic Exception; anyio defers to the default handler for non-`Exception`). Doesn't catch tasks whose exception the app itself retrieved and logged.
- **Example**: HA `exc_handle` in https://github.com/home-assistant/core/blob/c59afd2716e0e0db8f0239afd2b58efa0409a811/packages/pytest-homeassistant/pytest_homeassistant/plugins.py (L738-815); anyio `_exception_handler` (L2345-2355 of `_backends/_asyncio.py`).
- **Read**: HA: the plugins.py path above (hass fixture, verify_cleanup). anyio: `src/anyio/_backends/_asyncio.py` @f94ec6b. stdlib: `asyncio/futures.py` `Future.__del__` and `asyncio/runners.py` `_cancel_all_tasks`. AppDaemon: `appdaemon/exceptions.py`, `__main__.py`.

### P2. One read at the very end, after framework shutdown, handler stays installed through teardown
- **Used by**: Home Assistant core; Textual `run_test`.
- **How it works**: HA collects throughout (handler installed before the test, never removed in the fixture), runs the test, unloads entries, `async_stop(force=True)`, and only then raises. Textual records the first crash through its own channel, shuts down, awaits the app task, then raises.
- **Strengths**: one exit step, nothing to add per phase; failures that occur during shutdown are included for free if they reach the channel; exits cannot be skipped by an earlier read.
- **Weaknesses**: later failures still reach the list only if they go through the channel (HA's own `gather(return_exceptions=True)` and `_LOGGER.exception` in `async_stop` swallow framework-shutdown failures on purpose, so those are logged, not failed); no phase attribution (a failure before the test body ended and one after look the same); only the first/one exception is raised (HA `raise ex` stops at the first, Textual keeps the first only).
- **Example**: HA plugins.py L795-815; Textual app.py L2205-2218.
- **Read**: HA plugins.py (hass fixture); HA core.py `async_stop`; Textual `src/textual/app.py` @5e5b7ef L3263-3283 and L2205-2218.

### P3. Per-phase drain windows
- **Used by**: anyio pytest plugin; pytest `unraisableexception`.
- **How it works**: a queue fed by a hook (loop handler or `sys.unraisablehook`) is drained after setup, after the call, after teardown (anyio: after each `run_until_complete` step; pytest: three `trylast` hooks). Each drain raises or warns for that phase.
- **Strengths**: failure attributed to the phase and the test it belongs to; a crash in setup fails at setup, not 30 seconds later; each window stays small.
- **Weaknesses**: needs one drain per exit step, which is exactly the "one more read at one more exit step" growth; the last window is easy to miss (anyio's `__exit__` doesn't drain, pytest compensates with a final GC + drain in `pytest_unconfigure`).
- **Example**: anyio `_asyncio.py` L2415-2476; pytest `unraisableexception.py` L173-190.
- **Read**: anyio `src/anyio/_backends/_asyncio.py` @f94ec6b; pytest `src/_pytest/unraisableexception.py` (main).

### P4. Lingering-task diff as a separate gate (any origin, any state)
- **Used by**: Home Assistant core (`verify_cleanup`); proposed in pytest-asyncio #1044.
- **How it works**: snapshot `asyncio.all_tasks()` before the test; after teardown, any new task still pending is a failure ("Lingering task after test") unless the test opts out via the `expected_lingering_tasks` fixture parametrization; the task is then cancelled and awaited so the next test starts clean. Origin is not distinguished.
- **Strengths**: catches leaks independent of whether anything crashed; opt-out is explicit and local.
- **Weaknesses**: detects "still running", not "crashed"; a crashed-but-retrieved task is not covered (that's P1); it is about leaks, so it doesn't answer Q1 on its own.
- **Example**: HA plugins.py L442-500.
- **Read**: HA plugins.py; pytest-asyncio issue #1044 (secondary: maintainer comment read via `gh api`).

### P5. Framework-owned failure channel; user-code tasks are out of scope
- **Used by**: Textual; Starlette `TestClient`; pytest-trio/Trio (structured concurrency).
- **How it works**: the harness watches the one task or pump the framework owns (Textual's `_handle_exception`, Starlette's `app_task`, Trio's nursery). Tasks the test creates are the test's own responsibility; there's no classification, because the unit being watched is defined by construction.
- **Strengths**: no origin question; deterministic (no GC dependence); easy to explain.
- **Weaknesses**: needs the framework to route everything through a channel; background tasks spawned outside it are invisible; Starlette/Textual don't catch arbitrary crashed tasks. Trio's plugin documents the remaining hole (yield inside a nursery fixture, plugin.py ~L70).
- **Example**: Starlette `testclient.py` L398-399 (`if exc_type is None and self.raise_server_exceptions and (exception := app_task.exception()): raise exception`).
- **Read**: Textual app.py; Starlette `starlette/testclient.py`; pytest-trio `pytest_trio/plugin.py`.

### P6. Per-test opt-out for tests that crash on purpose
- **Used by**: Home Assistant core (`IGNORE_UNCAUGHT_EXCEPTIONS` list keyed by (module, test); `no_fail_on_log_exception` marker; `expected_lingering_tasks`/`_timers`); Starlette (`raise_server_exceptions=False`).
- **How it works**: strict by default; a test that deliberately triggers a failure declares it. HA's list entries all carry a comment "This test explicitly throws an uncaught exception and should not be removed".
- **Strengths**: keeps the default honest; the exceptions are greppable and reviewable.
- **Weaknesses**: the HA list is by test name in a central file (drifts); entries accumulate.
- **Example**: HA `ignore_uncaught_exceptions.py`; `plugins.py` L197, L1115-1130.
- **Read**: HA `ignore_uncaught_exceptions.py` and plugins.py (opened).

### P7. Accepted limitation: background-task failures just log
- **Used by**: pytest-asyncio (open feature requests #205, #196, #1044; closed #32); pytest core (#14057, won't-fix); unittest `IsolatedAsyncioTestCase`; AppDaemon tests; NetDaemon unload path; pyscript (inherits HA); aiohttp's pytest plugin.
- **How it works**: the default asyncio loop handler writes `Task exception was never retrieved` via `logging`; pytest captures logs, so the test passes and the traceback is only visible under `-rA` or `log_cli`. Users who care write their own handler.
- **Strengths**: no false failures, no GC-timing flakes, no policy to maintain.
- **Weaknesses**: silent passes; reporters regularly call it "quite concerning". pytest maintainer position (#14057): "It is unreasonable to expect core pytest to handle all user errors".
- **Example**: https://github.com/pytest-dev/pytest/issues/14057 and https://github.com/pytest-dev/pytest-asyncio/issues/205
- **Read**: both issues opened with `gh api` (comments read). pytest-asyncio plugin.py grepped; unittest `async_case.py` grepped; AppDaemon `tests/conftest.py` read; NetDaemon `Application.cs` read; aiohttp/pytest-aiohttp grepped.

### P8. Teardown-time failures of framework services: log, bound with timeouts, continue
- **Used by**: Home Assistant core `async_stop`; NetDaemon `Application.UnloadContextAsync`; pytest-asyncio runner teardown (warns on `RuntimeError`; its message says "will become an error in future versions").
- **How it works**: shutdown is best-effort. Jobs run under `gather(return_exceptions=True)` or a try/except that logs, with a per-stage timeout; the process keeps going so one broken service can't prevent the rest from stopping. Because the exception is retrieved or logged, it never reaches the test-level collector.
- **Strengths**: shutdown always completes; tests aren't failed by incidental cleanup errors.
- **Weaknesses**: a service whose stop path is genuinely broken only shows up in logs. HA's mitigation is the separate `fail_on_log_exception` patch (turns `catch_log_exception`-wrapped callbacks into raises), which only covers code that goes through that wrapper.
- **Example**: HA `core.py` `async_stop` (the `Task %s error during final shutdown stage` branch).
- **Read**: HA `homeassistant/core.py` @c59afd2 L1191-1330; NetDaemon `Application.cs`; pytest-asyncio `plugin.py` L995-1040.

## Anti-Patterns

- **Reading only at one exit step and then adding another read each time a gap shows up**: anyio's runner `__exit__` does not drain, and a custom collector tends to end up with the same hole. pytest's answer is to put a final GC + drain in the outermost cleanup (`pytest_unconfigure`), not to chase each step.
- **Relying on `Task.__del__` for timing**: reports appear whenever GC runs, so a crash can be attributed to the next test or missed. pytest does a deliberate `gc.collect()` before its final drain (and 5 passes on PyPy) for this reason.
- **Treating any raised exception in a task as a failure regardless of retrieval** [no source found in any peer]. None of the peers read does this; all either use the unretrieved criterion (HA, anyio), watch one owned channel (Textual, Starlette, Trio), or accept log-only (pytest-asyncio, AppDaemon, NetDaemon).

## Emerging Trends

- pytest-asyncio maintainer indicates v1.4+ uses `asyncio.Runner` internally and that a warning for unfinished tasks at loop-scope end would be straightforward, promotable to an error by users (#1044, open as of 2026-07). No equivalent for crashed tasks yet (#205 still open).
- pytest has moved to per-phase queue draining with an explicit final sweep (#12958, #14263, #14441 in the changelog).

## Gaps

- **Q3 (origin tagging)**: no peer distinguishes the test body's tasks from framework/app tasks by origin. The unretrieved criterion makes the question moot for HA/anyio, and the owned-channel approach makes it moot for Textual/Starlette/Trio. I did not find any harness that installs a task factory to bucket tasks by origin `[no source found]`.
- **3.11 `wait_for` specifically**: not found in any peer's code or issues. The HA/anyio approach (unretrieved only) would not count it when the test awaits and handles the exception; this is inferred from `Future.__del__` semantics, not tested against a peer here. I did not run an experiment.
- **NetDaemon**: I found no test-harness fault collection; there may be one in a separate package I did not find. Not verified beyond the repo grep.
- **HA `exceptions` list semantics**: `raise ex` in the `for` loop raises only the first non-ignored exception; I did not check whether HA relies on later ones being logged by the original handler (it calls `orig_exception_handler` for every one, so they are logged).
- Blog sources in item 17 were not opened.

## Relevance to Us

- **Nobody counts every crashed task.** Hassette's `TaskBucket._done` seam counts a task even when an awaiter retrieved and handled its exception. No peer does this, and it is the direct cause of the 3.11 CI failure.
- **Nobody tags task origin.** No peer installs a task factory to tell the test's tasks from the app's. The "unretrieved only" rule (P1) makes the question unnecessary: a task the test awaited is never counted.
- **Read once, at the very end (P2).** HA and Textual keep their collector live through the framework's whole shutdown and read once. Hassette's kind-based windows (KI-003 and KI-004, plus the two PR #4636 threads) are the extra machinery peers don't carry.
- **Framework teardown failures mostly log (P8).** HA logs shutdown-job failures instead of failing the test. Counting framework services' teardown reports goes further than peers do.
- **The deeper fit question is production structure.** Trio and anyio give every task an owner (a nursery), so a failure always has a place to go. Hassette's ContextVar-inferred ownership and scattered swallow sites are why the harness has to reconstruct failures after the fact.

## Recommendation

For the rework issue:
- Base "does this fail the test" on unretrieved exceptions (a loop exception handler, P1), not on a done-callback over every task.
- Read once, after the harness's final stop, with the collector live throughout (P2). Run a deliberate `gc.collect()` before that read, as pytest does, because "unretrieved" is detected at garbage collection.
- Keep user-code failures that the framework swallows (handlers, jobs, predicates) on a channel the framework owns (P5). Those are never "unretrieved", because the framework catches them.
- Treat framework-service teardown failures the way HA does (P8): log them, unless there's a reason to go further.

Weigh explicit task ownership in production (nursery-style) as the structural fix, separately from the harness.

## Sources

## Sources Found

1. **Home Assistant core, pytest plugin** — https://github.com/home-assistant/core/blob/c59afd2716e0e0db8f0239afd2b58efa0409a811/packages/pytest-homeassistant/pytest_homeassistant/plugins.py (code). **Opened: yes** (lines 197, 350-366, 442-500, 738-815, 1115-1130) plus `ignore_uncaught_exceptions.py`.
   - Takeaway: `hass` fixture installs a loop exception handler (`exc_handle`) that appends `context["exception"]` to a list. After the test body yields, the fixture unloads config entries, runs `hass.async_stop(force=True)`, and only then re-raises the collected exceptions (first one raised; the rest are dropped by `raise`). One read, at the very end, after teardown. A per-test allowlist `IGNORE_UNCAUGHT_EXCEPTIONS` skips tests that throw on purpose. A separate autouse `verify_cleanup` fails on "Lingering task after test" (diff of `asyncio.all_tasks()` before/after, any origin) and lingering timers, unless `expected_lingering_tasks`/`_timers` is parametrized True. `fail_on_log_exception` monkeypatches `homeassistant.util.logging.log_exception` to re-raise.
   - Relevance: closest peer. Its failure criterion is "unretrieved exception that reached the loop handler", not "any crashed task".

2. **HA core `async_stop`** — https://github.com/home-assistant/core/blob/c59afd2716e0e0db8f0239afd2b58efa0409a811/homeassistant/core.py (lines ~1191-1330). **Opened: yes**.
   - Takeaway: shutdown jobs run under `asyncio.gather(*tasks, return_exceptions=True)`, which retrieves their exceptions, so they never reach the loop handler. Final-stage cancelled tasks are awaited with `except Exception: _LOGGER.exception("Task %s error during final shutdown stage")`. Timeouts in each stage log a warning and continue. So framework teardown failures are logged and swallowed, and the test passes. Only exceptions left unretrieved reach the harness.
   - Relevance: answers Q2 for framework-owned teardown: log, don't fail.

3. **HA core task tracking** — `homeassistant/core.py` lines 834-946, 1061-1100. **Opened: yes**.
   - Takeaway: `hass.async_create_task` / `async_create_background_task` put tasks in `_tasks` / `_background_tasks` sets, but tracking exists for `async_block_till_done`, not for failure reporting. No origin tagging for failure attribution.

4. **anyio pytest plugin runner** — https://github.com/agronholm/anyio/blob/f94ec6b176929a5b3e4e5cc85cc394e62ba5d700/src/anyio/_backends/_asyncio.py (lines 2300-2360, 2415-2480). **Opened: yes**.
   - Takeaway: `TestRunner.__enter__` sets a loop exception handler. It collects `context["exception"]` only if it is an `Exception` (BaseException/CancelledError go to the default handler), adds the handler's message as an exception note, and `_raise_async_exceptions()` drains and raises (a single exception, or a `BaseExceptionGroup`). It drains after every phase step: after fixture setup (`asend`), after fixture teardown (on `StopAsyncIteration`), after a function-fixture call, and after the test function. `__exit__` just calls `Runner.__exit__` and does NOT drain. By my reading of the code, anything reported while the runner closes (asyncio.Runner cancels remaining tasks and calls the handler for ones that raise) is collected after the last drain and never read. That last point is my inference from the code, not a documented statement.
   - Relevance: the clearest "windows per phase" implementation, and it has the same trailing-edge gap the harness is hitting.

5. **Textual `App.run_test` / `_handle_exception`** — https://github.com/Textualize/textual/blob/5e5b7ef58b8c5572c13a3ff9027d756623661495/src/textual/app.py (lines 3263-3283, 2205-2218). **Opened: yes**.
   - Takeaway: framework-owned message pumps route crashes to `App._handle_exception`, which records only the FIRST exception (`if self._exception is None`) and sets `_exception_event`. `run_test`'s `finally` does `await app._shutdown()`, `await app_task`, then `if self._exception: raise self._exception`. One read, after shutdown, so exceptions during shutdown that go through `_handle_exception` count. Arbitrary tasks the test or user code creates are not watched; Textual does not hook the loop handler for this. The `Pilot` also races `_exception_event.wait()` against its waits (pilot.py ~511), so a crash interrupts the test early.
   - Relevance: "framework owns the failure channel" pattern; test-body tasks are never counted because they never enter the channel.

6. **pytest `unraisableexception` plugin** — https://github.com/pytest-dev/pytest/blob/main/src/_pytest/unraisableexception.py (whole file) and changelog `doc/en/changelog.rst` (#12958 at ~1462, #14263 at ~707). **Opened: yes**.
   - Takeaway: installs `sys.unraisablehook` at configure time (as early as possible), queues each event, and drains in three windows: `pytest_runtest_setup`, `pytest_runtest_call`, `pytest_runtest_teardown` (all `trylast`), plus a final `gc.collect()` + drain in `pytest_unconfigure`. Each drain turns each event into a `PytestUnraisableExceptionWarning`; it only fails when warnings are errors (`-W error` or a matching `filterwarnings`). Default is a warning, not a failure. It does not cover asyncio: `Future.__del__` calls `loop.call_exception_handler`, not `sys.unraisablehook` (CPython `asyncio/futures.py` line 94-108, opened locally).
   - Relevance: the per-phase window model (setup/call/teardown) and a final GC sweep. Shows that "never retrieved" detection depends on GC timing.

7. **CPython `Future.__del__` and `asyncio.Runner` cancel-all** — local stdlib `asyncio/futures.py` 94-108, `asyncio/runners.py` 207-225. **Opened: yes**.
   - Takeaway: "never retrieved" is only reported from `__del__` (after the last reference is dropped; for cycles, whenever GC runs), so it is timing-dependent. `Runner.close()` cancels all tasks and for each that ended with an exception calls `call_exception_handler("unhandled exception during asyncio.run() shutdown")`. That is the only place the stdlib reports teardown-time task failures, again through the loop handler.

8. **`unittest.IsolatedAsyncioTestCase`** — local stdlib `unittest/async_case.py` (grep: no `exception_handler`, `all_tasks`; `_tearDownAsyncioRunner` just calls `runner.close()`). **Opened: yes**.
   - Takeaway: does not check unretrieved exceptions. Failures during runner close go to the default loop handler, which logs.

9. **pytest-asyncio** — https://github.com/pytest-dev/pytest-asyncio/blob/d693027b20e2c1967dbdb27fda58d4e4830baa8a/pytest_asyncio/plugin.py (grep: no exception handler, no `all_tasks`; runner fixture lines ~1000-1040 only warns on runner teardown errors). **Opened: yes**. Issues: https://github.com/pytest-dev/pytest-asyncio/issues/205 (open, "set a default loop exception_handler that warns"), https://github.com/pytest-dev/pytest-asyncio/issues/196 (open; maintainer/regular: "fixtures aren't really suited to failing tests"), https://github.com/pytest-dev/pytest-asyncio/issues/1044 (open; maintainer says warning on unfinished tasks at loop-scope end is "relatively straightforward", user can promote to error), https://github.com/pytest-dev/pytest-asyncio/issues/32 (closed 2016: background-task failure is only logged). **Opened issues: yes** (comments read via `gh api`).
   - Takeaway: does not fail tests on background-task exceptions. Open feature requests; no implementation.

10. **pytest core issue #14057** — https://github.com/pytest-dev/pytest/issues/14057. **Opened: yes**.
    - Takeaway: reporter: uncaught task exceptions "silently ignored" (they were only logged via asyncio's `logging.error`, which pytest captures). Maintainer (RonnyPfannschmidt): "It is unreasonable to expect core pytest to handle all user errors". Closed. A deliberate non-handling.

11. **Starlette `TestClient`** — https://github.com/encode/starlette/blob/main/starlette/testclient.py (lines ~392-420). **Opened: yes**.
    - Takeaway: structured, not collected. The app runs as one task in an anyio blocking portal; at request completion it reads `app_task.exception()` and raises it if `raise_server_exceptions=True` (default). A flag turns it off to test 500 responses. Only the app task is watched; nothing else.

12. **pytest-trio / Trio** — https://github.com/python-trio/pytest-trio/blob/main/pytest_trio/plugin.py (lines 70-80, 180-260, 336) and Trio `reference-core.rst` (`strict_exception_groups`, line ~877). **Opened: yes** (plugin; docs only grepped).
    - Takeaway: tests run inside a nursery fixture; a child crash cancels the scope and surfaces as the test's exception (an `ExceptionGroup`). There are no orphan tasks to classify, so no origin question arises. The plugin documents (comment at line ~70) the one hole: a nursery fixture that yields, where a crash while suspended is delivered late.

13. **AppDaemon** — https://github.com/AppDaemon/appdaemon `appdaemon/exceptions.py` (`exception_handler`, line 46) and `__main__.py` 435-465; `tests/conftest.py`, `docs/TESTING.rst`. **Opened: yes**.
    - Takeaway: production installs a loop handler that logs a formatted block ("Unhandled exception in <task name>"). The test fixtures (`ad`, `run_app_for_time`) do not install a collector; tests assert on `caplog`. Background failures do not fail tests.

14. **NetDaemon** — https://github.com/net-daemon/netdaemon `src/AppModel/NetDaemon.AppModel/Internal/Application.cs` (lines 62-90, 117-140). **Opened: yes**.
    - Takeaway: app load/unload failures are caught and logged ("Unloading the app failed"), and unload is capped at 3 seconds. Grep for `UnobservedTaskException` / `UnhandledException` across the repo found nothing. I found no test helper that collects faults and fails a test `[no source found]` for that. Treat as "not handled".

15. **pyscript** — https://github.com/custom-components/pyscript `tests/test_decorator_errors.py` etc. **Opened: yes** (grep).
    - Takeaway: tests use HA's `hass` fixture (so inherit source 1) and assert error text via `caplog`. No pyscript-specific collector (grep for `exception_handler`/`all_tasks` in tests and component: none).

16. **aiohttp / pytest-aiohttp** — `aiohttp/test_utils.py`, `pytest_aiohttp/plugin.py`. **Opened: yes** (grep: no loop exception handler installed; library code calls `loop.call_exception_handler` for leaked resources). Takeaway: no fault collection in the pytest plugin; it relies on pytest-asyncio's loop.

17. **Blog/reference pages** (not opened beyond search highlights, so not relied on): https://async-concurrency.com/resilience-cancellation-error-handling/testing-async-code/detecting-leaked-tasks-in-tests/, https://python-testing-debugging.com/systematic-debugging-performance-profiling/debugging-async-code-and-event-loops/diagnosing-task-was-destroyed-warnings/. **Opened: no.**
