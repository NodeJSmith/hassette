# Design: Run production execution and app start in AppTestHarness

**Date:** 2026-12-22
**Status:** built
**Mode:** sketch
**Issues:** #4737
**Prior art:** design/research/2026-12-22-harness-execution-fidelity/prior-art.md

## Summary

`AppTestHarness` runs two hand-written copies of production code. `harness_dispatch` (`src/hassette/testing/_harness_support.py`) replaces handler and job execution, and `AppTestHarness._setup` (`src/hassette/testing/app_harness.py`) starts the app itself and then calls the private `Integration._commit_declarations()`. The copies run error handlers inline, apply no handler timeout, skip the owner-stopped check and never run a `where=` predicate's error handler. Tests check the copies, so they can pass on behavior users never get.

This change deletes both copies and runs production's code. The harness root (`HarnessHassette`) is already production's tree with doubles for the services that touch the outside, so most of the work is removal, with one small production edit (D2).

Where things live:

- **Execution:** `HarnessCommandExecutor` in `src/hassette/testing/_harness_resources.py`. It also holds the error-handler tasks it tracks (D2) and the hook that reports non-`Exception` failures (D3). `harness_dispatch`, `ReportFailureFn` and `HarnessCommandExecutor.dispatch` are deleted.
- **Production edit:** `spawn_error_handler` moves onto `CommandExecutor` in `src/hassette/core/command_executor.py`. Its callers there, in `src/hassette/core/bus_service.py` and in `src/hassette/core/scheduler_dispatch.py` change with it.
- **App start and stop:** production's `AppInstanceLifecycleMixin` (`src/hassette/core/app_lifecycle_instances.py`), reached through the root's `AppHandler`. `AppTestHarness` registers the app and calls the start; the root's shutdown does the stop.
- **Waiting at entry:** `AppTestHarness._setup` (`src/hassette/testing/app_harness.py`).
- **Waiting for error handlers:** `drain_task_bucket` (`src/hassette/testing/_simulation.py`) and `HassetteHarness.wait_for_scheduler_settled` (`src/hassette/testing/_harness.py`).
- **The remaining differences from production:** one section in `docs/pages/testing/harness.md` for app authors. `HarnessCommandExecutor`'s docstring points to it. The same page's "Draining Manually" and "Failures at Exit" sections, and the `advance_time` and `drain_task_bucket` docstrings, also describe behavior this changes.

**Out of scope:** staged start (#1330), the drain's public contract (#1346), debounce and duration-hold ownership (#4736). `make_app` doesn't start apps or run handlers and doesn't change.

## Posture

- **Failure handling:** production's behavior, and a test failure is never hidden. `pytest.fail()` in a handler still fails the test. No retries or fallbacks.
- **Compatibility:** break freely (pre-1.0, no shims). Changes in what tests observe are described in the docs and in the PR's `BREAKING CHANGE:` footer, which release-please turns into the changelog entry; nobody edits `CHANGELOG.md` by hand.
- **Scope:** minimal. Delete the two copies and fix only what that breaks.
- **Rollout:** ships outright in one PR, no flag.
- **Hardening:** project defaults; no new metrics or settings.
- **Altitude:** `build`; one session builds it.

## Decisions

### D1: How does the harness get production execution without a database?

**Situation:** The harness has no database, so its executor must not write records. #4737 proposed splitting `CommandExecutor` in two and injecting a record sink. Since then #4897 made `HarnessCommandExecutor` a subclass of the real `CommandExecutor` whose writing methods (`enqueue_record`, the registration methods) are already stubbed. Only `execute`, `execute_handler`, `execute_job` and `invoke_error_handler` still run a copy or nothing. A probe that ran the real versions of those four kept 1,298 of 1,300 harness tests passing.

**Deciding factor:** the least new structure that makes the harness run production's code.

**Options:**
- **A:** Keep the subclass. The four execution methods run the real code and stay wrapped in mocks so hassette's own tests can still assert on calls. The writers stay stubbed.
- **B:** Inject a record sink into `CommandExecutor`; the harness passes an in-memory one.

| | A | B |
|---|---|---|
| Production code changed | None for the seam | Constructor, record path |
| Runs production execution | Yes | Yes |
| Existing tests asserting on `enqueue_record` / `invoke_error_handler` | One assertion changes | Rewritten against the sink |
| A new writer method added later | `HarnessCommandExecutor.__init__` raises until a synchronous one is classified | Could bypass the sink |
| What peers do | HA mocks storage methods on the real core | Dramatiq and Node-RED swap a whole broker or storage object |

**Recommendation:** A, because it needs no production change and the split it replaces already exists at `enqueue_record`.
**Pick B instead if** production needs a second record destination for its own reasons.
**Reversibility:** easy (test tooling only)
**Ratified:** Chose running the real execution methods in the existing subclass (A) over injecting a record sink, to get production execution with no production change, accepting that the harness executor keeps its mock wrappers.

### D2: Do `simulate_*` and `advance_time` wait for error handlers?

**Situation:** Production spawns a failed handler's `on_error` as its own task in the app's `Bus` or `Scheduler` bucket. The copy ran it inline, so `simulate_*` and `advance_time` waited for it. Production also stops an error handler after `lifecycle.error_handler_timeout_seconds` and reports that as the app's failure, so a test with a slower one now fails; the changelog and docs say so. With production execution they return first: in a probe, an error handler that awaits 50 ms had not finished when either call returned. A test that asserts on what `on_error` did would become flaky or fail. The drain can't wait for those buckets whole, because they also hold debounce and duration-hold timers (#4736).

**Deciding factor:** a test can assert on an error handler's effects right after the call that caused it, as today.

**Options:**
- **A:** Wait for error handlers specifically. `spawn_error_handler` becomes a `CommandExecutor` method (it already takes the executor as its first argument) that returns the task it spawned, or `None` when the owner has stopped. `HarnessCommandExecutor` overrides it to track each task until it finishes. That class's `__init__` puts a mock built from the base class's method in front of every public method, which would hide the override, so it builds each mock from the subclass's version instead. `drain_task_bucket` and `wait_for_scheduler_settled` wait for them. Both check for them again before returning, so events an error handler sends and tasks it starts with `self.task_bucket` are waited for too, and a `DrainTimeout` names the ones still running.
- **B:** Wait for error handlers by matching task names in the app's `Bus` and `Scheduler` buckets.
- **C:** Don't wait. Document that tests poll for an error handler's effects.

| | A | B | C |
|---|---|---|---|
| Existing user tests keep working | Yes | Yes | Slow error handlers break |
| Production change | One function becomes a method and returns its task | None | None |
| Breaks silently if someone renames a task | No | Yes | n/a |
| Covers `where=` predicate error handlers | Yes, same spawn | Yes, if named alike | No |
| What peers do | Dramatiq's `worker.join()` waits for callback actors | HA waits for every tracked task | Node-RED has no drain |

**Recommendation:** A, because it keeps today's guarantee without depending on task names.
**Pick B instead if** you want no production edit at all. **Pick C instead if** you'd rather settle all waiting in #1346.
**Reversibility:** easy
**Ratified:** Chose tracking the spawned error-handler tasks through an overridable executor method (A) over matching task names or not waiting, to keep today's guarantee that an error handler's effects are visible after the call, accepting that one production function becomes a method.

### D3: How does `pytest.fail()` inside a handler still fail the test?

**Situation:** `pytest.fail()` raises a `BaseException` that isn't an `Exception`. Production's executor absorbs only `Exception`, so this one escapes it. In `single`, `restart` and `queued` mode the escaped failure is still reported against the app when its task is collected. In `parallel` mode it reaches `BusService`'s own dispatch task and is reported as a framework failure, which the harness only logs. The test then passes. `test_pytest_fail_in_a_handler_fails_the_test_in_every_execution_mode[parallel]` catches this. `pytest.fail()` in an error handler also escapes, because `invoke_error_handler` absorbs only `Exception`. That task belongs to the app, so the failure is still reported against it, but only once the task is garbage-collected, and never if something still holds it.

**Deciding factor:** a failed test never passes, and production doesn't change for the test tools' sake.

**Options:**
- **A:** `HarnessCommandExecutor` wraps the real `execute` and `invoke_error_handler`: a `BaseException` that isn't an `Exception`, cancellation, `GeneratorExit`, `KeyboardInterrupt` or `SystemExit` is reported with the owner of the handler, job or error handler and goes no further. A test pins that `pytest.fail()` in a handler, a job and an error handler is among `app_failures()` when the drain returns.
- **B:** Production's executor absorbs and reports such exceptions itself, for everyone.
- **C:** Production reports a `parallel` run's escaped failure against the listener's or job's owner instead of the framework service.

| | A | B | C |
|---|---|---|---|
| A handler's failure fails the test in every mode | Yes | Yes | Yes |
| An error handler's `pytest.fail()` is reported | Before the drain returns | Before the drain returns, if its catch is widened as well | Only once its task is collected |
| Failure arrives before the drain returns | Yes | Yes | Only once the task is collected |
| Production behavior changes | No | Yes, for a case only test libraries hit | Yes, narrowly |
| Harness still differs from production | Yes, one documented hook | No | No |
| What peers do | Temporal and HA add one narrow test hook | Dramatiq and Temporal's activity worker catch `BaseException` | Unknown |

**Recommendation:** A, because in practice only test code raises these, so the special case belongs in the test tool. Wrapping both methods makes the report prompt and independent of garbage collection.
**Pick B instead if** you want an app's odd `BaseException` recorded in production too; today it leaves no execution record. **Pick C instead if** blaming the framework for an app's failure matters more to you than prompt reporting.
**Reversibility:** easy
**Ratified:** Chose one reporting hook around the real `execute` and `invoke_error_handler` in the harness executor (A) over changing production's catch or its parallel-mode ownership, to keep pytest.fail() failing the test in every mode, accepting one documented difference from production.

### D4: Which production step starts the test app?

**Situation:** Production starts an app in `AppInstanceLifecycleMixin.initialize_instance`: admission check, STARTING status, `initialize()` under the startup timeout, mark ready, commit declared entities, RUNNING status. A failure is reported and the app is shut down. The harness repeats two of those steps by hand, and the app is missing from the harness root's app registry.

**Deciding factor:** a change to production's start sequence reaches the harness with no harness edit.

**Options:**
- **A:** Register the app with the root's `AppRegistry` and run `initialize_instance` whole. If the registry entry ends FAILED, the harness raises the error it holds, unwrapped from `ResourceFailedError` so the test sees the app's original exception, with today's note.
- **B:** Extract the middle (initialize, mark ready, commit) into a production function that raises. Production and the harness both call it.
- **C:** Go through `AppHandler.start_app` from a manifest, as a configured app does.

| | A | B | C |
|---|---|---|---|
| Steps of `initialize_instance` the harness still skips | None | Admission, statuses, failure shutdown | None |
| Production change | None | A new function | A seam for `RecordingApi` and test config |
| Startup errors reach the test unwrapped | Yes | Yes | Yes |
| The app receives its own RUNNING event at startup | Yes, new for tests | No | Yes, new for tests |
| Works for #1330's staged start | Yes: build, arrange, then start | Yes | Harder: build and start are one call |
| What peers do | HA runs `async_setup_component` | None found | AppDaemon's own tests run `start_app` |

**Recommendation:** A, because it runs the whole sequence with no production change. Its caller `initialize_instances` also binds the app's name into the log context and reconciles stored registration rows; the harness goes on doing neither, and the docs section on differences says so. The visible cost: an app that listens with `on_app_running` or `on_app_state_changed` now gets its real RUNNING event, so a test that also calls `simulate_app_running()` sees two. One of 573 tests hit this.
**Pick B instead if** that extra event is unacceptable. **Pick C instead if** the harness should also test manifest and class loading.
**Reversibility:** easy
**Ratified:** Chose registering the app and running initialize_instance whole (A) over extracting a shared step or starting from a manifest, to make every change to production's start reach the harness, accepting that apps under test now receive their own RUNNING event.

### D5: Who stops the test app?

**Situation:** Today `AppTestHarness._safe_app_shutdown` calls `app.shutdown()`, logs anything it raises, and closes the app's store as a backstop. It runs before the root stops. Once the app is registered (D4 option A), the root's own shutdown reaches `AppLifecycleService.shutdown_all`, which stops every registered app the way production does at exit. The harness step would then stop the app a first time, outside production's path.

**Deciding factor:** one shutdown path, production's.

**Options:**
- **A:** Delete `_safe_app_shutdown`. The root's shutdown stops the app.
- **B:** Keep it and let the root's shutdown find the app already stopped.

| | A | B |
|---|---|---|
| Runs production's stop | Yes | Partly: statuses and deadlines see an app that is already down |
| Harness code | Removed | Kept |
| `on_shutdown` runs | Once | Once |
| The app receives its own STOPPING event at exit | Yes, new for tests | No, its listeners are already gone |
| Probe result (different test sets) | 87 of 88 `AppTestHarness` tests pass; the failure is D3's | 572 of 573 pass; the failure is D4's extra event |
| What peers do | Unknown | Unknown |

**Recommendation:** A, because registering the app makes the extra step redundant. The visible cost: an app that listens with `on_app_stopping` or `on_app_state_changed` now gets its own STOPPING event as the block exits. As in production, the app's shutdown starts without waiting for that handler, so it may finish, be cancelled or never start; if it runs and raises, the test fails at exit. The docs promise no more than that and point to `simulate_app_stopping()` for testing the handler. The changelog and docs cover this next to D4's RUNNING event. Tests pin that the app is stopped exactly once, through production's path. The store-close backstop goes with `_safe_app_shutdown`: `App._shutdown_children` and `App._force_terminal` (`src/hassette/app/app.py`) already force-close the store when a shutdown fails or is abandoned.
**Pick B instead if** D4 goes to option B, where the app isn't registered.
**Reversibility:** easy
**Ratified:** Chose letting the root's production shutdown stop the app (A) over keeping the harness's own step, to have one shutdown path, accepting a change slightly beyond the issue's start-only scope and, as in production, no guarantee that an `on_app_stopping` handler runs at exit.

### D6: How long may `on_initialize` hang before the test fails?

**Situation:** The harness gives up after `WAIT_FOR_READY_TIMEOUT_SECONDS` (5 seconds), the constant `docs/pages/testing/harness.md` names under "Testing Startup Failures". Production's `lifecycle.app_startup_timeout_seconds` defaults to 20, and `initialize_instance` applies it. In the probe a hung `on_initialize` took 20 seconds to fail.

**Deciding factor:** a hung test fails quickly.

**Recommendation:** Keep 5 seconds, by setting `app_startup_timeout_seconds` to that value in the config `start_harness` (`src/hassette/testing/app_harness.py`) builds. The field takes whole seconds, so the existing hang test, which shortens the constant to 0.2, needs another way to shorten the wait. Production's timeout code runs, with a shorter value. The failure stays a plain `TimeoutError`. Production raises it with no message, so the harness adds a note naming the app and the limit; pytest prints notes, and `match=` searches them.
**Pick production's 20 seconds instead if** users' apps legitimately take longer than 5 seconds to start in tests.
**Reversibility:** easy
**Ratified:** Chose 5 seconds, set through the harness's config, over production's 20, to make a hung test fail quickly, accepting that the value differs from production's default.

### D7: Does a handler that hits its timeout fail the test?

**Situation:** Handler and job timeouts now apply in tests. The default is 600 seconds, so in practice this affects only listeners and jobs with their own short `timeout=`. Production cancels the handler, logs a WARNING, runs `on_error` with a `TimeoutError`, and doesn't report a failure. A test whose handler is cut off therefore passes unless it asserts on the missing work.

**Deciding factor:** the harness fails a test for what production treats as a failure.

**Options:**
- **A:** Follow production. A timeout doesn't fail the test, and the docs say so.
- **B:** The harness also reports a timeout as an app failure, so the test fails at exit.

| | A | B |
|---|---|---|
| Matches production | Yes | No |
| A test of timeout behavior | Plain assertions | Needs `pytest.raises` around the block |
| An unexpected timeout is noticed | Only through assertions or the log | Always |
| Extra harness code | None | A second hook |
| What peers do | HA logs and continues on a setup timeout | Unknown for handlers |

**Recommendation:** A, because someone who sets a short `timeout=` expects it to fire sometimes, and production doesn't call it a failure.
**Pick B instead if** you think a timeout in a test is nearly always a bug.
**Reversibility:** easy
**Ratified:** Chose following production (A) over failing the test on a timeout, to fail tests only for what production treats as a failure, accepting that an unexpected timeout shows only in assertions or the log.

### D8: Does harness entry wait for the app's startup RUNNING event?

**Situation:** Under D4 an app gets its own RUNNING event at startup. Production only queues it: `set_app_status` sends the event and `initialize_instance` returns before any handler runs. An `on_app_running` or `on_app_state_changed` handler would then run at some point after `async with` hands over the harness, so an assertion, `api_recorder.reset()` or `set_state()` on the test's first line races it.

**Deciding factor:** the first line of a test sees the app in the same state every run.

**Options:**
- **A:** Switch D4 to its option B, so the app is never registered and never gets its own status events.
- **B:** After the start, `AppTestHarness` waits for bus dispatch and D2's tracked error handlers to go idle, for at most the drain's 2-second default (`DEFAULT_SIMULATE_TIMEOUT`), then logs a warning and continues. It doesn't wait for the app's own task bucket, because an app may start a task there that never ends.
- **C:** Don't wait. Document that such a test calls `await harness.drain_task_bucket()` right after entry.

| | A | B | C |
|---|---|---|---|
| Startup handler's effects visible at the test's first line | It never runs | Yes | Only after a manual drain |
| Runs production's whole start (D4) | No | Yes | Yes |
| Existing tests of these apps keep working | Yes | Mostly; they see one extra event | Racy until edited |
| App whose startup handler waits for a test event | Works | Works, after 2 s and a warning | Works |
| Added code | A new production function | One bounded wait | None |
| Ongoing cost | High | Low; instant when nothing is pending | One line in each affected test |
| What peers do | None found | None found | HA's `async_block_till_done` is a separate call the test makes |

**Recommendation:** B, because D4 introduces the race and one bounded wait removes it for every test. It departs from HA, where the test drains itself; a Hassette user would get an intermittent failure with nothing pointing at the missing drain.
**Pick A instead if** apps under test shouldn't receive their own status events at all. **Pick C instead if** harness entry should do only what production does, with all waiting settled in #1346.
**Reversibility:** easy
**Ratified:** Chose a bounded wait at entry (B) over not registering the app or leaving the drain to the test, to make the first line of a test deterministic, accepting one exception to the no-fallbacks stance: a wait that times out logs a warning and continues.

## Assumed

- The harness root runs a real `AppHandler`, `AppRegistry` and `AppLifecycleService`. Evidence: `HarnessHassette` in `src/hassette/testing/_harness_resources.py` has no double for them.
- Handler, job and error-handler failures already reach `AppTestScope.sink` through `Hassette.report_failure`. Evidence: `handle_failed_result` and `invoke_error_handler` in `src/hassette/core/command_executor.py`.
- When `on_initialize` fails, the app's own shutdown hooks are skipped, as in today's harness. When committing declared entities fails, production does run them, and so will the harness. Evidence: `initialize_instance` calls `skip_own_shutdown_hooks`; the probe's failing app ran `on_shutdown` zero times.
- `tests/integration/test_scheduler.py::test_job_without_predicate_executes_unconditionally` asserts that `enqueue_record` isn't called. Production records every job run, so the assertion changes to expect one success record. Evidence: the probe's failure output.
- An error handler can't hold `advance_time` open forever. Evidence: `lifecycle.error_handler_timeout_seconds` defaults to 5 (`src/hassette/config/models.py`) and `invoke_error_handler` applies it.
- Handler and job timeouts run on real time, not the harness clock, so `advance_time` never triggers one. Evidence: `track_execution` in `src/hassette/utils/execution.py` uses `asyncio.timeout`.
- `_commit_declarations` stays private and keeps its one production caller. Evidence: `src/hassette/core/app_lifecycle_instances.py`.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**

- The three execution overrides (`execute`, `invoke_error_handler`, `spawn_error_handler`) live in `HarnessExecution`, a base class of `HarnessCommandExecutor` in the same file: one class can't declare a name as both a method and the mock that replaces it, and pyright rejects it.
- `wait_for_scheduler_settled` re-checks error handlers and due jobs, but doesn't wait for the bus handlers of an event an error handler sends, or for tasks it starts. `drain_task_bucket` does. `advance_time` already leaves a job's bus handlers to the drain, and the drain's contract is #1346's.
- An app stopped while it is still starting leaves no error in the registry, so harness entry raises a `RuntimeError` with the start's recorded outcome instead of handing over an app that isn't running.
- The hang test shortens `AppLifecycleService.startup_timeout` directly, since the config field takes whole seconds.
- `test_predicate_receives_scheduled_job` gets the same assertion change as `test_job_without_predicate_executes_unconditionally`. The probe missed it because `test_run_job_calls_executor` left a fake `execute` on the shared harness, so which tests ran the real one depended on test order. That test no longer replaces `execute`.
- `docs/pages/testing/harness.md` and the `simulate_*` docstrings said a longer `timeout=` waits for a debounced handler. It never did (#4736), so they now say to poll for its effects.
- The same page said a framework service failure at entry raises `ResourceFailedError` or `TimeoutError`. Both cases raise `FatalError` (checked with a probe), so that section was corrected alongside the app-startup text.
- The method lists in `HarnessCommandExecutor` are two sets, `_REAL_METHODS` and `_STUBBED_METHODS`, covering async methods as well as sync ones, so an unclassified async method now raises too.
