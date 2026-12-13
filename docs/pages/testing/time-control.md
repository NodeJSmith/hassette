# Time Control

Every [`AppTestHarness`](harness.md) runs the app on a virtual clock. The clock starts frozen and moves only when the test moves it, so scheduler-driven behavior is deterministic: a job due in an hour fires when the test advances an hour, not after an hour of waiting. The examples assert with `harness.api_recorder`, the recorder that tracks every HA API call (covered in [Test Harness](harness.md)).

!!! note "`whenever` is installed automatically"
    Code examples on this page import from [`whenever`](https://whenever.readthedocs.io/en/latest/), Hassette's date/time library. It ships as a direct dependency of `hassette`, so no separate install is needed.

The examples on this page test `ReminderApp`, which schedules one job an hour after it starts. The tests import it from `my_apps.reminder`:

```python
--8<-- "pages/testing/snippets/testing_reminder_app.py"
```

Advancing the clock fires the jobs that come due and waits for them to finish:

```python
--8<-- "pages/testing/snippets/testing_time_control_sequence.py"
```

## Choosing the start time

The clock starts at the current wall time unless the harness gets `start=`. The start time is in effect before `on_initialize` runs, so jobs the app schedules at startup are scheduled against it. `timezone=` sets the zone the app runs in (`HassetteConfig.timezone`); it defaults to the system timezone.

```python
--8<-- "pages/testing/snippets/testing_start_time.py"
```

Fire times round to the whole second, so use whole-second `start` values and advances when a test counts on exact delays: `run_in(job, 1)` from a start at `x.6` seconds fires at `x+2`, past a one-second advance.

Set `timezone=` whenever a test depends on local wall-clock times, such as `run_once(at="07:00")` or `run_daily`. Those resolve in the harness timezone, not in the zone of the `start` value.

## `advance_time(*, seconds, minutes, hours)`

`advance_time` moves the clock forward and returns the number of job runs the scheduler started, including runs a job's execution mode then skipped. The `seconds`, `minutes`, and `hours` keywords combine in a single call.

```python
--8<-- "pages/testing/snippets/testing_advance_time.py"
```

The clock steps through each due time on the way: it moves to the next job's run time, waits until that job and anything it scheduled for the same moment have finished, then takes the next step. A job that runs every minute fires 60 times when the test advances one hour, each time at its own scheduled minute. `await harness.advance_time()` with no arguments fires whatever is already due.

`advance_time` waits only for scheduled jobs. If a job sends events through the bus, the handlers it triggers are spawned but not drained. `await harness.drain_task_bucket()` waits for them before assertions run (see [Test Harness](harness.md)).

!!! warning "Real-time waits inside a job hold the advance open"
    A job that awaits real time, such as `asyncio.sleep(5)` or `bus.wait_for(..., timeout=5)`, keeps `advance_time` waiting for those 5 real seconds. A custom trigger that keeps returning times in the past makes a long advance step once per virtual second, logging a warning each time. Nothing times out an advance; the test runner's timeout catches a hang.

    A job that waits on something the test only supplies after the advance, such as a `bus.wait_for(...)` with no timeout that a later `simulate_*` call would satisfy, never finishes, so the advance never returns. Give such waits a timeout, or supply the event before advancing.

## `set_time(instant)`

`set_time` jumps the clock to an absolute time and fires each job that is due there once. A repeating job fires once however many periods the jump crosses, which is what happens in production after the machine sleeps or the clock jumps. The `instant` parameter accepts an `Instant` or `ZonedDateTime`; a `ZonedDateTime` is converted to the harness timezone. Moving backwards raises `ValueError`.

```python
--8<-- "pages/testing/snippets/testing_set_time.py"
```

To test what a job does after an hour of normal running, use `advance_time`. To test how the app recovers from missed runs, use `set_time`.

## Simulated state changes

`simulate_state_change` and `simulate_attribute_change` stamp the new state's `last_updated` with the clock's time. Repeated changes to one entity need no `advance_time` between them. When the clock hasn't moved past the entity's last stamp, the new state gets a stamp one microsecond later. Hassette treats a state no newer than the stored one as already seen, so each change needs a newer stamp to replace the last.

`simulate_event` sends an event exactly as built, without that adjustment.

!!! warning "Hand-built events at the same clock time collide"

    Two events for one entity built with `create_state_change_event` at the same clock time carry the same `last_updated`, and Hassette drops the second. Send repeated changes with `simulate_state_change`, pass each event its own `timestamp=`, or advance the clock between them. Write a hand-built `timestamp=` in Home Assistant's format, UTC with microseconds (`2026-11-01T05:00:01.000000+00:00`). Hassette compares these stamps as text, so any other format can sort out of order against the harness's own stamps.

## Migrating from `freeze_time` and `trigger_due_jobs`

Earlier releases froze the clock with `freeze_time`, moved it with a synchronous `advance_time`, and fired jobs with `trigger_due_jobs`. The clock is now always frozen, and moving it fires jobs.

| Before | After |
|---|---|
| `harness.freeze_time(t)` right after entering, to pick the start | `AppTestHarness(..., start=t)` |
| `harness.freeze_time(t)` later in the test | `await harness.set_time(t)` |
| `harness.advance_time(...)` then `await harness.trigger_due_jobs()` | `await harness.advance_time(...)`, which returns the count |
| `await harness.trigger_due_jobs()` alone | `await harness.advance_time()` |
| A test that waits in real time (`asyncio.sleep`) for a job to fire | `await harness.advance_time(...)` by the job's delay |

A call to `advance_time` that is missing its `await` does nothing and only warns (`RuntimeWarning: coroutine ... was never awaited`). To find them, run `grep -rn "advance_time(" tests | grep -v await`, then run the suite once with `-W error::RuntimeWarning`.

A test that passed a `ZonedDateTime` in a particular zone to `freeze_time` and relies on local times like `run_daily(at="07:00")` also needs `timezone=` set to that zone, since `start` and `set_time` keep the instant but not the zone.

Reading `time_since_last_change`, `time_since_last_update` or `time_since_last_report` on a state built outside a harness (for example with `make_typed_state`) now raises `HassetteNotInitializedError`. Run such tests inside an `AppTestHarness`, or compute the difference from a fixed time.

`set_time` fires the jobs due at the new time. Older tests that froze time and then dispatched a job by hand no longer need the manual dispatch.

## Next Steps

- **[Concurrency & pytest-xdist](concurrency.md)**: running harnesses concurrently and in parallel test workers
- **[Testing index](index.md)**: harness overview and setup
