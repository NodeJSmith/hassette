# Time Control

The time control API on [`AppTestHarness`](harness.md) freezes the harness clock and advances it manually. This makes scheduler-driven behavior deterministic in tests — without it, tests that wait on scheduled jobs depend on real wall-clock time. The examples assert with `harness.api_recorder`, the recorder that tracks every HA API call (covered in [Test Harness](harness.md)).

!!! note "`whenever` is installed automatically"
    Code examples on this page import from [`whenever`](https://whenever.readthedocs.io/en/latest/), Hassette's date/time library. It ships as a direct dependency of `hassette`, so no separate install is needed.

The examples on this page test `ReminderApp`, which schedules one job an hour after it starts. The tests import it from `my_apps.reminder`:

```python
--8<-- "pages/testing/snippets/testing_reminder_app.py"
```

The canonical sequence is: freeze, advance, trigger.

```python
--8<-- "pages/testing/snippets/testing_time_control_sequence.py"
```

`freeze_time` pins the clock at a known point. `advance_time` moves it forward. `trigger_due_jobs` fires every job whose scheduled time is at or before the frozen clock.

The app schedules its job in `on_initialize`, before the test can freeze the clock. That due time comes from the real clock, so the test freezes at `Instant.now()`. A fixed date in the past leaves the job far in the future, and `trigger_due_jobs()` returns `0`. Run times round to the nearest second, so the test advances one second past the hour.

The three steps are separate because advancing time and dispatching jobs are distinct operations. A test that advances the clock by 30 minutes may only care about the first job. Remaining due jobs stay untriggered until an explicit `trigger_due_jobs` call. This separation gives each test precise control over which jobs fire and when.

## `freeze_time(instant)`

`freeze_time` patches `hassette.utils.date_utils.now` to return a fixed time. The `instant` parameter accepts an `Instant` or `ZonedDateTime` from [`whenever`](https://whenever.readthedocs.io/en/latest/).

```python
--8<-- "pages/testing/snippets/testing_freeze_time.py"
```

Calling `freeze_time` again replaces the frozen time. The old patchers stop and new ones start. The clock unfreezes automatically when the harness `async with` block exits.

!!! warning "`freeze_time` holds a process-global lock"
    `freeze_time` acquires a process-global lock, so a second harness that freezes time while another still holds it raises `RuntimeError`. Ordinary test suites, including `pytest-xdist` runs, never hit this. See [Concurrency](concurrency.md#time-control-concurrency-freeze_time-only) for when it can happen.

## `advance_time(*, seconds, minutes, hours)`

`advance_time` moves the frozen clock forward by the given delta. The `seconds`, `minutes`, and `hours` keywords combine in a single call.

```python
--8<-- "pages/testing/snippets/testing_advance_time.py"
```

!!! warning "`advance_time` does not trigger jobs"
    Advancing the clock does not dispatch any scheduled jobs. `trigger_due_jobs()` must be called explicitly afterward. Without it, jobs accumulate silently and side-effect assertions fail.

## `trigger_due_jobs()`

`trigger_due_jobs` fires all jobs whose scheduled time is at or before the current frozen clock. It returns the number of jobs dispatched and completed.

```python
--8<-- "pages/testing/snippets/testing_trigger_due_jobs.py"
```

`trigger_due_jobs` operates on a snapshot of due jobs taken at the moment of the call. Jobs re-enqueued during dispatch (repeating jobs) are not included in that snapshot and are not re-triggered in the same call. This prevents infinite loops when the clock is frozen.

If dispatched jobs send events through the bus, downstream handler tasks are spawned but not drained by `trigger_due_jobs`. `await harness.drain_task_bucket()` waits for those handler tasks to complete before assertions run — see [Test Harness](harness.md) for the full method reference.

## Next Steps

- **[Concurrency & pytest-xdist](concurrency.md)**: time-control lock interaction with parallel test workers
- **[Testing index](index.md)**: harness overview and setup
