# Unit-Test App Methods

`make_app` builds an app so a test can call one of its methods directly. It skips the app lifecycle: `on_initialize` never runs on its own, no handler registers with the bus, and no job is scheduled. The app's `api`, `bus`, `scheduler`, `states` and `integration` are mocks, so the test controls what the app reads and checks what it called.

A method test with `make_app` is short and fails close to the bug. It can't show that a handler is registered or that a job fires. An [`AppTestHarness`](harness.md) test can. [Which Kind of Test to Write](index.md#which-kind-of-test-to-write) compares the two.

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
| `app.logger` | The app's real logger; check its output with pytest's `caplog` (see [Check Log Output](#check-log-output)) |
| `app.now()` | A clock frozen at `start_time=` (default: when the block began), in `timezone=` (default: the system timezone); see [Set the Time](#set-the-time) |

The mocks are autospecced: each one has the real class's methods and signatures. A misspelled method raises `AttributeError`, and a call the real method would reject, such as `run_in` without `name=`, raises `TypeError`. Methods the app awaits are async mocks, so `await app.api.turn_on(...)` works and `assert_awaited_once_with` checks it. Registration methods such as `app.bus.on_state_change` and `app.scheduler.run_in` are plain calls, so check them with `assert_called_once_with`.

`app.task_bucket` isn't a mock, so it has no `assert_called_once`. To check what the app spawned, wrap the real method. The task still runs, and the wrapper records the call:

```python
--8<-- "pages/testing/snippets/make-app/make_app_spy_spawn.py:spy"
```

## Control What the App Reads

Set a mock's `return_value` before calling the method. A state read through `self.states` returns a typed state, built with the [factories](factories.md). The imports for these fragments are in the full test below.

```python
--8<-- "pages/testing/snippets/make-app/make_app_stub_reads.py:stub_state"
```

That stubs `.get()`. If the app reads with brackets instead (`self.states.light["light.hallway"]`), set `app.states.light.__getitem__.return_value`.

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

`start_time=` sets the time `app.now()` returns. It takes an `Instant` or a `ZonedDateTime` from [`whenever`](https://whenever.readthedocs.io/en/latest/), the date/time library installed with Hassette. `timezone=` sets the zone the app runs in and takes an IANA name such as `"America/Chicago"`.

```python
--8<-- "pages/testing/snippets/make-app/make_app_set_time.py"
```

At 22:30 the method turns the light on; at 14:00 it makes no call.

Set `timezone=` whenever a test depends on local time, such as the `self.now().hour` check here. `app.now()` reports the time in that zone, not in the zone of the `start_time` value.

The clock stays frozen for the whole block. To test time passing, use `AppTestHarness` and [Time Control](time-control.md).

## Check What the App Wrote to Its Entities

`add_sensor`, `add_binary_sensor`, `add_switch` and `add_button` return mock handles. On every handle but a button's, `set()` and `set_unavailable()` are async mocks, so the app can await them and the test can check the values. Call `on_initialize` first if that's where the app declares its entities:

```python
--8<-- "pages/testing/snippets/make-app/make_app_sensor_handle.py:check"
```

Each call returns its own mock, so writes to `loads` and `last` are recorded separately. The full test:

```python
--8<-- "pages/testing/snippets/make-app/make_app_sensor_handle.py"
```

Reading a handle's `value`, `state` or `is_on` returns a mock, not what was last set. A mock counts as true, so `if self.loads.is_unavailable:` takes that branch unless the test assigns a value first: `app.loads.is_unavailable = False`.

An app that writes through `self.integration.sync` passes the handle as an argument, so check the call there: `app.integration.sync.set.assert_called_once_with(app.loads, 3)`.

Methods that register a job or a listener, such as `app.scheduler.run_in` and `app.bus.on_state_change`, also return a separate mock for each call, shaped like the real `Job` or `Subscription`. If the app doesn't keep the job, use the method's `return_value`, which is what the first call returned: `app.scheduler.run_in.return_value.remove.assert_called_once_with()`. It stays the first call's mock after `app.scheduler.reset_mock()`; `app.scheduler.reset_mock(return_value=True)` starts over. Setting `return_value` or `side_effect` yourself replaces these mocks.

## Give Each Test Its Own Config

A pytest fixture builds the app before the test runs. The test can't pass it a config value. Wrap `make_app` in a context manager that takes the values that vary:

```python
--8<-- "pages/testing/snippets/make-app/make_app_per_test_config.py"
```

Each test names only the setting it cares about. A test that needs two configs opens one block after the other. A fixture works when every test in a file uses the same config. Make it async, and yield the app from inside the `make_app` block.

## Check Log Output

The app's logger drops `DEBUG` messages by default, before `caplog` sees them. `caplog.set_level(logging.DEBUG)` on its own changes only the root logger, so pass the app's logger name too:

```python
--8<-- "pages/testing/snippets/make-app/make_app_caplog.py:set_level"
```

The full test:

```python
--8<-- "pages/testing/snippets/make-app/make_app_caplog.py"
```

Setting `"log_level": "DEBUG"` in the app's config has the same effect. `INFO` and higher reach `caplog` without either.

## The Store, Data Directory and Sync Apps

`store=` writes values into the app's store before the block runs, as on `AppTestHarness`. The store is real, so it saves and reads values the same way it does in production.

Apps that subclass `AppSync` write their hooks and methods as plain `def`s ([Synchronous Apps](../core-concepts/apps/index.md#synchronous-apps)). Production runs those methods off the event loop, and `self.store.sync` raises `RuntimeError` if called on it. A test runs on the event loop, so call any method that uses `self.store.sync` through `asyncio.to_thread`:

```python
--8<-- "pages/testing/snippets/make-app/make_app_store.py"
```

`asyncio.to_thread` takes the method first, then its arguments. The stored count starts at 4, so `add_visitors(2)` returns 6 and writes it back.

A sync method that uses only the mocks, such as `self.api.sync`, can be called directly.

Pass `tmp_path=` to keep the app's data in a directory you own. The app sees it as `self.hassette.config.data_dir`. A test can put files there for the app to read, or check the files the app wrote. A later block with the same app class, `instance_name` and directory reads the store the first one wrote.

## When the Block Exits

The app's tasks are cancelled and the store closes. If `make_app` created a temp directory, it's removed. A task the app spawned that raised fails the test, as under `AppTestHarness`. That holds only if nothing still references the task. If the block itself raised, the test sees that exception. Task failures are attached to it as notes.

A failed task that something still holds, such as `self._task = self.task_bucket.spawn(...)`, isn't reported. Await it in the test to see its failure. A task that catches `CancelledError` and keeps running outlives the block; a warning in the log names it.

!!! warning "Don't run the app's lifecycle"
    `start` and `shutdown` act on the app's real framework children, which `make_app` builds but never starts, not on the mocks. The hooks are safe to call directly. `await app.on_initialize()` registers handlers and jobs on the mocks, so a test can check what it registered, and `await app.on_shutdown()` runs your shutdown code. To test startup or shutdown behavior end to end, use [`AppTestHarness`](harness.md).

## Limits

- **One block at a time.** `hassette.utils.date_utils.now()` and the instance timezone read the newest open `make_app` or `AppTestHarness` block. In overlapping blocks, app code calling them in the older block sees the newer block's clock. `app.now()` always reads its own. Nest or overlap blocks only when no code under test reads the clock that way.
- **The mocks are shaped like the classes, not the instances.** `app.bus.logger`, `app.api.hassette` and most other attributes set in `__init__` raise `AttributeError`. Assign a value first if the code under test reads one: `app.bus.logger = logging.getLogger("test")`.
- **Unstubbed states can't be copied or serialized.** A state the test didn't stub, such as `app.states.cover["cover.garage"]`, is a mock. Passing it or its attributes to `copy.deepcopy`, `dataclasses.asdict` or `json.dumps` raises `TypeError`, often `cannot pickle ... object`. Stub every state the code under test reads, as in [Control What the App Reads](#control-what-the-app-reads).

## Type Checkers

`app.api` is typed as `Api`, so a type checker reports mock attributes such as `return_value` or `assert_awaited_once_with` as unknown. Either turn that rule (`reportAttributeAccessIssue` in Pyright) off for your tests, or mark those lines with `# pyright: ignore[reportAttributeAccessIssue]`.

## More Examples

Hassette's own tests use `make_app` on the apps in `examples/`. [`test_example_app_methods.py`](https://github.com/NodeJSmith/hassette/blob/main/tests/integration/test_example_app_methods.py) tests the motion lights app's handlers and checks the security monitor's log output with `caplog`. It loads those apps through `tests.support`, which isn't installed with Hassette. In your own tests, import the app class directly.

## Next Steps

- [Test Harness Reference](harness.md): run the whole app against simulated events
- [Check Listeners, Jobs and Logs](listeners-jobs-logs.md): check what the app registered, in a harness test
- [Time Control](time-control.md): test jobs that fire later
- [Factories](factories.md): build state dicts, typed states and events
