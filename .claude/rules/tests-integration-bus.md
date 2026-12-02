---
paths:
  - "tests/integration/bus/**"
---

# Tests: integration/bus

## Available fixtures (this directory's conftest.py)

- `bus_harness` — yields `(HassetteHarness, Hassette, Bus)` with bus + scheduler + state_proxy + state_registry wired, state proxy marked ready, and a stubbed API (`get_states_raw` returns `[]`)

## Shared helpers

- `from hassette.testing import HassetteHarness` — builder used directly by `bus_harness`; seed state via `harness.seed_state()`
- This directory's `helpers.py` also exposes `seed`, `fire`, `pump_event_loop`, `ENTITY`, and `EVENT_LOOP_YIELDS` — shared by `test_execution_modes.py` and `test_execution_modes_guards.py` for overlap-mode dispatch tests.
- `seed(harness, entity_id, state_value, *, attributes=None, last_changed=None)` — widened to accept optional `attributes`/`last_changed`, forwarded to `make_state_dict`. Used where a test only needs entity_id/state_value/attributes/last_changed instead of building a full state dict and calling `harness.seed_state()` directly.
- `make_collector(hassette)` — returns `(handler, received, fired)`: an async handler that appends every received `RawStateChangeEvent` to `received` and signals `fired` (an `asyncio.Event`) via `hassette.task_bucket.post_to_loop` each time it runs. Replaces the repeated list+Event+handler+`wait_for` boilerplate. Only usable for `on_state_change`/`on_attribute_change` registrations — the handler is hard-typed to `RawStateChangeEvent`, so it does not fit `bus.on(topic=...)` registrations with other payload types or `on_error` callback patterns (confirmed by trial adoption during design; see `design/specs/097-dedupe-bus-test-scaffolding/design.md`). Currently adopted only in `test_bus_duration.py` and `test_bus_immediate.py`.
- `make_gated_handler()` — returns `(handler, record)` where `record` is a `GatedHandlerRecord` (`gate`, `started`, `cancelled`, `completed`). The handler increments `record.started` and blocks on `record.gate` until the test calls `record.gate.set()`; if cancelled while waiting it increments `record.cancelled` and re-raises, otherwise it increments `record.completed`. Covers the gated started-counter shape used by `mode="single"`/`"restart"`, `debounce`, `duration`-hold, and live-execution-count tests — simpler callers just never read `cancelled`/`completed`. Does not fit the concurrency-peak shape (see `make_gated_concurrency_handler` below). Adopted in `test_execution_modes.py` (`test_single_runs_once_and_suppresses_refire`, `test_restart_cancels_first_and_runs_second`, `test_debounce_with_single_composes`, `test_duration_hold_with_single_guards_at_expiry`) and `test_execution_modes_guards.py` (`test_live_execution_counts_snapshot_keyed_by_db_id`).
- `make_gated_concurrency_handler()` — returns `(handler, record)` where `record` is a `ConcurrencyRecord` (`gate`, `concurrent`, `peak`). The handler increments `record.concurrent`, updates `record.peak` to the new high-water mark, then awaits `record.gate` and decrements `record.concurrent` in a `finally` block. Covers the live-count-with-peak shape used by `mode="parallel"` and framework-tier concurrent-dispatch tests — a structurally different bookkeeping pattern than `make_gated_handler`'s monotonic started counter, so it's a sibling factory rather than a branch inside one parameterized builder. Adopted in `test_execution_modes.py` (`test_parallel_runs_concurrently`, `test_framework_tier_listener_processes_concurrent_events`).
- `send_live_event_and_wait_drain(hassette, bus, entity_id, old_value, new_value)` — sends a state-change event and waits for `bus.task_bucket` to drain (`wait_for(lambda: len(bus.task_bucket) == 0, ...)`), for `once=True` tests proving a second live event doesn't re-fire an already-consumed listener. Unlike `send_state_change`, it waits on task_bucket draining rather than `bus_service.await_dispatch_idle()` — the two aren't interchangeable. Adopted in `test_bus_immediate.py` and `test_bus_error_handler_combos.py`.
- `send_through_mock_executor(harness, topic, handled, *, burst=False, drain=None)` — the executor-dispatch scaffolding for `hassette_with_bus` tests. It resets `bus_service._executor.execute`. The fixture is module-scoped, so the mock carries calls across tests, which is why the reset must stay after listener registration and before sending. It then sends one `Event` on `topic` (or `BURST_PAYLOADS` back to back with `burst=True`), waits for the handler to set `handled`, waits on the named `drain` condition if given, and returns the `execute` mock. The three `ExecutorDrain` names (`"pending_tasks"`, `"bucket_empty"`, `"execute_called"`) aren't interchangeable, so each call site keeps the condition it was written against. Its sibling `last_invoke_handler(execute)` asserts `execute` was called and returns the last command, checked to be an `InvokeHandler`. Both are adopted by every executor-dispatch test in `test_bus.py`. The app-owned and internal debounce/throttle tests stay separate because only the app-owned ones assert `listener_id`.
- `mock_bus_executor(harness)` — returns `harness.bus_service._executor` typed as `MagicMock`, so tests can call mock methods (`reset_mock`, `call_args`, `assert_called`) on it without pyright errors. Use it instead of reaching into `_executor` directly.

## File-local helpers

These live at module scope in their own test file, not in `helpers.py` — a reader scanning `helpers.py` alone won't find them. Each collapses a setup pattern specific to that one file:

- `test_bus_error_handler_combos.py` — `make_error_collector_pair()`: builds the `(app_level, per_listener)` `_ErrorCollector()` pair used by the three tests proving a per-listener `on_error` handler takes precedence over an app-level one.

## Key conventions

- `bus_harness` starts and stops the harness itself (`await harness.start()` / `await harness.stop()`) — don't wrap it in another harness context manager.
- `DURATION = 0.2` (200ms) is the module's standard short wait for debounce/throttle timing assertions.
- Many registration "arrange" blocks (`bus.on_state_change(...)`/`bus.on_attribute_change(...)`) and "trigger, wait, assert one fire" tails in `test_bus_duration.py`, `test_bus_immediate.py`, and `test_bus_error_handler_combos.py` are wrapped in `# dup-ignore-start`/`# dup-ignore-end` markers rather than extracted into helpers — each test's specific entity/predicate/duration/once/on_error kwargs (and, for tail blocks, its fire-count assertion) are the actual point of that test, and a shared helper would need as many parameters as the registration call itself. See `design/specs/097-dedupe-bus-test-scaffolding/design.md` (FR#12) for the full accounting.
