# Concurrency & pytest-xdist

Each harness keeps its own app manifest and its own virtual clock. This page covers how drain failures surface, what concurrent harnesses share, and how tests run in parallel under `pytest-xdist`.

## DrainFailure Exception Hierarchy

`DrainFailure` catches any drain-related failure from a `simulate_*` call that does not settle cleanly. Its concrete subclass, `DrainTimeout`, marks a drain that ran out of time. The drain only waits; a handler's own exception is raised when the harness block exits ([Failures at Exit](harness.md#failures-at-exit)).

`DrainTimeout` fires when the drain does not reach quiescence within the deadline. The exception message counts the pending handlers and names the error handlers and app tasks still running. App tasks include the ones a bus handler started with plain `asyncio.create_task`.

`DrainTimeout` does not inherit from `TimeoutError`. Test code catches `DrainTimeout` or `DrainFailure` around `simulate_*` calls, not `TimeoutError`.

```python
--8<-- "pages/testing/snippets/testing_drain_exceptions.py"
```

Harness startup timeouts raise `TimeoutError`, not a `DrainFailure` subclass. A startup timeout fires when `on_initialize()` doesn't finish by its deadline; an `on_initialize()` that raises surfaces its own exception instead. [Test Harness Reference](harness.md) covers startup lifecycle.

## Same-Class Concurrency (Always Applies)

`AppTestHarness` synthesizes a fresh manifest for each app instance and passes it to the constructor. Nothing is written to the shared [App][hassette.app.app.App] class, so multiple harnesses for the same class run concurrently via `asyncio.gather()` without interfering.

The first harness for a config class also caches a subclass on that [AppConfig][hassette.app.app_config.AppConfig] class. That subclass validates the test's config without reading environment variables, `.env` files, or TOML. A lock guards this one-time write, and later harnesses reuse the cached subclass.

## Time Control and Concurrency

Each harness owns its own virtual clock (see [Time Control](time-control.md)), and its scheduler and its apps' `self.now()` read that clock. Free-function time reads (`date_utils.now()`, the timezone used to parse state timestamps) read the current root instead. One root is current per process: while harnesses overlap, as under `asyncio.gather()`, every one of them sees the most recently started harness as current. So concurrent harnesses that sit at different times disagree on free-function reads. When a test depends on those reads, run its harnesses one after another, or keep them at the same virtual time.

## Parallel Test Suites (pytest-xdist)

Install `pytest-xdist`, then pass `-n` to choose the number of worker processes:

```bash
pip install pytest-xdist   # or: uv add --dev pytest-xdist
pytest -n 4
```

Each xdist worker runs in its own process, and a single worker runs its assigned tests one at a time. Time-controlled tests need no special marker or distribution mode under xdist.

## pytest-asyncio Mode

The examples need `asyncio_mode = "auto"`. Without it, an async test with no `@pytest.mark.asyncio` marker fails with "async def functions are not natively supported". The [Testing index](index.md#install) covers the setup.

## Next Steps

- **[Time Control](time-control.md)**: Choosing, advancing and setting the harness clock
- **[Factories](factories.md)**: Event factories and `RecordingApi` coverage boundary
- **[Testing index](index.md)**: Harness setup and quick start
