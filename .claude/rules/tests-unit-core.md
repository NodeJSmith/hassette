---
paths:
  - "tests/unit/core/**"
---

# Tests: unit/core

Fixtures below are defined in family-scoped `_fixtures_*.py` modules in this directory
(`_fixtures_app_lifecycle.py`, `_fixtures_app_registry.py`, `_fixtures_command_executor.py`,
`_fixtures_bus_scheduler.py`, `_fixtures_blocking_io.py`,
`_fixtures_telemetry.py`, `_fixtures_websocket.py`) and re-exported from `conftest.py`. Import from
`.conftest`.

**Exception:** `_fixtures_database_service.py` is *not* re-exported from `conftest.py`. It defines
its own `mock_hassette` (database/lifecycle-config overrides for `DatabaseService` tests), which
would collide with the differently-configured `mock_hassette` `_fixtures_app_lifecycle.py` already
re-exports under the same name — merging both into `conftest.py`'s flat namespace would silently
shadow one or the other. `test_database_service.py`, `test_database_service_toctou_regression.py`,
`test_database_service_retention.py`, `test_database_heartbeat_progress.py`, and `test_database_storage_error_handlers.py` import `mock_hassette`/`service`/`initialized_service_with_worker` directly from
`._fixtures_database_service` instead.

`_fixtures_retention.py` (in-memory telemetry `db`, `mock_hassette_for_db`, `retention_service`,
`db_service_writer`, plus the `run_size_failsafe`, `count_rows`, `make_log_record_row` and
`insert_blocking_event` helpers) is likewise imported directly, by `test_log_records_retention.py`,
`test_retention_batch_failure.py`, `test_size_failsafe_write_progress.py`, and the
`test_size_failsafe_{priority,iteration_cap,failure_isolation}.py` files,
to keep its generic `db` fixture name out of the directory-wide namespace.

## Available fixtures (re-exported from this directory's conftest.py)

- `mock_hassette` — `make_mock_hassette()` wired for `AppLifecycleService` tests
- `mock_registry`, `mock_factory`, `mock_manifest`, `mock_app_instance` — mocked collaborators for lifecycle tests that assert which writes were made (`status_writes`/`failure_writes`); `mock_registry.set_status` is a `fake_set_status` mock that returns a change for every write, so tests asserting an emitted app-state event use `real_registry_service` instead
- `lifecycle_service` — `AppLifecycleService` built from the mocks above
- `real_registry_service` — `AppLifecycleService` over a real `AppRegistry` (mocked hassette and factory), for tests of registry state such as stop ordering and needs-restart records, and of emitted app-state events (seed state with `seed_running`/`seed_failed`, or `registry.set_status`); the registry decides which writes emit
- `telemetry_db`, `telemetry_repo`, `telemetry_session_id` — SQLite-backed telemetry test chain
- `websocket_service` — `WebsocketService` on a mocked hassette stub

## Shared helpers and constants (module-level, not fixtures)

- `assert_load_completed_count(event_capture, expected)` — assert how many `APP_LOAD_COMPLETED` broadcasts fired (the signal a connected dashboard refetches on)
- `assert_acquires_app_key_lock_once(lifecycle_service, app_key, operation)` — await `operation()` and assert it took the per-app-key lock exactly once and released it; the internal `asyncio.wait_for` turns a non-reentrant-lock deadlock into a test failure instead of a hung run
- `stub_detected_changes(lifecycle_service, changes)` — make `detect_changes` report `changes` and stub `apply_changes`, for tests of `handle_change_event`'s own apply/defer/broadcast decisions
- `set_registry_apps(registry, apps)` — configures a `mock_registry`'s `__contains__`, `app_keys()`, `get_live_apps()`, and `get(app_key, instance_name=None)` from an `apps`-shaped dict (`dict[str, dict[str, App]]`, instances keyed by instance name); use instead of assigning `mock_registry.apps = ...` directly (that attribute no longer exists on the real `AppRegistry`)
- `fake_set_status(...)`, `last_written_status(registry, app_key, name)`, `status_writes(registry)`, `failure_writes(registry)` — the `mock_registry`'s `set_status` side effect, its `get_status` side effect (the last status written, NOT_STARTED before any), the `(instance_name, status)` pairs written through it, and its FAILED calls; assert on these, not on deleted registry methods
- `make_manifest_obj(app_key, **kw)` — `SimpleNamespace` AppManifest stand-in for `AppRegistry` tests; shared by the `test_app_registry*.py` files
- `make_app_instance(app_key, instance_name=None)` — `SimpleNamespace` App stand-in for `AppRegistry` tests; shared by the same files
- `stub_refused_attempts(websocket_service, *, failures)` — make `run_connection` raise `ConnectionRefusedError` `failures` times, then return so `serve()` ends; returns the `AsyncMock` (assert `await_count` for the attempt total)
- `run_cleanup(websocket_service)` — run `WebsocketService.cleanup()` with the parent `Service.cleanup` stubbed out; `cleanup_disconnected(websocket_service)` does the same after detaching `_ws`, `_session`, and `_recv_task`
- `HA_CONFIG` — a valid `get_config` reply with core state RUNNING; spread it and override `state` for gate tests
- `run_core_running_gate(websocket_service)` — run `wait_for_core_running()` against a sleep standing in for the recv task, cancelling and awaiting it afterwards
- `last_sent_msg_id(websocket_service)` — the `id` of the last frame sent through a `send_json` stubbed with `AsyncMock`; asserts it was awaited, so callers needn't narrow `await_args`
- `make_executor(**kw)` — real `CommandExecutor` with dependencies mocked out
- `init_executor(queue_max=10)` — real `CommandExecutor` set up for write-pipeline tests (bounded queue, capacity-warning config, real `ready_event`); shared by `test_command_executor_pipeline_queue.py`, `test_command_executor_pipeline_persist.py`, `test_command_executor_pipeline_serve.py`
- `make_invocation(**kw)` — `ExecutionRecord` for a handler execution, defaults tuned for the write-pipeline tests above
- `make_mock_cmd_listener(**kw)` — `MagicMock` Listener for `CommandExecutor` tests (side_effect, error_handler); its `invoker.task_bucket` is a `make_task_bucket()` that runs the error handlers spawned there
- `drain_spawned_tasks()` — await every other task on the loop, such as the error handlers a `make_executor()` test spawned in an owner's bucket
- `make_execute_job_cmd(**kw)` — `MagicMock` spec'd to `ExecuteJob` for executor tests
- `make_bus_service(**kw)`, `make_scheduler_service(**kw)` — service instances bypassing `Resource.__init__`
- `make_blocking_io_hassette(**kw)` — minimal mock Hassette for watchdog and monkeypatch guard tests
- `make_marker_executor(**kw)` — mock executor with `ExecutionMarker` on `current_execution`
- `assert_listener_count(db, listener_id, expected, message)` — assert the number of `listeners` rows with that id
- `fetch_listener_field(db, listener_id, field)` — read one column from a `listeners` row
- `assert_job_count(db, job_id, expected, message)` — assert the number of `scheduled_jobs` rows with that id
- `fetch_job_field(db, job_id, field)` — read one column from a `scheduled_jobs` row (handles reserved-word columns like `group` by quoting the column name)
- `insert_committed_execution(db, session_id, **kw)` — insert and commit an `executions` row (1ms, now)
- `ONCE_LISTENER_NAME` — listener name shared by the once=True tests in `test_telemetry_repository_reconcile.py` and `test_telemetry_repository_registration.py`

## Key conventions

- Service factories (`make_bus_service`, `make_scheduler_service`) bypass `__init__` via `__new__` — set every attribute the real `__init__` would set.
- `# dup-ignore-start: pytest test function signature` markers precede most test functions in this
  directory's `test_telemetry_repository_*.py`, `test_manifest_repository.py`,
  `test_app_lifecycle_service.py`, `test_app_lifecycle_service_coverage.py`, and
  `test_app_lifecycle_service_start_stop.py` files. Python has no way to share a function
  signature between separate test functions, so every test re-declares whichever fixtures it
  needs (`telemetry_repo`, `telemetry_db`, `telemetry_session_id`, `tmp_path`, etc.) even when an
  adjacent test declares the identical set — `tools/check_duplicate_code.py` would otherwise flag
  that repetition. The marker's inline reason stays a one-line pointer back to this note rather
  than repeating the full explanation at every site.
- Two additional `dup-ignore` reason categories appear in `test_app_lifecycle_service_coverage.py`:
  - `pyright null-narrowing guard` — the `pending = ...; assert pending is not None` two-line
    idiom that lets pyright narrow `| None` before subsequent attribute access. Only two copies
    exist (no third to extract into a helper).
  - `single-use manifest arrange block` — a short arrange sequence that builds mock manifests
    for one test. Only two copies exist, each in a different test class with different surrounding
    setup, so extraction would add indirection without reducing duplication below the checker's
    threshold.
