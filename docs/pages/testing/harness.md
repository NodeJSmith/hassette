# Test Harness Reference

`AppTestHarness` wires an [App][hassette.app.app.App] subclass into Hassette's test infrastructure without a live Home Assistant connection. It exposes the app's bus, scheduler, entity states, and a `FakeApi`: the app's own `self.api`, which records the app's writes and answers its reads from the entities' current states.

## Basic Pattern

A typical test creates a harness, seeds a state, simulates a change to it, and asserts on the API calls the app made:

```python
--8<-- "pages/testing/snippets/testing_quick_start.py"
```

The `async with` block initializes the app (running `on_initialize`), then tears it down on exit. `simulate_state_change` publishes an event through the bus and waits for all handlers to finish. `harness.api.assert_called` verifies the app called the expected service.

The `MotionLights` app used throughout this page declares `motion_entity` and `light_entity` as required config fields, so every example passes a `config` dict that sets both. Every example also sets `instance_name`, which each app instance needs (see [Instance Names](../core-concepts/apps/configuration.md#instance-names)). [Testing Configuration Errors](#testing-configuration-errors) shows what happens when it is missing.

The sections below cover each piece of this pattern in detail.

## Prerequisites

The harness is part of the `hassette` package and needs no separate install.
Tests also need pytest and pytest-asyncio: [Write Your First Test](index.md)
covers installing them and the `pyproject.toml` setup.

Every example on this page is an `async def` test, so pytest-asyncio must run
with `asyncio_mode = "auto"`. Without it, an async test with no
`@pytest.mark.asyncio` marker fails with
"async def functions are not natively supported". [Write Your First Test](index.md#install) shows the configuration.

## Seeding State

`set_state()` seeds one entity from a state string and attributes.
`set_states()` seeds complete states for several entities at once.

```python
--8<-- "pages/testing/snippets/testing_state_seeding.py"
```

Both `self.api` and `self.states` read a seeded state as soon as the call
returns. No bus events fire and no handlers run. The "Seed silently, then
simulate" warning in [Write Your First Test](index.md#write-the-test) compares
seeding with simulating a change.

`set_states()` takes a list of state dicts in Home Assistant's format.
[`make_state_dict` and its siblings](factories.md#state-factories) build them. A state
dict can say what `set_state()` can't: when the state last changed, or an
attribute that is itself called `entity_id`, as on a light group. Timestamps and
context in a state dict are kept. Missing timestamps come from the harness clock,
and a missing context is generated.

A state dict with an invalid entity ID, no state, or no attributes raises
`ValueError`, as does naming one entity twice. In that case, nothing in the list
is seeded.

A seed always wins over a change the app made earlier. The call first waits for
events already sent to reach `self.states`, though not for their handlers. If
one never gets there, the call raises `TimeoutError`.

An `AppSync` app reading states from its worker thread while the test calls
`set_states()` could see only part of the list. To avoid that, call it while no
handler or job is running.

### Seeding the App Store

The harness backs the app with a real [app store](../core-concepts/store/index.md) in its temporary directory. The `store=` argument writes values into it before the app starts, so `on_initialize` reads them:

```python
--8<-- "pages/testing/snippets/testing_store_seed.py"
```

Each value is written with the same `set` the app uses, under the app's default TTL, so it reads back as JSON, as it would in production. `harness.app.store` reads and writes the store during the test.

### Restoring Declared Entities

Hassette saves each switch, sensor and binary sensor an app declares with [`self.integration`](../core-concepts/apps/integration-entities.md). The next start restores their values and attributes. The `restored_entities=` argument says what the last run left, so a test can start an app with saved values:

```python
--8<-- "pages/testing/snippets/testing_restored_entities.py:restore"
```

The keys are the ones the app passes to `add_switch`, `add_sensor` and `add_binary_sensor`, not Home Assistant entity IDs. Here, `paused` reads as on as soon as `on_initialize` has called `add_switch`. An entity without a restored value starts at its default.

A value is any type a declared entity can hold: `bool`, `int`, `float`, `str`, `None`, or a `whenever` `Instant`, `ZonedDateTime`, `OffsetDateTime` or `Date`. An entity with attributes takes an `EntityState`, imported from `hassette.integration`:

```python
--8<-- "pages/testing/snippets/testing_restored_entities.py:attributes"
```

The harness handles a value that doesn't match the app's declarations as production does:

- **The app doesn't declare the key, or declares it as a button.** The value is ignored, with no error or warning. A misspelled key therefore leaves the entity at its default.
- **The declaration rejects the value**, such as a number on a sensor that is now an enum. The entity resets to its default, with a warning in the log.

A key that isn't a valid entity key, or a value no entity can hold, such as a list, raises `ValueError` when the harness is built.

The harness can't test an entity that keeps its key but changes platform, such as a sensor that becomes a binary sensor. Production stores each value under its key and platform, so that entity starts at its default. `restored_entities=` names only the key, so the harness restores the value to whichever platform the app declares now.

#### Checking what the next run restores

An entity's current state is what Hassette has saved for it, so `harness.integration_entities` shows what the next run would restore. To test a whole restart, pass one harness's states to a second one. Give both the same `tmp_path`, so the second also starts with what the app left in its [store](#seeding-the-app-store):

```python
--8<-- "pages/testing/snippets/testing_restored_entities.py:restart"
```

Two kinds of state need more care:

- **Unavailable entities.** Hassette saves no value for an entity marked with `set_unavailable()`, and doesn't save the mark. In `harness.integration_entities` the entity is unavailable, and in the second harness it starts as `unknown`, as after a real restart.
- **Values set in `on_shutdown`.** `harness.integration_entities` raises once the block begins to exit. Awaiting `harness.app.on_shutdown()` inside the block shows those values, but the hook runs again at exit.

## Arranging Before the App Starts

Entering the `async with` block starts the app, so `on_initialize` has already run when the test body begins. With `start_app=False`, entering builds the app without starting it. The test arranges what startup code reads, then calls `start_app()`:

```python
--8<-- "pages/testing/snippets/testing_prestart.py"
```

`start_app()` runs `on_initialize` and waits for the handlers that startup triggers, as entering the block does by default. State seeded before the call reaches `on_initialize` and an `on_app_running` handler, through both `self.states` and `self.api`.

These work before `start_app()`:

- `set_state()`, `set_states()` and `seed_helper()`.
- `advance_time()` and `set_time()`, to make a seeded state older than the app. See [Aging a State Before the App Starts](time-control.md#aging-a-state-before-the-app-starts).
- `harness.app`, `bus`, `scheduler`, `states` and `api`.

The `simulate_*` methods, `drain()` and `integration_entities` raise `RuntimeError` until the app has started, because the app has no handlers or declared entities yet. While `start_app()` is running, seeding and the clock are refused too, so a test can't send an event that `on_initialize` waits for. `harness.app.store` isn't open before the start either. The [`store=` argument](#seeding-the-app-store) seeds it, and [`restored_entities=`](#restoring-declared-entities) sets what declared entities start with.

A harness starts its app once. A second `start_app()` raises `RuntimeError`, as does calling it on a harness that started the app on entry.

!!! warning "A block that never starts the app fails"
    A block that ends cleanly without `start_app()` raises `RuntimeError`, so a test that forgot the call can't pass without running the app. When a fixture yields an unstarted harness, a test that skips or fails before starting it also reports this error at teardown. To test an app that isn't started, use [`make_app`](make-app.md).

### Stubbing an API Read

`FakeApi` raises `NotImplementedError` for reads it has no data for, such as `get_history()`. A mock assigned to that method on `harness.api` before the start answers `on_initialize`:

```python
--8<-- "pages/testing/snippets/testing_prestart_stub.py"
```

The mock also answers a sync app's `self.api.sync.get_history()`, which calls the async method. Other calls are recorded as usual.

## Sharing Setup Between Tests

Tests that need the same app, config and seeded states can share one pytest fixture:

```python
--8<-- "pages/testing/snippets/testing_harness_fixture.py"
```

Each test gets its own harness. A fixture used by one file belongs in that file. A fixture shared by several files belongs in `conftest.py`. Hassette ships no fixture that builds a harness, because the setup worth sharing is specific to each app.

A fixture suits setup that every test needs in the same form. Two cases call for something else:

- **The config differs between tests.** A context manager that takes the differing values keeps them visible in each test. [Give Each Test Its Own Config](make-app.md#give-each-test-its-own-config) shows one for `make_app`, and the same shape works around `AppTestHarness`.
- **The test expects the block to raise.** A fixture's block exits after the test has finished, so `pytest.raises` in the test can't catch an exception raised on exit. pytest reports a handler failure as a teardown error, and still marks the test itself as passed. In [Testing an expected failure](#testing-an-expected-failure), the `async with` block stays in the test.

## Simulating Events

Every `simulate_*` method sends an event through the bus and waits for all
triggered handlers to complete before returning. When a handler fails, the wait
includes its error handler.

!!! warning "Forgetting `await` fires nothing"
    Every `simulate_*` method is a coroutine. A call without `await` publishes
    no event — handlers never run, and a following `assert_called` fails even
    though the app code is correct. A `RuntimeWarning: coroutine ... was never
    awaited` in the pytest output is the tell (see
    [Async Basics](../migration/async-basics.md) for the underlying cause).

Each `simulate_*` method also returns the event it sent, typed to match:
`simulate_state_change()` returns a `RawStateChangeEvent`,
`simulate_call_service()` a `CallServiceEvent`, and so on. Convenience
methods like `simulate_hassette_service_ready()` return the event they
dispatched on your behalf. Existing tests that ignore the return value keep
working unchanged.

Most tests don't need the returned event. Assert on what the app did, such as
service calls via `harness.api` or state it stored. The event is useful when
you need to tie a result back to the exact event that caused it, for example
by matching its context ID.

`DoorHistory` keeps a list of door openings in `self.openings`. Its handler
stores the event's context ID, `event.payload.context.id`, with each one:

```python title="my_apps/door_history.py"
--8<-- "pages/testing/snippets/testing_door_history_app.py"
```

The test imports `DoorHistory` from `my_apps.door_history`. It compares the
stored context ID with the one on the returned event:

```python
--8<-- "pages/testing/snippets/testing_simulate_return_event.py"
```

### State Changes

`simulate_state_change()` changes an entity's state, publishes the
`state_changed` event, and drains all handlers. The old state is the one the
entity already has, so a test gives only the new value:

```python
--8<-- "pages/testing/snippets/testing_simulate_state_change.py"
```

Typed dependency injection via `D.StateNew[T]`
(`from hassette import D` — see
[Dependency Injection](../core-concepts/bus/dependency-injection.md)) delivers
the new state as a typed object:

```python
--8<-- "pages/testing/snippets/testing_di_state_change.py"
```

The other arguments cover changes that don't start from the seeded state:

| Argument | Omitted | Given |
|---|---|---|
| `old_value` | The entity's current value | Overrides it. `None` means the entity didn't exist. |
| `old_attrs` | The entity's current attributes | Overrides them |
| `new_attrs` | The entity's current attributes | Replaces them all |

`new_value=None` removes the entity. `last_changed` moves only when the value
does, as in Home Assistant.

Two mistakes raise `ValueError`, because the handler under test might not run and
nothing would say why:

- `old_value` is omitted and the entity doesn't exist. Seed it with
  `set_state()`, or pass `old_value=None` if the change creates it.
- `old_value` and `old_attrs` are omitted and the entity already has the new
  value and attributes. Home Assistant sends no event for that. Seed the state
  from before the change.

With `old_value` or `old_attrs` given, the event is always sent.

### Attribute Changes

`simulate_attribute_change()` changes one attribute while keeping the entity's
state value.

```python
--8<-- "pages/testing/snippets/testing_simulate_attribute_change.py"
```

The old attribute value comes from the entity, as in `simulate_state_change()`.
The call raises `ValueError` if the entity doesn't exist, doesn't have the
attribute, or already has the new value.

`old_value=` overrides the old value. Pass `old_value=None` for an attribute the
entity doesn't have yet. If the entity already has it, the old value becomes
`None`. `state=` overrides the entity's state value, before and after the change.
An entity that isn't seeded needs both.

`on_state_change()` takes a `changed=` parameter. Left unset, it acts as `True`: the
handler fires only when the entity's state value changes, so an
attribute-only update does not trigger it.
[Subscription Methods](../core-concepts/bus/methods.md#on_state_changeentity_id)
lists the full parameter set.

!!! warning "Attribute changes can fire state-change handlers"
    `on_state_change` handlers registered with `changed=False` fire on any
    `state_changed` event, including attribute-only changes. When an app
    registers such a handler, `simulate_attribute_change()` fires both it and
    any `on_attribute_change` handler for the same entity.

```python
--8<-- "pages/testing/snippets/testing_attribute_change_both_handlers.py"
```

### Service Calls

`simulate_call_service()` publishes a `call_service` event and drains all
handlers.

```python
--8<-- "pages/testing/snippets/testing_simulate_call_service.py"
```

`D.Domain` ([`hassette.event_handling.dependencies`](../core-concepts/bus/dependency-injection.md))
injects the service domain into handlers the same way `D.StateNew` works for
state changes:

```python
--8<-- "pages/testing/snippets/testing_di_call_service.py"
```

### Hassette Service Events

`simulate_hassette_service_status()` fires a Hassette-internal service
lifecycle event. Convenience wrappers cover the common cases:

| Method | Status | `ready` |
|---|---|---|
| `simulate_hassette_service_ready(resource_name)` | `RUNNING` | `True` |
| `simulate_hassette_service_started(resource_name)` | `RUNNING` | `False` |
| `simulate_hassette_service_failed(resource_name)` | `FAILED` | `False` |
| `simulate_hassette_service_crashed(resource_name)` | `CRASHED` | `False` |

```python
--8<-- "pages/testing/snippets/testing_simulate_service_failure.py"
```

`simulate_hassette_service_status()` accepts `previous_status`, `exception`,
and `role` for cases the convenience wrappers do not cover.

### Other Framework Events

The harness simulates every event type the bus can deliver, so handlers
registered for connection, app-lifecycle, and HA-lifecycle events are testable
without a live instance:

| Method | Fires the event for |
|---|---|
| `simulate_websocket_connected()` / `simulate_websocket_disconnected()` | `on_websocket_connected` / `on_websocket_disconnected` — reconnection logic |
| `simulate_app_state_changed(status, ...)` | `on_app_state_changed` — status changes of the app under test (`previous_status=`, `exception=`, and `needs_restart=` for a flagged `FAILED`) |
| `simulate_app_running()` / `simulate_app_stopping()` | `on_app_running` / `on_app_stopping` |
| `simulate_homeassistant_restart()` / `_start()` / `_stop()` | `on_homeassistant_restart` / `_start` / `_stop` |
| `simulate_component_loaded(component)` | `on_component_loaded` |
| `simulate_service_registered(domain, service)` | `on_service_registered` |
| `simulate_hassette_message(message, data)` | `on_hassette_message`. `data` is a mapping, and `None` sends `{}` as the action does |

All drain triggered handlers before returning, like the other `simulate_*`
methods.

The app under test also receives its own real status events, as in production.
Its `RUNNING` event fires during startup, by default before the `async with` body runs. To
seed what its handler reads, [start the app from the test](#arranging-before-the-app-starts).
A later `simulate_app_running()` then runs the handler a second time.

Its `STOPPING` event fires as the block exits. The app's shutdown doesn't wait
for that handler, which may finish, be cancelled, or never start. If it runs and
raises, the test fails at exit.

`simulate_app_stopping()` runs the handler to completion, so use it to test one.
The handler may then run a second time as the block exits.

### Declared Buttons, Switches and Sensors

`simulate_button_press(key)` and `simulate_switch_toggle(key, on)` press and
toggle the entities the app declared with
[`self.integration`](../core-concepts/apps/integration-entities.md), as
Home Assistant would. Both drain the handler before returning. The harness
commits the app's declarations as soon as it starts, so a test reads the
handles straight away.

The test below drives the `CatFeederApp` from
[Buttons, Switches and Sensors](../core-concepts/apps/integration-entities.md).
Its `add_*` calls declare the keys the test presses and toggles, and keep the
handles the test reads. `on_feed` and `on_paused` set those handles. These are
excerpts of the app's methods; the linked page shows the full class:

```python
--8<--
pages/core-concepts/apps/snippets/integration_entities.py:declare
pages/core-concepts/apps/snippets/integration_entities.py:press
pages/core-concepts/apps/snippets/integration_entities.py:toggle
--8<--
```

```python
--8<-- "pages/testing/snippets/testing_integration_entities.py"
```

A toggle changes the switch only if the handler calls `set()`, as in
production. Here `on_paused` calls `self.paused.set(on)`, so `is_on` reads
`True` after the toggle. `harness.integration_entities` lists every committed
declaration with its current state, in key order. To start the app with values
from an earlier run, see [Restoring Declared Entities](#restoring-declared-entities).

Pressing a key the app never declared, or pressing or toggling after the app
instance has stopped, raises `IntegrationCommandRejectedError`. Its `reason`
says which: `CommandDispatchResult.NOT_RUNNING` or `NOT_DECLARED`. Both
classes import from `hassette.integration`:

```python
--8<-- "pages/testing/snippets/testing_integration_rejected.py"
```

`set_unavailable()` belongs to the handle an `add_switch`, `add_sensor` or
`add_binary_sensor` call returns. The `SpeakerVolumeApp` in
[Unavailable Entities](../core-concepts/apps/integration-entities.md#unavailable-entities)
calls it from this app method when a poll fails:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:unavailable"
```

The test below patches `read_speaker_volume()` to raise `ConnectionError`,
then calls `poll()` directly:

```python
--8<-- "pages/testing/snippets/testing_integration_unavailable.py"
```

After the failed poll, `harness.app.volume.is_unavailable` reads `True`, and
so does `state.is_unavailable` on the entity's entry in
`harness.integration_entities`.

!!! warning "Toggling an unavailable switch passes in tests only"
    `simulate_switch_toggle` still toggles a switch marked unavailable, as
    Hassette's REST endpoint and `hassette-client` do, but Home Assistant skips
    commands to an unavailable entity. A test that brings a switch back by
    toggling it covers a path Home Assistant never takes. Test recovery through
    the app's next successful `set()` instead, such as the poll that finds the
    device answering again.

The harness keeps declarations and state in memory, and a write never fails
there. A failed database write, which fails the instance's start or raises from
`set()`, only happens under a real Hassette.

### Arbitrary Events

`simulate_event(event)` sends any Hassette event through the bus and drains
the handlers it triggers. It covers event shapes the dedicated helpers do not
build. Another app's status change is the common case, since
`simulate_app_state_changed()` always reports the app under test.

```python
--8<-- "pages/testing/snippets/testing_simulate_event.py"
```

`app_key` is the key under `[hassette.apps.<key>]` in `hassette.toml`. `instance_name` is the value set in that
instance's `config`.

`topic` takes a [`Topic`][hassette.types.enums.Topic] value from
`hassette.types`. The event and payload classes come from
[`hassette.events`][hassette.events].

Listeners match the event on its `topic` and payload, just as they match
events Hassette emits. The method returns the same event object and accepts
the same `timeout=` as the other `simulate_*` methods.

The dedicated helpers stay the better choice when one fits. They fill in
harness context, such as the entity's old state and the app's own key.
`simulate_event()` sends the event exactly as built. A `state_changed` event sent
this way changes the entity's state too, for `self.api` and `self.states`.

### Draining Manually

`drain(timeout=2.0)` waits for the app to go quiet without firing an event. It
returns once the bus dispatch queue is empty and the app's error handlers and
background tasks have finished. Those include a task a bus handler starts,
whether through its [task bucket](../core-concepts/apps/task-bucket.md) with
`self.task_bucket.spawn(...)` or plain `asyncio.create_task(...)`. A scheduled
job or its error handler needs `self.task_bucket.spawn(...)`, because the drain
doesn't see a task they start with `asyncio.create_task(...)`.

A job or handler that fired can leave a background task running.
[`advance_time()`](time-control.md) waits for the jobs and handlers themselves,
not for the tasks they leave behind. A `drain()` after it waits for those too,
with the one exception above.

```python
--8<-- "pages/testing/snippets/testing_drain.py"
```

Without the drain, the background task may still be running at the assertion.
`assert_called` can then fail, and `assert_not_called` can pass before the task
makes the call it should have caught. Nothing reports this at exit: the harness
cancels whatever is still running when the block ends.

`drain()` raises `DrainTimeout`, a subclass of `DrainFailure`
(`from hassette.testing import DrainTimeout, DrainFailure`). The drain only
waits: it never raises an app's failures (see [Failures at Exit](#failures-at-exit)). The `simulate_*` methods raise the same exceptions; see
[Timeouts](#timeouts).

No drain waits for a `debounce=` or `duration=` handler whose delay hasn't
passed. The harness clock is frozen, so waiting in real time never fires it
either. Move the clock past the delay with `advance_time()`; see
[Debounce, Duration and Throttle](time-control.md#debounce-duration-and-throttle).

A background task that never ends, such as a `while True` loop a handler starts,
makes every drain time out. Use `self.scheduler.run_every(...)` for recurring
work, or cancel the task before draining.

### Timeouts

All `simulate_*` methods default to a 2-second drain timeout. The `timeout=`
parameter overrides this per call.

```python
--8<-- "pages/testing/snippets/testing_simulate_timeout.py"
```

The drain mechanism waits until the bus dispatch queue, running error handlers
and the app's background tasks are all quiescent.

| Exception | Meaning |
|---|---|
| `DrainTimeout` | Handlers, error handlers or app tasks did not finish within the deadline. The message counts the pending handlers and names the error handlers and app tasks still running. |
| `DrainFailure` | Base class for drain failures |

[Concurrency](concurrency.md) covers task chain draining in
detail.

## Failures at Exit

The harness collects every failure the app's code causes, from startup until the app has stopped. That covers handlers, jobs, lifecycle hooks, error handlers, and tasks whose exception nobody retrieved, including tasks that fail during the app's stop. Failures from framework services are logged, never raised.

When the `async with` block exits cleanly, the harness raises the first collected failure as is and attaches each other failure to it as a note. A failure that isn't an `Exception`, such as the one `pytest.fail()` raises, is raised in preference. If the block body itself raised, that exception propagates, with the collected failures attached as notes. If the block body (or startup) raised and a harness teardown step also raises an `Exception`, that failure becomes one more note on your exception rather than replacing it. A cancellation or interrupt during teardown (`asyncio.CancelledError`, `KeyboardInterrupt`) propagates instead. After a clean exit, a teardown failure raises as itself, with the app's collected failures attached as notes.

```python
--8<-- "pages/testing/snippets/testing_failures_at_exit.py"
```

!!! warning "A task you still hold isn't raised at exit"
    A failed task that your app or test still references, such as `self._task = asyncio.create_task(...)`, isn't raised at exit. Python reports a task's exception only when the last reference to the task goes away. The harness keeps the app alive while it reads the failures, and the app keeps your task alive, so the task is never garbage-collected before the check. The same goes for a failed task caught in a reference cycle (for example, one whose exception's traceback holds a local variable that refers back to the task): only Python's cyclic garbage collector frees it, and the harness doesn't force a collection at exit, so avoid keeping a reference to the task in its own coroutine's locals. `asyncio.wait()` doesn't retrieve the exception either. `await` the task, or collect it with `asyncio.gather(..., return_exceptions=True)` and assert on the result. Either way the failure counts as handled, so the harness doesn't also raise it. [Task Failures](../core-concepts/apps/task-bucket.md#task-failures) has the rules for which failures count.

`simulate_*` calls don't raise a handler's failure. The failure surfaces when the block exits, so assertions after a `simulate_*` call still run.

### Timeouts and failures

Handler, job and error-handler timeouts apply in tests as they do in production:

- **A handler or job that exceeds its `timeout=`** is cancelled, and its error handler runs with a `TimeoutError`. Production doesn't treat a timeout as a failure, so the test doesn't fail. A sync handler's or job's thread can't be stopped, so its code keeps running. Assert on the work the handler should have done, or on what the error handler did.
- **An error handler that exceeds `lifecycle.error_handler_timeout_seconds`** is cancelled and reported as the app's failure, so the test fails. The limit in a test is the default, 5 seconds: the harness doesn't read your `hassette.toml`.

These timeouts run on real time. [`advance_time()`](time-control.md) moves the virtual clock and never triggers one. To reach the timeout quickly, give the handler or job a short `timeout=`, such as `0.05`, where the app registers it. The `timeout=` on a `simulate_*` call limits the drain instead.

### Testing an expected failure

To test a failure path on purpose, wrap the whole `async with` block in `pytest.raises`, as in the example above. `pytest.raises` matches only the first failure, and any later one is only a note on it, so a test that must not tolerate a second, unexpected failure checks `harness.app_failures()` after the block. It returns the collected app failures in arrival order and can still be read after the harness has exited:

```python
--8<-- "pages/testing/snippets/testing_expected_failure.py"
```

An exception that `start_app()` raises inside the block counts as handled, so the exit doesn't raise it again. See [Testing Startup Failures](#testing-startup-failures).

## Asserting API Calls

`harness.api` is the app's own `self.api`. It is a `FakeApi`, which runs the
same code as the real `Api`. It records each write the app makes instead of
sending it to Home Assistant. An assertion reads like the call it checks:

```python
--8<-- "pages/testing/snippets/testing_assert_turn_on_off.py"
```

These methods can be asserted on:

- `call_service`, `set_state`, `fire_event` and `delete_entity`.
- `turn_on`, `turn_off`, `toggle` and `notify`. Each finds the matching service
  calls, whether the app used the shortcut or `call_service`. `turn_on` means
  service `turn_on` in any domain.
- Helper writes, named after the [helper](../core-concepts/api/managing-helpers.md)'s
  domain: `create_input_boolean`, `update_counter`, `delete_timer` and so on.
  `helpers.increment`, `helpers.decrement` and `helpers.reset` are `call_service`
  calls with `domain="counter"`.

Any other service is asserted as `call_service`, for example
`assert_called("call_service", domain="cover", service="open_cover")`.

Reads such as `get_state` record nothing. Neither does `harness.set_state()`,
which seeds an entity; `self.api.set_state()` in the app is the write that
records `set_state`.

A misspelled method or an argument the method doesn't take raises `ValueError`. So
does a glob in `entity_id`, `device_id`, `area_id`, `floor_id` or `label_id`, such as
`entity_id="light.*"`. Otherwise `assert_not_called` would pass on a typo. List
the ids instead. `domain="light"` matches every call to a `light` service, but not a
light turned on with `domain="homeassistant"`.

Other values are compared literally, so a typo or a glob in `domain`, `service`,
`event_type` or a helper write's `helper_id` matches nothing. An unknown keyword on a
service call isn't caught either, because a service accepts any field.

### assert_called

`assert_called(method, **kwargs)` passes when at least one call has every given
argument. Arguments the assertion omits are ignored.

```python
--8<-- "pages/testing/snippets/testing_assert_called.py"
```

Ids match however the app passed them. `entity_id="light.kitchen"`,
`entity_id=["light.kitchen"]` and `target={"entity_id": "light.kitchen"}` are the
same assertion. `area_id=` and Home Assistant's other target keys work the same
way. Give one or the other: `target=` together with any target key as a keyword,
even one set to `None`, raises `ValueError`.

A list of ids means one call named all of them. That call may name others too.

An expected `None` for a target or a service field matches a call that passed
`None` or left it out, because Hassette never sends a service field set to `None`.

`unittest.mock.ANY` matches any value the call has. `entity_id=ANY` matches a call
that names at least one entity. `target=ANY` raises `ValueError`.

`assert_called_partial` is another name for `assert_called`, for when a test
should say that the match is partial.

### assert_called_exact

`assert_called_exact(method, **kwargs)` requires the same arguments and the same
set of ids, with nothing extra. Use it to prove the app forwarded no unexpected
arguments.

Some service call arguments can still be omitted. A missing `return_response`
counts as `False`. A missing `domain` for `turn_on`, `turn_off` and `toggle`
comes from the entity ID. A missing `wait_for_ack` takes the value of
`return_response`, because a call that asks for a response always waits.

Missing ids aren't filled in: without `entity_id`, only a call that names no
target matches. `entity_id=ANY` accepts any entity and still checks every other
argument.

### assert_not_called

`assert_not_called(method, **kwargs)` fails when a matching call exists. Without
arguments, any call to the method fails it.

```python
--8<-- "pages/testing/snippets/testing_assert_not_called.py"
```

Here a list of ids means none of these.
`assert_not_called("turn_on", entity_id=["light.a", "light.b"])` fails if the app
turned on either light, alone or with others.

### assert_call_count

`assert_call_count(method, count, **kwargs)` fails unless exactly `count` calls
match. Arguments match as they do in `assert_called`.

```python
--8<-- "pages/testing/snippets/testing_assert_call_count.py"
```

### get_calls

`get_calls(method)` returns the matching `ApiCall` records, for checks the
assertion methods don't cover. Without `method`, it returns every recorded call.

```python
--8<-- "pages/testing/snippets/testing_get_calls.py"
```

A record holds what the app asked Home Assistant to do, so the same request
always gives the same record. `method` is `"call_service"` for `turn_on`,
`turn_off`, `toggle` and `notify` too. `kwargs` holds:

| `method` | `kwargs` |
|---|---|
| `call_service` | `domain`, `service`, `target`, `return_response`, `wait_for_ack`, and each service field the app passed, such as `brightness` |
| `set_state` | `entity_id`, `state`, `attributes` (what the app passed, not the merged set) |
| `fire_event` | `event_type`, `event_data` |
| `delete_entity` | `entity_id` |
| `create_<domain>` | The params fields the app set |
| `update_<domain>` | `helper_id` and the params fields the app set |
| `delete_<domain>` | `helper_id` |

`target` maps each target key to a list, even for one entity:
`{"entity_id": ["light.kitchen"]}`. It is `None` when the call names no target.
`attributes` and `event_data` are `None` when left out or empty.

Arguments are copied when the app makes the call, so a dict or list the app
changes later leaves the record as it was. An argument that can't be copied, such
as a lock, makes the app's call raise `TypeError`. So does service or event data
that JSON can't encode, such as an `Instant` or a `set`, as it would in
production. A write is recorded even if it then fails.

### clear_calls

`clear_calls()` forgets the recorded calls, so one test can assert on two phases
separately:

```python
--8<-- "pages/testing/snippets/testing_clear_calls.py"
```

Everything the test arranged stays: entity states, helpers, `notify_services` and
[outcomes](#choosing-what-a-write-does). A list saved from `harness.api.calls`
before the clear keeps its calls. A test that needs fresh helpers too opens a new
`async with AppTestHarness(...)` block.

### Calls made at shutdown

`on_shutdown` runs as the block exits, and the harness is closed from then on. A `harness.api` saved to a variable inside the block stays readable, so the test asserts after the block:

```python
--8<-- "pages/testing/snippets/testing_shutdown_calls.py"
```

### Calls made through `self.api.sync`

A sync app's calls are recorded like any others:

```python
--8<-- "pages/testing/snippets/testing_sync_facade.py"
```

The test itself runs on the event loop, where `harness.api.sync` raises
`RuntimeError`, as it does in production. A test calls the async method instead,
or `await asyncio.to_thread(harness.api.sync.turn_on, "light.kitchen")`.
A direct call to an app method that uses `self.api.sync` needs `asyncio.to_thread`
too.

## What `self.api` Answers in a Test

| Call | Answer |
|---|---|
| State reads: `get_state`, `get_states`, `get_entity`, `get_attribute`, `entity_exists` and the rest | The entity's current state: what the test [seeded](#seeding-state), or what the last change left. An entity that doesn't exist raises `EntityNotFoundError`, gives `None` from an `_or_none` method, or `False` from `entity_exists`. |
| `self.api.helpers` | The stored helpers: those seeded with [`harness.seed_helper()`](../core-concepts/api/managing-helpers.md#testing), and those the app created. |
| `get_notify_services` | The names in `harness.api.notify_services`, empty by default. |
| `set_state` | [Changes the entity](#writes-the-app-makes), creating it if needed, and returns its merged state. |
| `delete_entity` | [Removes the entity](#writes-the-app-makes). An entity that doesn't exist raises `EntityNotFoundError`. |
| `call_service(..., return_response=True)` | The [service data the test supplied](#returning-service-data). Without any, it raises `NotImplementedError` and fails the test. |
| Everything else: history, logbook, calendars, camera images, templates, `get_config`, `get_services`, `get_panels` | Raises `NotImplementedError`, naming the request. [Stub the read](#stubbing-an-api-read). |

A service call changes no state: after the app's `turn_on`, the light still reads
as it did. To continue as if the light had come on, send the change with
`simulate_state_change()`.

Helpers are stored the way Home Assistant stores them. An update keeps omitted
fields, and a field passed as `None` goes back to Home Assistant's default (a
counter's `step` returns to `1`). An update that clears a required field, or
leaves an `input_datetime` with neither a date nor a time, raises
`CommandRejectedError(code="invalid_format")`. The harness doesn't run Home
Assistant's other checks. For example, it accepts an `input_number` whose `max` is
below its `min`, which Home Assistant rejects.

### Writes the app makes

`self.api.set_state()` and `self.api.delete_entity()` do what they do in
production. The entity's state changes, a `state_changed` event follows, and the
app's own handlers for that entity run:

```python
--8<-- "pages/testing/snippets/testing_app_write.py"
```

`simulate_*`, `start_app()` and `advance_time()` wait for those handlers. After
calling an app method directly, call `await harness.drain()`.

Timing matches production too:

- **`self.api` reads** show a write as soon as it returns.
- **`self.states`** shows it once the event arrives. A handler that writes a state
  shouldn't expect `self.states` to show it on the next line. A deleted entity
  leaves `self.states` as soon as `delete_entity()` returns.
- **A write that changes neither the value nor the attributes** sends no event,
  so no handler runs.

Each write is still recorded for `assert_called`, with the arguments the app
passed.

## Choosing What a Write Does

`harness.api.set_outcome(method, outcome, **kwargs)` makes matching writes fail,
return service data, or run a function. The calls are still recorded. Here the
speech call fails, and the app flashes a light instead:

```python
--8<-- "pages/testing/snippets/testing_set_outcome.py"
```

`method` takes the names the [assertions](#asserting-api-calls) take. The keyword
arguments narrow it the way they narrow `assert_called`, so
`set_outcome("turn_off", error, entity_id="light.porch")` leaves every other light
alone. An outcome set before `start_app()` reaches the app's startup code.

| Outcome | What a matching call does |
|---|---|
| An exception, or an exception class | Raises it. The write changes no state or helper. |
| A mapping (`call_service` only) | [Returns it as the `response`](#returning-service-data). |
| A function, plain or `async` | [Calls it](#running-code-when-a-call-is-made) with the recorded `ApiCall`. |
| `None` | Gives the normal answer. |
| A list of these | Uses one for each matching call in turn. |

A single outcome applies to every matching call. A list stops applying once it is
used up. When several outcomes match a call, the newest one wins, so a later
`None` cancels an earlier failure:

```python
--8<-- "pages/testing/snippets/testing_outcome_sequence.py:sequence"
```

A misspelled method, or an argument the method doesn't take, raises `ValueError`.
A misspelled value or service field matches no call, and nothing reports an
outcome that was never used. An assertion on the app's failure path proves it ran.

Reads aren't covered. A read is never recorded, so an `AsyncMock` on the method
[does the same job](#stubbing-an-api-read).

### Calls the app doesn't wait for

By default `call_service`, `turn_on`, `turn_off`, `toggle` and `notify` don't wait
for Home Assistant's reply. In production, such a call can't raise an error that
arrives with the reply.

The harness follows that rule for
[`CommandRejectedError`][hassette.exceptions.CommandRejectedError] and
[`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError]. When the app
passes neither `wait_for_ack=True` nor `return_response=True`, the call returns
normally. A warning in the log names the error. A test that expects the app's
`except` to run then fails, which means the app needs `wait_for_ack=True`.

Every other exception is raised, including
[`CommandNotSentError`][hassette.exceptions.CommandNotSentError].

### Returning service data

A mapping is the `response` of a call made with `return_response=True`:

```python
--8<-- "pages/testing/snippets/testing_service_data.py"
```

The app gets its own copy each time. The mapping can hold only values JSON can
carry, so dates go in as strings, the way Home Assistant sends them. A call that
doesn't ask for a response still returns `None`.

A call that asks for data the test didn't supply raises `NotImplementedError`.
The test fails when the block exits, even if the app catches that error. The same
happens when the newest matching outcome gives no data (`None`, or a function that
returns `None`), even if an older outcome supplied some. Entity
methods such as `TimerListEntity.create_timer()` always ask for a response. An app
that ignores it still needs an empty one:
`set_outcome("call_service", {}, service="create_timer")`.

### Running code when a call is made

A function receives the recorded [`ApiCall`][hassette.testing.ApiCall] and runs
before the app's call returns. It can raise, return a mapping for `call_service`,
or return `None` for the normal answer. `set_outcome` raises `TypeError` for a
function that can't take that one argument. The example saves what the app's
store held at that moment:

```python
--8<-- "pages/testing/snippets/testing_outcome_function.py"
```

!!! warning "What doesn't work inside the function"
    **Assertions.** A failed `assert` or other exception in the function goes to
    the app. The app's `except` can hide it, so the function saves values for
    later assertions.

    **`simulate_*` and `drain()`.** They wait for every running handler. When a
    handler made the call, it is itself waiting for the function, so the test ends
    in a `DrainTimeout`.
    `await harness.set_state(...)` changes what the app reads without running
    handlers. To run them, simulate the event after the app's call.

An `AsyncMock` works as the function when its `return_value` is `None` or a
mapping. Any other result, such as a bare `AsyncMock()`'s, raises `TypeError` and
fails the test at the block's exit.

### Simulating an unknown outcome

[`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError] and
[`ResponseLostError`][hassette.exceptions.ResponseLostError] mean that Home
Assistant may or may not have applied the command. Both are subclasses of
[`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError]; see
[Errors and unknown outcomes](../core-concepts/api/methods.md#errors-and-unknown-outcomes).

```python
--8<-- "pages/testing/snippets/testing_outcome_unknown.py"
```

`CommandNotSentError` simulates a call made while Home Assistant is unreachable.

### Mocking a write method

An `AsyncMock` assigned over a write method records nothing, and neither do the
methods that call it. With `call_service` mocked, the app's `turn_on` and `notify`
calls reach the mock too. `set_outcome` keeps them recorded.

The internal transport methods, such as `ws_send_json` and `rest_request`, are
unsupported in app code. A write sent through one directly is never recorded.

## Testing Configuration Errors

`AppConfigurationError` raises during `async with AppTestHarness(...)` entry
when the `config` dict fails validation. The `async with` body never runs.

A `config` that sets only `instance_name` omits both of `MotionLights`'s
required fields, `motion_entity` and `light_entity`, and fails validation. A `config` without `instance_name`
raises `AppConfigurationError` the same way:

```python
--8<-- "pages/testing/snippets/testing_app_configuration_error.py"
```

| Attribute | Type | Description |
|---|---|---|
| `app_cls` | `type[App]` | The `App` class whose config failed |
| `original_error` | `pydantic.ValidationError` | The underlying Pydantic error |

## Testing Startup Failures

When `on_initialize()` raises, entering the harness raises that same exception
right away, so `pytest.raises` matches the type your app raised. A note on the
exception names the app (`AppTestHarness: GarageDoor (app_key='garage_door', ...)
failed during startup`), and pytest prints it under the traceback. The harness
still tears down before the exception reaches your test.

An `on_initialize()` that never returns ends in a plain `TimeoutError` after
`WAIT_FOR_READY_TIMEOUT_SECONDS` (`hassette.testing.config`), with a note naming
the app and the limit. This is distinct from `DrainTimeout`, which surfaces only
from `simulate_*` methods and `drain()`.

```python
--8<-- "pages/testing/snippets/testing_startup_failure.py"
```

A test that [starts the app itself](#arranging-before-the-app-starts) gets the
exception from `start_app()` instead. `pytest.raises` then wraps only that call,
and the test can check what the app did before it failed:

```python
--8<-- "pages/testing/snippets/testing_prestart_failure.py"
```

The block's exit doesn't raise a failure that `start_app()` already raised. Any
other collected failure still raises. `harness.app_failures()` still lists every
failure. After a failed start, `harness.app`, `bus`, `scheduler`, `states` and
`api` still answer. Seeding, simulation and time control raise
`RuntimeError`, because the app has stopped.

A framework service that fails while the harness starts its components raises
[`FatalError`][hassette.exceptions.FatalError] from harness entry. The message
names the service. Your app's own failure raises as itself.

A required service whose `serve()` fails before the service is ready also ends in
`FatalError`, after `lifecycle.startup_timeout_seconds` (30 seconds by default).
That message doesn't carry the cause: look in the log for the service's `serve()`
failure.

## How the Harness Differs from Production

The harness starts, runs and stops an app with the same code Hassette runs in production. These differences remain:

- **Home Assistant and time.** The app's API calls run Hassette's own code, but a `FakeApi` answers them instead of Home Assistant. The clock moves only when the test moves it.
- **Startup limit.** `on_initialize()` gets `WAIT_FOR_READY_TIMEOUT_SECONDS` instead of `lifecycle.app_startup_timeout_seconds`, so a hung test fails quickly.
- **Startup handlers.** Entry or `start_app()` waits up to 2 seconds for the handlers that startup triggers, such as one for the app's own `RUNNING` event, so the next line of a test doesn't race them. A handler still running after that logs a warning, and the test continues. Later `simulate_*` calls and drains still wait for that handler, so they raise `DrainTimeout` if it never finishes.
- **`pytest.fail()`.** A handler, job or error handler that calls `pytest.fail()` fails the test. Production has no handling for such an exception, since only test code raises one.
- **Nothing is saved.** Execution records, listener and job rows, and declared entities stay out of the database. Rows left by an earlier run aren't cleaned up either. [`restored_entities=`](#restoring-declared-entities) supplies the entity values an earlier run would have saved.
- **Log context.** During `on_initialize()` and in tasks it starts, lines from loggers other than the app's own, such as a library's, don't carry the app's key and instance name. Assert on app context only in lines from `self.logger`.

## Harness Constructor and Properties

### Constructor

```python
--8<-- "pages/testing/snippets/testing_constructor.py"
```

| Parameter | Type | Description |
|---|---|---|
| `app_cls` | `type[App]` | The `App` subclass to test |
| `config` | `Mapping[str, Any]` | Config values validated against the app's [AppConfig][hassette.app.app_config.AppConfig]. Must set `instance_name`. |
| `tmp_path` | `Path \| None` | Directory for Hassette data. Auto-created and cleaned up if omitted. Two harnesses given the same directory share the app store, but not declared entities. `restored_entities` covers those. |
| `store` | `Mapping[str, Any] \| None` | Values written to the app's store before the app starts. See [Seeding the App Store](#seeding-the-app-store). |
| `restored_entities` | `Mapping[str, EntityValue \| ZonedDateTime \| OffsetDateTime \| EntityState] \| None` | What the last run left in the app's declared entities, by entity key. See [Restoring Declared Entities](#restoring-declared-entities). |
| `start_time` | `Instant \| ZonedDateTime \| None` | The virtual clock's starting time. Defaults to the current wall time, truncated to the second. See [Choosing the start time](time-control.md#choosing-the-start-time). |
| `timezone` | `str \| None` | IANA zone the app runs in (`HassetteConfig.timezone`). Defaults to the system timezone. |
| `start_app` | `bool` | Whether entering the block starts the app. Defaults to `True`. See [Arranging Before the App Starts](#arranging-before-the-app-starts). |

### One Block per Harness

A harness serves one `async with` block. Entering it a second time raises `RuntimeError`, whether the first block is open, has ended, or failed to start. Each test, or each phase of a test that restarts an app, builds a new harness.

Every property and method raises `RuntimeError` before the block is entered and from the moment it begins to exit. `harness.app_failures()` is the exception: it stays readable after the block.

### Properties

| Property | Type | Description |
|---|---|---|
| `harness.app` | `App` | The app instance. With `start_app=False`, `on_initialize` runs only at `start_app()` |
| `harness.bus` | [Bus][hassette.bus.bus.Bus] | Test bus owned by the app. `get_listeners()` returns [its listeners](listeners-jobs-logs.md#listeners) |
| `harness.scheduler` | [Scheduler][hassette.scheduler.scheduler.Scheduler] | Test scheduler owned by the app. `list_jobs()` returns [its jobs](listeners-jobs-logs.md#jobs) |
| `harness.api` | [FakeApi][hassette.testing.FakeApi] | The app's `self.api`: records its writes, answers its reads from the entities' current states |
| `harness.states` | [StateManager][hassette.state_manager.state_manager.StateManager] | State manager owned by the app |

## Migrating from Earlier Versions

`drain_task_bucket()` is now `drain()`. It takes the same `timeout=` and raises the same exceptions.

`DrainError` is gone. A drain no longer raises a handler's failure: the harness raises it when the block exits. `DrainTimeout` and `DrainFailure` are unchanged. A custom harness that used `install_exception_recorder()` sets `Hassette.failure_sink` instead (see [Writing a sink](../core-concepts/apps/task-bucket.md#writing-a-sink)).

`ApiCall.args` is gone. Read the same values from `ApiCall.kwargs`.

`harness.api_recorder` is now `harness.api`, and the records it holds changed. See [Test Recorder Is Now `harness.api`](../operating/upgrading.md#test-recorder-is-now-harnessapi).

## Next Steps

- [Check Listeners, Jobs and Logs](listeners-jobs-logs.md): check what the app
  registered and logged
- [Time Control](time-control.md): choose the start time and advance the clock
- [Concurrency & pytest-xdist](concurrency.md): parallel test execution and
  drain failure details
- [Factories](factories.md): build custom state dicts and event objects
