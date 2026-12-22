# Unit-Test App Methods

`make_app` builds an app so a test can call one of its methods directly. It skips the app lifecycle: `on_initialize` never runs, no handler registers with the bus, and no job is scheduled. The app's `api`, `bus`, `scheduler`, `states` and `integration` are mocks, so the test controls what the app reads and checks what it called.

## Which Tool to Use

| You want to test | Use |
|---|---|
| Logic that needs no app at all | A plain function and a plain test |
| One app method: what it reads, what it calls | `make_app` |
| How the app reacts to events, jobs firing, time passing, startup | [`AppTestHarness`](harness.md) |

A method test with `make_app` is short and fails close to the bug. A harness test proves the wiring: that the handler is registered, that the job fires, that a state change reaches the method.

## A First Test

This test calls `lights_on` on the `MotionLights` app from [Write Your First Test](index.md) and checks that it turned the light on:

```python title="test_motion_lights.py"
--8<-- "pages/testing/snippets/make-app/make_app_quick_start.py"
```

`make_app` takes the same `config` as `AppTestHarness`: the keys you'd set in `hassette.toml`, including `instance_name`. A config that fails validation raises `AppConfigurationError`. Tests need pytest-asyncio with `asyncio_mode = "auto"`, as [Write Your First Test](index.md#install) sets up.

Because `app.api.turn_on` is a mock, `assert_awaited_once_with` checks the call the method made.

## What's Real and What's a Mock

| Attribute | In a `make_app` test |
|---|---|
| `app.api`, `app.bus`, `app.scheduler`, `app.integration` | Mocks shaped like the real classes, `.sync` and `api.helpers` included |
| `app.states` | A mock of `StateManager`; `app.states.light` and `app.states[MyState]` each return a mock domain |
| `app.store` | The real store, on disk in a temp directory, open for the block |
| `app.task_bucket` | Real: `spawn` and `run_in_thread` run their work |
| `app.logger` | The app's real logger; check its output with pytest's `caplog` |
| `app.now()` | A clock frozen at `start=` (default: when the block began), in `timezone=` (default: the system timezone); see [Set the Time](#set-the-time) |

The mocks are autospecced: each one has the real class's methods and signatures. A misspelled method raises `AttributeError`, and a call the real method would reject, such as `run_in` without `name=`, raises `TypeError`. Methods the app awaits are async mocks, so `await app.api.turn_on(...)` works and `assert_awaited_once_with` checks it. Registration methods such as `app.bus.on_state_change` and `app.scheduler.run_in` are plain calls, so check them with `assert_called_once_with`.

## Control What the App Reads

Set a mock's `return_value` before calling the method. A state read through `self.states` returns a typed state, built with the [factories](factories.md). The imports for these fragments are in the full test below.

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py:stub_state"
```

`app.states.light` returns the same mock every time, so the stub holds for the whole block. A domain Home Assistant doesn't have, such as `app.states.lamp`, raises `AttributeError`, as it does in production.

`app.states` is an instance of `StateManager` as far as `isinstance` goes. `MyState in app.states` is `False` and iterating it yields nothing until the test sets `app.states.__contains__.return_value` or `app.states.__iter__.return_value`.

The easiest stand-in for an entity from `api.get_entity` is an autospec of the entity class. Its service methods are async mocks:

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py:stub_entity"
```

The full test, with the app it exercises:

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py"
```

To replace a mock outright, assign your own: `app.bus = my_bus`. The app's methods use whatever the attribute holds. `monkeypatch.setattr(app, "bus", my_bus)` also catches a misspelled attribute name.

### Set the Time

`start=` sets the time `app.now()` returns. It takes an `Instant` or a `ZonedDateTime` from [`whenever`](https://whenever.readthedocs.io/en/latest/), the date/time library installed with Hassette. `timezone=` sets the zone the app runs in and takes an IANA name such as `"America/Chicago"`.

```python
--8<-- "pages/testing/snippets/make-app/make_app_set_time.py"
```

At 22:30 the method turns the light on; at 14:00 it makes no call.

Set `timezone=` whenever a test depends on local time, such as the `self.now().hour` check here. `app.now()` reports the time in that zone, not in the zone of the `start` value.

The clock stays frozen for the whole block. To test time passing, use `AppTestHarness` and [Time Control](time-control.md).

## The Store and Sync Apps

`store=` writes values into the app's store before the block runs, as on `AppTestHarness`. The store is real, so it saves and reads values the same way it does in production.

Apps that subclass `AppSync` write their hooks and methods as plain `def`s ([Synchronous Apps](../core-concepts/apps/index.md#synchronous-apps)). Production runs those methods off the event loop, and `self.store.sync` raises if called on it. Call them through `asyncio.to_thread` in the test:

```python
--8<-- "pages/testing/snippets/make-app/make_app_store.py"
```

The stored count starts at 4, so `count_visit` returns 5 and writes it back.

Pass `tmp_path=` to keep the app's data in a directory you own, for example to check what a second app instance reads from the first one's store.

## When the Block Exits

The app's tasks are cancelled and the store closes. If `make_app` created a temp directory, it's removed. A task the app spawned that raised fails the test, as under `AppTestHarness`. That holds only if nothing still references the task. If the block itself raised, the test sees that exception. Task failures are attached to it as notes.

A failed task that something still holds, such as `self._task = self.task_bucket.spawn(...)`, isn't reported. Await it in the test to see its failure. A task that catches `CancelledError` and keeps running outlives the block; a warning in the log names it.

!!! warning "Don't run the app's lifecycle"
    `start`, `shutdown` and `cleanup` act on the app's real framework children, which `make_app` builds but never starts, not on the mocks. To test `on_shutdown`, call it directly: `await app.on_shutdown()`. To test startup or shutdown behavior end to end, use [`AppTestHarness`](harness.md).

## Limits

- **One block at a time.** `hassette.utils.date_utils.now()` and the instance timezone read the newest open `make_app` or `AppTestHarness` block. In overlapping blocks, app code calling them in the older block sees the newer block's clock. `app.now()` always reads its own. Nest or overlap blocks only when no code under test reads the clock that way.
- **The mocks are shaped like the classes, not the instances.** `app.bus.logger`, `app.api.hassette` and other attributes set in `__init__` raise `AttributeError`. Assign a value first if the code under test reads one: `app.bus.logger = logging.getLogger("test")`.

## Type Checkers

`app.api` is typed as `Api`, so a type checker reports mock attributes such as `return_value` or `assert_awaited_once_with` as unknown. Either leave tests out of strict type checking, or mark those lines with `# pyright: ignore[reportAttributeAccessIssue]`.

## More Examples

Hassette's own tests use `make_app` on the apps in `examples/`. [`test_example_app_methods.py`](https://github.com/NodeJSmith/hassette/blob/main/tests/integration/test_example_app_methods.py) tests the motion lights app's handlers and checks the security monitor's log output with `caplog`.

## Next Steps

- [Test Harness Reference](harness.md): run the whole app against simulated events
- [Time Control](time-control.md): test jobs that fire later
- [Factories](factories.md): build state dicts, typed states and events
