# Unit-Test App Methods

`make_app` builds your app so a test can call one of its methods directly. It skips the app lifecycle: `on_initialize` never runs, no handler registers with the bus, and no job is scheduled. The app's `api`, `bus`, `scheduler`, `states` and `integration` are mocks, so the test controls what the app reads and checks what it called.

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

`app.api.turn_on` is a mock, so `assert_awaited_once_with` checks the call the method made.

## What's Real and What's a Mock

| Attribute | In a `make_app` test |
|---|---|
| `app.api`, `app.bus`, `app.scheduler`, `app.integration` | Mocks shaped like the real classes, `.sync` and `api.helpers` included |
| `app.states` | A mock; `app.states.light` and `app.states[MyState]` each return a mock domain |
| `app.store` | The real store, on disk in a temp directory, open for the block |
| `app.task_bucket` | Real: `spawn` and `run_in_thread` run their work |
| `app.logger` | The app's real logger; check its output with pytest's `caplog` |
| `app.now()` | A clock frozen at `start=` (default: when the block began), in `timezone=` (default: the system timezone) |

The mocks are autospecced: each one has the real class's methods and signatures. A misspelled method raises `AttributeError`, and a call the real method would reject raises `TypeError`, such as `run_in` without `name=`. Methods you `await` in production are async mocks, so `await app.bus.on_state_change(...)` works and `assert_awaited_once_with` checks it.

## Control What the App Reads

Set a mock's `return_value` before calling the method. A state read through `self.states` takes a typed state, built with the [factories](factories.md). The imports for these fragments are in the full test below.

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py:stub_state"
```

`app.states.light` returns the same mock every time, so the stub holds for the whole block. A domain Home Assistant doesn't have, such as `app.states.lamp`, raises `AttributeError`, as it does in production.

An entity from `api.get_entity` is easiest to replace with an autospec of the entity class. Its service methods are async mocks:

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py:stub_entity"
```

The full test, with the app it exercises:

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py"
```

To replace a mock outright, assign your own: `app.bus = my_bus`. The app's methods use whatever the attribute holds. `monkeypatch.setattr(app, "bus", my_bus)` also catches a misspelled attribute name.

## The Store and Sync Apps

`store=` writes values into the app's store before the block runs, as on `AppTestHarness`. The store is real, so it saves and reads values the same way it does in production.

This section applies to apps that subclass `AppSync`, which write their hooks and methods as plain `def`s ([Synchronous Apps](../core-concepts/apps/index.md#synchronous-apps)). Their sync methods run off the event loop in production, and `self.store.sync` raises if called on it. Call them through `asyncio.to_thread` in the test:

```python
--8<-- "pages/testing/snippets/make-app/make_app_store.py"
```

The stored count starts at 4, so `count_visit` returns 5 and writes it back.

Pass `tmp_path=` to keep the app's data in a directory you own, for example to check what a second app instance reads from the first one's store.

## When the Block Exits

The store closes, the app's tasks are cancelled, and a temp directory `make_app` created is removed. A task the app spawned that raised, and that nothing awaited, fails the test, as it does under `AppTestHarness`. If the block itself raised, that exception is the one the test sees.

!!! warning "Don't run the app's lifecycle"
    `start`, `shutdown` and `cleanup` act on the app's real framework children, which `make_app` builds but never starts, not on the mocks. To test `on_shutdown`, call it directly: `await app.on_shutdown()`. To test startup or shutdown behavior end to end, use [`AppTestHarness`](harness.md).

## Type Checkers

`app.api` is typed as `Api`, so a type checker reports mock attributes such as `return_value` or `assert_awaited_once_with` as unknown. Either leave tests out of strict type checking, or mark those lines with `# pyright: ignore[reportAttributeAccessIssue]`.

## More Examples

Hassette's own tests use `make_app` on the apps in `examples/`: [`test_example_app_methods.py`](https://github.com/NodeJSmith/hassette/blob/main/tests/integration/test_example_app_methods.py) tests the motion lights app's handlers and checks the security monitor's log output with `caplog`.

## Next Steps

- [Test Harness Reference](harness.md): run the whole app against simulated events
- [Time Control](time-control.md): test jobs that fire later
- [Factories](factories.md): build state dicts, typed states and events
