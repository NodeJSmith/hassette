# Concurrency & pytest-xdist

Two isolation mechanisms protect test state. Each targets a different scope.

## DrainFailure Exception Hierarchy

`DrainFailure` catches any drain-related failure from a `simulate_*` call that does not settle cleanly. Its concrete subclass, `DrainTimeout`, marks a drain that ran out of time. The drain only waits; a handler's own exception is raised when the harness block exits ([Failures at Exit](harness.md#failures-at-exit)).

`DrainTimeout` fires when the drain does not reach quiescence within the deadline. The exception message includes pending task names and a debounce hint when applicable.

`DrainTimeout` does not inherit from `TimeoutError`. Test code catches `DrainTimeout` or `DrainFailure` around `simulate_*` calls, not `TimeoutError`.

```python
--8<-- "pages/testing/snippets/testing_drain_exceptions.py"
```

Harness startup timeouts raise `TimeoutError`, not a `DrainFailure` subclass. A startup timeout fires when `on_initialize()` doesn't finish by its deadline; an `on_initialize()` that raises surfaces its own exception instead. [Test Harness Reference](harness.md) covers startup lifecycle.

## Same-Class Concurrency (Always Applies)

`AppTestHarness` synthesizes a fresh manifest for each app instance and passes it to the constructor. Nothing is written to the shared [App][hassette.app.app.App] class, so multiple harnesses for the same class run concurrently via `asyncio.gather()` without interfering. No lock guards this path — there is no shared mutable state to protect.

## Time-Control Concurrency (freeze_time Only)

`freeze_time` acquires a process-global `threading.Lock` (non-reentrant). Only one harness may hold the time lock at a time, regardless of `App` class. The lock releases when the `AppTestHarness` context manager exits.

A second harness that attempts to acquire the time lock raises `RuntimeError: freeze_time is already held by another harness`. This happens only when two harnesses hold `freeze_time` at the same time in one process. For example, a test might run two harnesses concurrently via `asyncio.gather()` and freeze time in both. Separate test functions run one after another, so each releases the lock before the next acquires it. Within a single test, call `freeze_time` on only one harness at a time.

## Parallel Test Suites (pytest-xdist)

Install `pytest-xdist`, then pass `-n` to choose the number of worker processes:

```bash
pip install pytest-xdist   # or: uv add --dev pytest-xdist
pytest -n 4
```

Each xdist worker runs in its own process with its own `threading.Lock`. Workers cannot interfere with each other's frozen clock, and a single worker runs its assigned tests one at a time. `freeze_time` tests need no special marker or distribution mode under xdist.

## pytest-asyncio Mode

`asyncio_mode = "auto"` is required. Without it, pytest fails each async test with "async def functions are not natively supported". The [Testing index](index.md#install) covers the setup.

## Next Steps

- **[Time Control](time-control.md)**: Freezing and advancing time in tests
- **[Factories](factories.md)**: Event factories and `RecordingApi` coverage boundary
- **[Testing index](index.md)**: Harness setup and quick start
