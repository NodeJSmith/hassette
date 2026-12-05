# Concurrency & pytest-xdist

Two isolation mechanisms protect test state. Each targets a different scope.

## Handler and Drain Exceptions

A `simulate_*` call that doesn't settle cleanly raises one of two exceptions.

`HandlerError` fires when a handler, job, or task the app spawned raises. It is an `ExceptionGroup` holding the original exceptions, one per failure, each with a note naming what failed. [How App Failures Reach the Test](harness.md#how-app-failures-reach-the-test) lists the notes and the other sources of a `HandlerError`.

`DrainTimeout` fires when the drain does not reach quiescence within the deadline. The exception message includes pending task names and a debounce hint when applicable. When handlers also failed, `HandlerError` is raised instead, chained from the `DrainTimeout`.

Neither inherits from the other, and `DrainTimeout` does not inherit from `TimeoutError`. Test code catches `(HandlerError, DrainTimeout)` around `simulate_*` calls to handle either outcome.

```python
--8<-- "pages/testing/snippets/testing_drain_exceptions.py"
```

A startup that doesn't finish raises `TimeoutError`, not `DrainTimeout`. A startup that fails raises the original exception. [Testing Startup Failures](harness.md#testing-startup-failures) covers both.

## Same-Class Concurrency (Always Applies)

`AppTestHarness` synthesizes a fresh manifest for each app instance and passes it to the constructor. Nothing is written to the shared [App][hassette.app.app.App] class, so multiple harnesses for the same class run concurrently via `asyncio.gather()` without interfering. Config validation shares one cached cell per config class. Each harness writes and reads it with no `await` between, so concurrent harnesses can't interleave.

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
