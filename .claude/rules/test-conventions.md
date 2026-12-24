---
paths:
  - "tests/**"
  - "src/hassette/testing/**"
---

# Test Conventions

The one-hop pointer to the shared test factories and fixtures, loaded whenever you work under `tests/`. The full reference — mock-strategy rationale, scoping rules, factory signatures, mocking-at-boundaries rules — lives in `tests/TESTING.md`. Read that file for anything not covered here.

## Before writing a local factory (BLOCKING)

Before defining a local `make_*` or `build_*` function in a test file, check `tests/support/factories.py`, `tests/support/log_factories.py` and `tests/support/helpers.py` for an existing factory. Also check `tests/support/web_manifest_helpers.py`, `tests/support/web_job_helpers.py`, `tests/support/web_response_helpers.py`, and `tests/support/web_telemetry_helpers.py` for web-layer factories. A name match against the shared registry is treated as a duplicate even without an import — `tools/check_test_factories.py` (pre-commit hook) flags local `def make_*`/`def build_*` definitions that shadow a shared factory name, unless annotated `# factory-local: <reason>` for a genuinely different return type or purpose.

If a matching factory exists, import it instead of redefining it. If it doesn't exist and the same shape is needed in 3+ files, add it to `factories.py` (or the appropriate `web_*_helpers.py` submodule for web-layer models) rather than letting a fourth local copy accumulate.

To put an `AppRegistry` in a state, use `seed_running` / `seed_failed` from `tests/support/app_registry_helpers.py`; they write through `set_status`, the registry's only writer.

When checking whether a fixture or helper is unused, search `src/hassette/testing/` as well as `tests/` — it ships pytest fixtures that consume other fixtures.

## Choosing a mock strategy

Full decision table: `tests/TESTING.md` (Choosing a Mock Strategy, lines 27-37). Quick version:

- **Bus routing, scheduler firing, state propagation** — use `HassetteHarness`. Wires real components, catches integration bugs.
- **Unit test needing a hassette mock with real config validation** — use `make_mock_hassette()`. Sealed by default, no drift from real `HassetteConfig`.
- **HTTP endpoints, HTML responses, WebSocket frames** — use `create_hassette_stub()`. MagicMock stub, fast, no real services.

## Canonical factories and where they live

The authoritative registry is `SHARED_FACTORIES` in `tools/check_test_factories.py` — the pre-commit guard reads it, so a factory missing there is not protected against shadowing. The lists below are the commonly used subset.

`tests/support/factories.py` — registration dataclasses and command/job objects:

- `make_listener_registration(**kw)` — `ListenerRegistration`
- `make_job_registration(**kw)` — `ScheduledJobRegistration`
- `make_invoke_handler_cmd(**kw)` — `MagicMock(spec=InvokeHandler)`
- `make_scheduled_job(**kw)` — real `Job`, for unit/scheduler tests
- `make_mock_executor(run=None)` — `MagicMock` with `execute = AsyncMock()`; `run=` is awaited by each `execute` in place of the handler
- `make_mock_invoking_executor()` — `MagicMock` executor whose `execute` runs the command's handler for its event, untracked
- `make_mock_listener(**kw)` — `MagicMock` stand-in for a `Listener` (invoke wiring, identity fields, registration fields)
- `make_scheduler(**kw)` — real `Scheduler` via dynamic subclass, mocked service; params: `wire_removal`, `source_tier`, `app_key`
- `make_mock_event()` — `MagicMock(spec=Event)`
- `make_fake_api(states=())` — `FakeApi` on a mock hassette holding the given state dicts; its events reach no handler
- `make_hassette_event(topic=..., data=...)` — `Event` carrying a `HassettePayload`
- `make_hass_event(event_type=..., data=..., origin=...)` — `Event` carrying a `HassPayload` (Home Assistant origin)
- `make_mock_parent(**kw)` — `MagicMock` standing in for an owning App resource
- `make_change_set(**buckets)` — `ChangeSet` from plain iterables, every unlisted bucket defaulting to empty
- `make_bus_service_with_mock_executor(hassette, registration_id=...)` — `(BusService, executor mock)` wired to a stubbed task bucket
- `make_scheduler_service_with_mock_executor(hassette, registration_id=...)` — `(SchedulerService, executor mock)`, job queue stubbed too
- `make_execution_record(*, kind="handler", session_id=1, ...)` — `ExecutionRecord` for a handler or job execution
- `make_sync_executor(*, max_workers=2)` — standalone `SyncExecutor` for tests that need `run_in_thread`
- `make_query_service(hassette)` — `TelemetryQueryService` reading through a `hassette.database_service` the caller sets up
- `make_bare_app(*, cls=App, instance_name="kitchen", app_key="kitchen_lights", hassette=None, **kw)` — bare `App`/`AppSync` on an unsealed `make_mock_hassette()` (or the `hassette` passed in); extra kwargs pass through to the constructor. Not the public `hassette.testing.make_app`, which owns a started root and swaps in doubles
- `make_probe_app(schedule_fn, *, counter=False)` — throwaway `App` subclass for single-job "did it fire?" tests with `AppTestHarness`; `schedule_fn(app)` schedules against `app.task`, which records `fired` (or `fired_count`)
- `wire_dependent_resource(hassette, dependent_cls, *dep_classes)` — dependent `Resource`/`Service` plus its declared `depends_on` types instantiated into `hassette.children`

`tests/support/log_factories.py` — log records, entries, and capture handlers:

- `make_log_record_entry(**kw)` — `LogRecordEntry` (defined in `tests/support/log_factories.py`) with every required field defaulted (distinct from the web-layer `make_log_entry()`)
- `make_log_record(**kw)` — `logging.LogRecord` with keyword defaults (name, level, pathname, lineno, msg, args, exc_info)
- `build_log_entry(record)` — `LogRecordEntry` built from a `LogRecord` with correlation attrs and formatted traceback
- `make_recording_log_capture_handler()` — `RecordingLogCaptureHandler` for observing `LogCaptureHandler.emit()`

`hassette.testing` (public; defined in `src/hassette/testing/_factories.py`) — event/state builders:

- `create_state_change_event(**kw)`, `create_call_service_event(**kw)`
- `make_state_dict(**kw)`, `make_light_state_dict(**kw)`, `make_sensor_state_dict(**kw)`, `make_switch_state_dict(**kw)`
- `make_typed_state(state_class, state_dict)`

`tests/support/task_buckets.py` — TaskBucket arrangements:

- `make_closing_task_bucket()` — task_bucket stub whose `spawn()` closes coroutines instead of scheduling them (contrast `make_task_bucket()` in `helpers.py`, which spawns real tasks)
- `LATE_ARRIVAL_MESSAGE` — text of `TaskBucket.add()`'s WARNING for a task that lands in a bucket whose owner has stopped

`tests/support/helpers.py` — misc test helpers:

- `create_listener(**kw)`, `make_task_bucket()`, `make_stopped_task_bucket()` (a `make_task_bucket()` whose owner has stopped)
- `make_delivery(listener=None, event=None, *, is_synthetic=False)` — real `Delivery` of an event to a listener on its own topic
- `emit_change_and_wait_for_app_status(hassette, changed_paths, *app_keys, status=RUNNING, timeout=...)` —
  the hot-reload arrange-and-await sequence: wire status listeners, emit a synthetic file-change event,
  wait for every named app under one `APP_STATUS_WAIT_SECONDS` deadline. Write the config/app-file
  changes yourself first.
- `stub_connect_sequence(websocket_service)` — stub `task_bucket.spawn` and `subscribe_events` so the real connect sequence runs; returns the recorded coroutines for `run_connect_sequence()`
- `advance_clock(clock, seconds)` — move a `ManualClock` forward and wake what came due, without waiting for it to run
- `noop()` — sync no-op, default handler for `create_listener()` and scheduler job tests
- `async_noop()` — async no-op, call it to get a coroutine object (e.g. `bucket.spawn(async_noop())`)
- `last_json_record(stream)` — parse the last JSON log record written to a test log stream
- `first_json_record_containing(stream, text)` — parse the first JSON log record whose raw line contains `text`
- `prime_guard(guard, spawn, pending_done, *, invoke_queued=None, hang_guard_timeout=10.0)` — start one running invocation through an `ExecutionModeGuard`, optionally park a queued one behind it; returns `PrimedGuard(gate, running_task, queued_task)` with the deterministic waits already completed

`tests/support/registration_rows.py` — `listeners`/`scheduled_jobs` rows and write draining:

- `registration_ids_for(repo)`, `register_listener_row(repo, reg)`, `register_job_row(repo, reg)` — row ids as production allocates them
- `drain_db_writes(database_service)` — wait until every queued `hassette.db` write has run

`tests/support/sql.py` — sqlite access for migration, schema, and telemetry tests: opening a connection that closes itself, seeding rows that satisfy the schema, and reading back columns and row counts. Check it before writing raw setup SQL. For a fully migrated database file, `tests/unit/` tests take the `migrated_db_path` fixture (`tests/unit/conftest.py`).

`tests/support/scheduler_dispatch_helpers.py` — dispatch scheduled jobs by hand from `AppTestHarness` tests:

- `get_job_by_name(harness, name)`, `dispatch_at_fire_time(harness, job)`, `scheduler_service_for(harness)`
- `start_overrun(harness, name, started)` — first fire held open and running, next occurrence resolved; returns `(job, dispatch_task, next_job)`

`tests/support/web_manifest_helpers.py` — app manifest and snapshot models:

- `make_manifest(**kw)` — `AppManifestInfo`; `make_full_snapshot(manifests)` — `AppFullSnapshot`
- `make_manifest_db_row(app_key=..., **overrides)` — plain dict shaped like a row from `get_all_app_manifests()`/`get_app_manifest()` (10 fields), for mocking the telemetry query service in web-layer tests

`tests/support/web_job_helpers.py` — job/scheduler web-layer models:

- `make_job(**kw)` — `SimpleNamespace` job stub for serialization tests
- `make_real_job(**kw)` — real `Job` for web-layer behavior tests

`tests/support/web_response_helpers.py` — system/app status and config response models

`tests/support/web_telemetry_helpers.py` — telemetry/execution response models

See `tests/TESTING.md` (`make_*/create_*/build_*` naming convention) for how to tell `make_scheduled_job`, `make_real_job`, and `make_job` apart — they build different things despite the similar names.

## 10+ most-used test-helper symbols

Ranked by import count across `tests/`, with the shortest working import path. Tier 1 symbols
come from `hassette.testing` (public API); Tier 2 symbols come from `tests.support` (internal-only):

1. `make_mock_hassette` — `from tests.support.mock_hassette import make_mock_hassette`
2. `HassetteHarness` — `from hassette.testing import HassetteHarness`
3. `wait_for` — `from hassette.testing import wait_for`
4. `create_listener` — `from tests.support.helpers import create_listener`
5. `noop` — `from tests.support.helpers import noop`
6. `make_state_dict` — `from hassette.testing import make_state_dict`
7. `create_state_change_event` — `from hassette.testing import create_state_change_event`
8. `make_scheduled_job` — `from tests.support.factories import make_scheduled_job`
9. `TEST_TOKEN` — `from hassette.testing.config import TEST_TOKEN`
10. `AppTestHarness` — `from hassette.testing import AppTestHarness`
11. `make_mock_parent` — `from tests.support.factories import make_mock_parent`
12. `TEST_SOURCE_LOCATION` — `from hassette.testing.config import TEST_SOURCE_LOCATION`

## Directory-level rules

Several test directories have their own path-scoped rule listing that directory's fixtures and conventions (`.claude/rules/tests-*.md`). They load automatically alongside this one.
