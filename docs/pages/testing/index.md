# Write Your First Test

Hassette ships a test harness that runs your app without a live HA instance. Simulate events, assert API calls, control time.

## Which Kind of Test to Write

You can test a Hassette app three ways. Use the first row that covers what you want to check, because the smaller tests are shorter and fail closer to the bug.

| You want to test | Write | What runs |
|---|---|---|
| Logic that needs no app, such as a calculation | A plain function and a plain test | Only that function |
| One app method: what it reads, what it calls | A test with [`make_app`](make-app.md) | That method, with mocks for the API, bus, scheduler, states and integration |
| How the app reacts to events, jobs, time passing or startup | A test with [`AppTestHarness`](harness.md) | The whole app, on a real bus and scheduler |

Most apps end up with a mix. Only a harness test proves the wiring: that the handler is registered, that the job fires, that a state change reaches the method.

The example on this page is a harness test.

## What You'll Learn

- Set up the test harness
- Seed entity state before a test
- Simulate a state change through the bus
- Assert your app called the right service

## Install

```bash
--8<-- "pages/testing/snippets/testing_install_pip.sh"
```

Or with uv:

```bash
--8<-- "pages/testing/snippets/testing_install_uv.sh"
```

Add this to your `pyproject.toml`:

```toml
--8<-- "pages/testing/snippets/testing_asyncio_mode.toml"
```

`asyncio_mode = "auto"` tells pytest-asyncio to treat every `async def test_*` as an async test. Without it, an async test with no `@pytest.mark.asyncio` marker fails with "async def functions are not natively supported".

## Write the Test

Save this as `my_apps/motion_lights.py`:

```python title="my_apps/motion_lights.py"
--8<-- "pages/testing/snippets/testing_motion_lights_app.py"
```

When `motion_entity` changes to `on`, the app turns on `light_entity`. The test below checks that behavior.

Save this as `test_my_app.py` in your project root, next to `my_apps/` and `pyproject.toml`, and run the command in [Run It](#run-it) from that directory.

```python title="test_my_app.py"
--8<-- "pages/testing/snippets/testing_quick_start.py"
```

[`AppTestHarness`][hassette.testing.AppTestHarness] runs your app against a test environment. Your app's `self.api` becomes a `FakeApi`, which stands in for the live HA connection and records every write call your app makes, such as `turn_on`. You assert on those calls via `harness.api`. The `config` dict maps to your `AppConfig` fields — the same keys you would set in `hassette.toml`. `instance_name` comes from the `AppConfig` base class and names this app instance (see [Instance Names](../core-concepts/apps/configuration.md#instance-names)).

```python
--8<-- "pages/testing/snippets/testing_quick_start.py:harness_setup"
```

The `async with` block handles the full app lifecycle: it calls `on_initialize()`, waits for all listeners to register with the bus (Hassette's event pub/sub system), then yields. When the block exits, the harness calls `on_shutdown()` and cancels any running tasks.

**`set_state()`** gives the sensor a state to start from. **`simulate_state_change()`** then changes it: it publishes a `state_changed` event through the bus and waits for all triggered handlers to finish before returning. The old state is the one you seeded, so you give only the new value.

```python
--8<-- "pages/testing/snippets/testing_quick_start.py:simulate"
```

**`harness.api.assert_called()`** checks that your app made the call at least once with the given arguments. Arguments you leave out are ignored.

```python
--8<-- "pages/testing/snippets/testing_quick_start.py:assert_called"
```

If your handler reads other entities (e.g., checking whether a light is already on before toggling it), seed those with `harness.set_state()` too.

If `on_initialize()` reads the state, seed it before the app starts: see [Arranging Before the App Starts](harness.md#arranging-before-the-app-starts).

!!! warning "Seed silently, then simulate"
    `set_state()` and `simulate_state_change()` look alike but do different things:

    - **`set_state()` seeds silently.** `self.api` and `self.states` both read the new state, and no bus event is published. No handlers fire, so seeding never adds recorded calls.
    - **`simulate_state_change()` fires handlers.** It publishes a `state_changed` event, and the handlers it triggers finish before it returns. A handler with `debounce=` or `duration=` runs only once the test [advances the clock](time-control.md#debounce-duration-and-throttle).

    Seed the state from *before* the change, then simulate. Unless you pass `old_value`, simulating a change to an entity you haven't seeded raises `ValueError`, and so does one that changes nothing. A `set_state()` call placed *after* `simulate_state_change()` for the same entity silently overwrites the state the simulation wrote.

```python
--8<-- "pages/testing/snippets/testing_seed_state.py:seed"
```

## Run It

```
pytest test_my_app.py -v
```

Expected output:

```
collected 1 item

test_my_app.py::test_light_turns_on_when_motion_detected PASSED

1 passed in 0.12s
```

## What You Can Import

Import test tools from [`hassette.testing`][hassette.testing], which comes with the `hassette` package. The names it exports are the supported ones. Its modules that start with an underscore, such as `hassette.testing._factories`, can change in any release.

If you copy from Hassette's own test suite, watch for imports from `tests.support`. That code is only in the Hassette repository and isn't installed with the package.

## Next Steps

- [Unit-Test App Methods](make-app.md): call one app method directly with `make_app`, with mocks in place of the API, bus, scheduler, states and integration
- [Test Harness Reference](harness.md): full `AppTestHarness` API — all simulate methods, all assert methods, error handling
- [Check Listeners, Jobs and Logs](listeners-jobs-logs.md): see what your app registered and what it logged
- [Time Control](time-control.md): advance or set the harness clock to test delayed and recurring jobs
- [Concurrency & pytest-xdist](concurrency.md): parallel test execution with `pytest-xdist` and concurrent harness patterns
- [Factories](factories.md): factory functions for building test state dicts, typed states, events, and a test config
