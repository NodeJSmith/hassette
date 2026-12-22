---
topic: "Whether test harnesses run the production handler executor or a copy"
date: 2026-12-22
status: Draft
---

# Prior Art: Test Harness Execution Fidelity

Research for #4737. Failure collection and pre-start arrangement are covered by `design/research/2026-12-04-harness-failure-surfacing/research.md`, `design/research/2026-12-04-harness-lifecycle-arrangement/research.md` and `design/research/2026-12-05-task-failure-surfacing-in-test-harnesses/prior-art.md`, and aren't repeated.

Source read at these commits (short links below resolve against them):
HA `home-assistant/core@29300711`, AppDaemon `@c8229b46`, Dramatiq `@f9fa7da7`, Celery `@e24fb61d`, FastStream `ag2ai/faststream@9acfb76f`, Temporal `sdk-python@187d8402`, pyscript `@6e47b681`, NetDaemon `@1a84450e`, Node-RED `@3d7a7c4b`, node-test-helper `@88c6ee7c`, appdaemon-testing `@19a0cbaf`, Appdaemon-Test-Framework `@90515787`.

## The Problem

A harness that replaces the framework's executor with its own copy tests the copy. Every production change has to be made twice, and the behavior around a handler (error callbacks, timeouts, isolation) is where the two drift apart.

## How We Do It Today

`AppTestHarness` runs handlers and jobs through `harness_dispatch` (`src/hassette/testing/_harness_support.py`), which runs error handlers inline and applies no timeout. It starts the app itself and then calls `Integration._commit_declarations()`. The root around it is already production's, with doubles for the services that touch the outside.

A throwaway probe on 2026-12-22 switched both to production code. With the real `execute*` and `invoke_error_handler` methods, 2 of 1,300 harness tests failed. With the test app registered and started by `AppInstanceLifecycleMixin.initialize_instance`, 1 of 573 failed.

## Answers per project

"inf." = inferred from the code or CPython semantics, not run.

| Harness | Q1 real path or copy | Q2 drain covers error callbacks | Q3 startup path / setup failure | Q4 prod timeouts in tests | Q5 pytest.fail in a handler |
|---|---|---|---|---|---|
| HA `hass` | Real core; storage mocked | `async_block_till_done` waits every tracked task, not background tasks. HA has no per-handler user error callback | `async_setup_component` (prod); failure recorded, returns False | Yes, same code (setup 300 s) | Passes `except Exception`; reaches caller or loop handler, which the fixture re-raises (inf.) |
| AppDaemon repo fixtures | Real AppDaemon, real worker threads | No drain; tests sleep | `app_run_context` -> prod `start_app`; raises `InitializationFail` | No per-callback timeout found, only a duration warning | `wrap_sync` catches Exception only, so it would escape the worker thread (inf.) |
| appdaemon-testing | Copy: mocked `Hass` methods, callbacks inline | n/a | `app.initialize()` directly; raises raw | No | Propagates to test (inline call) |
| Appdaemon-Test-Framework | Copy: mock AppDaemon | n/a | `automation.initialize()` directly; raises raw | No | Propagates (inf.) |
| pyscript | Real (inside HA `hass`) | HA's, plus notify-queue handshakes | `async_setup_component` (prod) | n/a checked | `run_coro` catches Exception only (inf.: reaches HA loop handler) |
| NetDaemon | No user harness found; internal tests run the real host with a mocked HA runner | none | n/a for users | n/a | `SubscribeSafe` catches `Exception`; .NET assertion exceptions derive from it, so logged (inf.) |
| Node-RED helper | Real runtime; storage and plugins mocked | No drain; `done()` / spy events | prod `loadFlows`/`startFlows`; some node-creation errors only logged | n/a checked | Assertion swallowed by `_emitInput` catch; test times out (documented) |
| Dramatiq StubBroker + Worker | Real Worker and middleware; broker swapped | `worker.join()` waits callback actors; `broker.join(q)` re-raises only queue q's dead letters | n/a | Only if test calls `broker.emit_after("process_boot")` | Caught (`BaseException`), re-raised by `join` (run: yes) |
| Celery eager | Separate path (`apply`) | Errbacks skipped when propagate on | n/a | No | Propagates raw (tracer re-raises BaseException) |
| Celery `celery_worker` | Real worker, default solo pool, real or in-memory broker | No drain API; `result.get()` | real worker start | No (solo pool: `timeouts: ()`) | Converted to `WorkerLostError` (from code, not run) |
| FastStream TestBroker | Real subscriber pipeline; producer faked | Handler awaited inline by `publish` | real broker start with patched connect | Only `request()` uses `fail_after` | Propagates |
| Temporal ActivityEnvironment | Copy: calls the fn in an activity context | n/a | n/a | No (`start_to_close_timeout` is info only) | Propagates |
| Temporal WorkflowEnvironment + Worker | Real worker and server | server-driven | real | Yes (server) | Activity worker catches `BaseException` and records an activity failure |

## Patterns Found

### 1. Run the real runtime, swap only the I/O edge
- **Used by**: HA `hass`, pyscript (via HA), AppDaemon's own test fixtures, Node-RED test helper, Dramatiq StubBroker + Worker, Temporal test server + Worker, Celery `celery_worker`.
- **How it works**: the production dispatcher runs unchanged; storage, broker or network is replaced (HA `mock_storage`, Node-RED in-memory `storage` object, `StubBroker`).
- **Strengths**: exception handling, retries, callbacks and startup are the production code, so there is little to document as different.
- **Weaknesses**: production's exception isolation comes with it, so the harness needs its own way to surface failures (Dramatiq `join(fail_fast)`, HA loop-handler collector and `fail_on_log_exception`, nothing in Node-RED). Background machinery that production starts at process boot can be silently absent: Dramatiq time limits are not enforced unless the test emits `process_boot`. Probe run for this brief: a `time_limit=200` actor sleeping 1.5 s completed without it.
- **Example**: https://github.com/Bogdanp/dramatiq/blob/f9fa7da7/dramatiq/worker.py
- **Read**: HA core.py/setup.py/common.py; pyscript test_unique.py; AppDaemon tests/conftest.py; node-test-helper index.js; dramatiq worker.py, stub.py; temporal worker/_activity.py; celery contrib/testing/worker.py.

### 2. Real handler pipeline, but enter below the swallowing wrapper
- **Used by**: FastStream TestBroker.
- **How it works**: the fake producer calls `subscriber.process_message` (middlewares, parsing, ack, DI) directly. Production's `consume` wraps that call and discards `Exception`. So the test gets the raw exception from `await publish(...)`, with no drain.
- **Strengths**: one shared pipeline, failures surface at the triggering call.
- **Weaknesses**: whatever lives in the skipped layer is untested: the dispatcher (`max_workers` concurrency), the `running` check, `StopConsume`/`SystemExit` handling. A grep of test.md for differences or limitations found only the `with_real` paragraph.
- **Example**: https://github.com/ag2ai/faststream/blob/9acfb76f/faststream/kafka/testing.py
- **Read**: kafka/testing.py, _internal/testing/broker.py, subscriber/usecase.py.

### 3. A separate inline copy, with the gap accepted and stated
- **Used by**: Celery `task_always_eager`, appdaemon-testing, Appdaemon-Test-Framework, Temporal `ActivityEnvironment`.
- **How it works**: the handler is called directly in the test's thread/loop against mocks. No executor, no timeouts, no retries.
- **Strengths**: deterministic, raw tracebacks, `pytest.fail` behaves.
- **Weaknesses**: diverges exactly on the framework behaviour around the handler. Celery with propagate on raises before `handle_error_state`, so errbacks and `on_failure` never run; eager also stores no results by default. Celery documents that eager is "only testing an emulation" and steers unit tests to mocking instead.
- **Example**: https://github.com/celery/celery/blob/e24fb61d/docs/userguide/testing.rst
- **Read**: celery task.py, trace.py, testing.rst; appdaemon-testing pytest/__init__.py; automation_fixture.py; temporal testing/_activity.py. Of these, only Celery's docs state the difference; I saw no such statement in the other three (not searched exhaustively).

### 4. A small test-only shim in the real path, only to make test failures visible
- **Used by**: Temporal `WorkflowEnvironment`, HA pytest plugin.
- **How it works**: the production path is kept, with one hook added. Temporal installs `_AssertionErrorInterceptor`, because an ordinary exception in a workflow retries the workflow task forever; an `AssertionError` is converted to a non-retryable failure. HA's `fail_on_log_exception` monkeypatches the one `log_exception` function to re-raise.
- **Strengths**: narrow, explicit difference; everything else is production.
- **Weaknesses**: covers only what goes through the hook. Temporal's covers `AssertionError` only, so `pytest.fail` (`BaseException`) is not converted by it.
- **Example**: https://github.com/temporalio/sdk-python/blob/187d8402/temporalio/testing/_workflow.py
- **Read**: temporal _workflow.py L1152-1183; HA plugins.py `fail_on_log_exception`.

### 5. Accept the swallow and document a workaround
- **Used by**: Node-RED test helper (README + issue #45 open since 2020), Celery eager docs, Dramatiq (exceptions appear only at `join`, after retries).
- **How it works**: the harness does nothing; docs tell authors to try/catch and hand the error to `done()`, or to call `join`.
- **Strengths**: zero harness code.
- **Weaknesses**: a failed assertion shows up as a timeout with no cause.
- **Example**: https://github.com/node-red/node-red-node-test-helper/issues/45
- **Read**: README.md, issue comments; celery testing.rst; dramatiq guide.rst.

## Anti-Patterns

- A drain that waits for the work but only reports the original unit's failure: Dramatiq `broker.join(queue)` re-raises dead letters of that queue only, so a failing `on_failure` actor on another queue is waited for by `worker.join()` but never raised (from stub.py + callbacks.py, not run).
- A test mode that raises early and thereby skips the error callbacks (Celery eager propagate).

## Gaps

- HA and Node-RED run production code with storage mocked, but I saw no written list of differences for either harness `[no source found]`. Their docs sites were not searched exhaustively.
- HA, pyscript, Node-RED and AppDaemon Q5 answers were not executed. Only the two Dramatiq behaviours were run.
- FastStream issue search for documented TestBroker differences returned nothing (`gh search issues`, two queries).

## Relevance to Us

- Running production code and swapping the I/O edge is the majority pattern among harnesses that ship with their framework. Hassette's harness root already works this way except for execution and app start.
- Peers that do this need a separate way to surface failures. Hassette has one: `Hassette.report_failure` and `failure_sink`.
- `pytest.fail()` is the sharp edge. Production's executor catches `Exception` only, as most peers' do. Temporal and HA handle this kind of gap with one narrow test-only hook in the real path (pattern 4).
- Injecting a record sink into production isn't needed to follow the pattern. The harness's executor subclass already stubs the methods that write.

## Recommendation

Follow pattern 1, with a pattern 4 hook only where production would hide a test failure. Don't keep an inline copy: Celery documents its own as an emulation with many discrepancies.

## Sources

| URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/home-assistant/core/blob/29300711/homeassistant/core.py | code | yes | `async_block_till_done` loops over tracked tasks until none remain; event bus wraps job dispatch in `except Exception` | Q1, Q2, Q5 |
| https://github.com/home-assistant/core/blob/29300711/homeassistant/setup.py | code | yes | setup failures become `False` + log; 300 s setup timeout | Q3, Q4 |
| https://github.com/home-assistant/core/blob/29300711/packages/pytest-homeassistant/pytest_homeassistant/common.py and plugins.py | code | yes | real `HomeAssistant`, a few methods wrapped to tolerate Mocks; `mock_storage`; `fail_on_log_exception` turns logged callback errors into raises | Q1 |
| https://github.com/home-assistant/core/blob/29300711/homeassistant/util/logging.py | code | yes | `catch_log_exception` wrappers catch `Exception` only | Q5 |
| https://github.com/AppDaemon/appdaemon/blob/c8229b46/tests/conftest.py | code | yes | fixtures build and start the real `AppDaemon` | Q1 |
| .../appdaemon/app_management.py, threads.py, exceptions.py | code | yes | `start_app` raises `InitializationFail`; worker wraps callbacks in `wrap_sync` (`except Exception`) | Q3, Q5 |
| https://github.com/nickw444/appdaemon-testing/blob/19a0cbaf/appdaemon_testing/pytest/__init__.py, hass_driver.py | code | yes | mocks patched over `hass.Hass`; `initialize()` called inline | Q1, Q3 |
| https://github.com/HelloThisIsFlo/Appdaemon-Test-Framework/blob/90515787/appdaemontestframework/automation_fixture.py | code | yes | mock AppDaemon, inline `initialize()` | Q1, Q3 |
| https://github.com/Bogdanp/dramatiq/blob/f9fa7da7/dramatiq/worker.py, brokers/stub.py, middleware/time_limit.py, middleware/callbacks.py | code | yes | real Worker, `except BaseException`, `join(fail_fast=True)` re-raises; time limiter started in `after_process_boot` | all |
| https://github.com/Bogdanp/dramatiq/blob/f9fa7da7/docs/source/guide.rst | docs | yes (excerpts) | stub-broker fixture calls `emit_after("process_boot")`; exceptions surface only after retries are exhausted | documented difference |
| https://github.com/celery/celery/blob/e24fb61d/celery/app/task.py, app/trace.py, concurrency/base.py, concurrency/solo.py, contrib/testing/worker.py | code | yes | eager is a different path; solo pool enforces no timeouts | all |
| https://github.com/celery/celery/blob/e24fb61d/docs/userguide/testing.rst | docs | yes | eager mode "by definition not suitable for unit tests ... many discrepancies" | accepted difference |
| https://github.com/celery/celery/blob/e24fb61d/docs/userguide/workers.rst | docs | yes (Time Limits) | time limits: prefork/gevent only | Q4 |
| https://github.com/ag2ai/faststream/blob/9acfb76f/faststream/_internal/testing/broker.py, kafka/testing.py, _internal/endpoint/subscriber/usecase.py | code | yes | `FakeProducer.publish` awaits `handler.process_message`, skipping `consume`, which is where production swallows exceptions | pattern 2 |
| https://github.com/ag2ai/faststream/blob/9acfb76f/docs/docs/en/getting-started/subscription/test.md | docs | partly | `with_real=True` runs the same tests against a real broker | pattern 2 |
| https://github.com/temporalio/sdk-python/blob/187d8402/temporalio/testing/_activity.py, _workflow.py, worker/_activity.py | code | yes | test env adds an interceptor that turns workflow `AssertionError` into a non-retryable failure | pattern 4 |
| https://github.com/node-red/node-red/blob/3d7a7c4b/packages/node_modules/@node-red/runtime/lib/nodes/Node.js (`_emitInput`) | code | yes | handler exceptions caught, sent to `node.error` | Q5 |
| https://github.com/node-red/node-red-node-test-helper/blob/88c6ee7c/index.js, README.md | code/docs | yes | real runtime, mocked storage; README says Node-RED swallows exceptions | accepted limitation |
| https://github.com/node-red/node-red-node-test-helper/issues/45 | issue | yes (comments) | failed assertion reads as a timeout; still open, workaround is try/catch + `done(err)` | accepted limitation |
| https://github.com/net-daemon/netdaemon/blob/1a84450e/src/HassModel/NetDaemon.HassModel/ObservableExtensions.cs, src/Runtime/NetDaemon.Runtime.Tests/Integration/TestRuntime.cs | code | yes | handler wrappers catch and log | Q1, Q5 |
| https://github.com/custom-components/pyscript/blob/6e47b681/tests/test_unique.py, custom_components/pyscript/function.py | code | yes | tests set up through `async_setup_component` | Q1, Q3 |
| https://github.com/pytest-dev/pytest/issues/580 | issue | search highlight only | `Failed` was made a `BaseException` so `except Exception` cannot swallow it; a later comment notes asyncio handles only `Exception` | Q5 background |

Starlette was not reread; the existing briefs cover it. Exa was used for searches (no fallback).
