# Time Control

Every [`AppTestHarness`](harness.md) runs the app on a virtual clock. The clock starts frozen and moves only when the test moves it, so scheduled jobs, `debounce=`, `duration=` and `throttle=` are deterministic: a job due in an hour fires when the test advances an hour, not after an hour of waiting. The examples assert with `harness.api`, which records every write call to the HA API (covered in [Test Harness](harness.md)).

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

The clock starts at the current wall time unless the harness gets `start_time=`. The start time is in effect before `on_initialize` runs, so jobs the app schedules at startup are scheduled against it. `timezone=` sets the zone the app runs in (`HassetteConfig.timezone`); it defaults to the system timezone.

```python
--8<-- "pages/testing/snippets/testing_start_time.py"
```

Fire times round to the whole second, so use whole-second `start_time` values and advances when a test counts on exact delays: `run_in(job, 1)` from a start at `x.6` seconds fires at `x+2`, past a one-second advance.

Set `timezone=` whenever a test depends on local wall-clock times, such as `run_once(at="07:00")` or `run_daily`. Those resolve in the harness timezone, not in the zone of the `start_time` value.

## `advance_time(*, seconds, minutes, hours)`

`advance_time` moves the clock forward and returns the number of job runs the scheduler started, including runs a job's execution mode then skipped. The `seconds`, `minutes`, and `hours` keywords combine in a single call.

```python
--8<-- "pages/testing/snippets/testing_advance_time.py"
```

The clock steps through each due time on the way: it moves to the next time a job, a `debounce=` delay or a `duration=` hold is due, waits until what fires there and anything it scheduled for the same moment have finished, then takes the next step. A job that runs every minute fires 60 times when the test advances one hour, each time at its own scheduled minute. `await harness.advance_time()` with no arguments fires whatever is already due.

Each step waits for scheduled jobs, for bus handlers, and for running error handlers. That includes handlers run by a fired debounce or hold, and handlers for events a job sends. A handler that fires at 5 seconds and calls `run_in(job, 2)` therefore schedules its job for 7 seconds, even inside a one-minute advance. Background tasks a job or handler leaves running aren't waited for. `await harness.drain()` waits for them before assertions run. It misses a task that a scheduled job or its error handler started with plain `asyncio.create_task(...)`, so those need `self.task_bucket.spawn(...)` (see [Draining Manually](harness.md#draining-manually)).

!!! warning "Waits inside a job or handler hold the advance open"
    A job or handler that awaits real time, such as `asyncio.sleep(5)` or `bus.wait_for(..., timeout=5)`, keeps `advance_time` waiting for those 5 real seconds. A custom trigger that keeps returning times in the past makes a long advance step once per virtual second, logging a warning each time. `advance_time` has no timeout of its own. After 10 real seconds on one step, the harness logs a warning that names the jobs and handlers still running, then keeps waiting. A hung job or handler holds it until its `timeout=` cancels it, after 10 real minutes by default, and that timeout doesn't fail the test. Installing `pytest-timeout` and setting a shorter `timeout` in the pytest config turns such a hang into a failed test.

    Two kinds of wait never finish on their own, because the advance can't move on until the job or handler returns:

    - A wait on something the test only supplies after the advance, such as an `asyncio.Event` the test sets. Supply it before advancing. An event for `bus.wait_for` is different: see [Handlers That Wait for an Event](#handlers-that-wait-for-an-event).
    - A wait on something a later step of the same advance would produce, such as a handler that schedules `run_in(self.fallback, 30)` and then awaits an `asyncio.Event` that `fallback` sets. Have the scheduled job do the follow-up work itself instead of waiting for it.

### Handlers That Wait for an Event

[`bus.wait_for`](../core-concepts/bus/methods.md#wait_fortopic) only matches events sent after the handler starts waiting. An event sent before the advance is missed, and one sent after it comes too late, because the advance is waiting for the handler. Run the advance as a task and send the event partway through:

```python
--8<-- "pages/testing/snippets/testing_wait_for_during_advance.py"
```

`wait_for` from `hassette.testing` polls until its condition is true. Here it waits for the `turn_on` call, the last thing the handler does before `bus.wait_for`. A handler that sleeps or awaits other slow work between the two would still miss the event. Once the door closes, the handler finishes and `await advance` returns.

## Debounce, Duration and Throttle

A handler registered with `debounce=` or `duration=` runs only once the clock has moved past its delay. Send the triggering event, then advance:

```python
--8<-- "pages/testing/snippets/testing_debounce_hold.py"
```

`simulate_*` calls and `drain()` return while the delay is still pending, and waiting in real time never fires it. A `throttle=` window reopens the same way: a second event runs the handler only after the clock has moved past the window.

## Aging a State Before the App Starts

`set_state` stamps a state with the clock's current time. On a harness built with [`start_app=False`](harness.md#arranging-before-the-app-starts), moving the clock between seeding and `start_app()` makes the state older than the app. To give a state an older time without moving the clock, seed it with [`set_states()`](harness.md#seeding-state) and a `last_changed`:

```python
--8<-- "pages/testing/snippets/testing_prestart_clock.py"
```

`on_initialize` finds a door that has been open for ten minutes. No jobs fire during the advance, because the app hasn't scheduled any yet.

## `set_time(instant)`

`set_time` jumps the clock to an absolute time and fires each job, debounce and hold that is due there once. A repeating job fires once however many periods the jump crosses, which is what happens in production after something blocks the event loop for that long. It waits for what fires as `advance_time` does. The `instant` parameter accepts an `Instant` or `ZonedDateTime`; a `ZonedDateTime` is converted to the harness timezone. Moving backwards raises `ValueError`.

```python
--8<-- "pages/testing/snippets/testing_set_time.py"
```

In a test, a `set_time` jump counts as elapsed time for delays, intervals, `debounce=`, `duration=` and `throttle=`. In production, a system clock change doesn't affect any of them, except an interval with `start=`, which follows the clock. [When the system clock changes](../core-concepts/scheduler/triggers.md#when-the-system-clock-changes) covers what it does to scheduled jobs.

To test what a job does after an hour of normal running, use `advance_time`. To test how the app recovers from missed runs, use `set_time`.

## Simulated state changes

`simulate_state_change` and `simulate_attribute_change` stamp the new state's `last_updated` with the clock's time. `last_changed` gets the same time when the state value changes, and otherwise stays as it was. An app's own `set_state` stamps the same way. Repeated changes to one entity need no `advance_time` between them.

`simulate_event` sends an event exactly as built and never restamps it from the clock. Factory-built events read the clock when built, so an event built before an `advance_time` keeps the earlier time. `create_state_change_event` takes `timestamp=` to set a time by hand.

## Migrating from `freeze_time` and `trigger_due_jobs`

Earlier releases froze the clock with `freeze_time`, moved it with a synchronous `advance_time`, and fired jobs with `trigger_due_jobs`. The clock is now always frozen, and moving it fires jobs.

| Before | After |
|---|---|
| `harness.freeze_time(t)` right after entering, to pick the start | `AppTestHarness(..., start_time=t)` |
| `harness.freeze_time(t)` later in the test | `await harness.set_time(t)` |
| `harness.advance_time(...)` then `await harness.trigger_due_jobs()` | `await harness.advance_time(...)`, which returns the count |
| `await harness.trigger_due_jobs()` alone | `await harness.advance_time()` |
| A test that waits in real time (`asyncio.sleep`) for a job to fire | `await harness.advance_time(...)` by the job's delay |
| A test that sleeps, or polls with `wait_for`, until a `debounce=` or `duration=` handler runs or a `throttle=` window reopens | `await harness.advance_time(...)` by the delay or window |

A call to `advance_time` that is missing its `await` does nothing and only warns (`RuntimeWarning: coroutine ... was never awaited`). To find them, run `grep -rn "advance_time(" tests | grep -v await`, then run the suite once and read pytest's warnings summary, which names the file and line.

A test that passed a `ZonedDateTime` in a particular zone to `freeze_time` and relies on local times like `run_daily(at="07:00")` also needs `timezone=` set to that zone, since `start_time` and `set_time` keep the instant but not the zone.

Reading `time_since_last_change`, `time_since_last_update` or `time_since_last_report` on a state built outside a harness (for example with `make_typed_state`) now raises `HassetteNotInitializedError` when that timestamp is set. Run such tests inside an `AppTestHarness`, or compute the difference from a fixed time.

`set_time` fires the jobs due at the new time. Older tests that froze time and then dispatched a job by hand no longer need the manual dispatch.

## Next Steps

- **[Concurrency & pytest-xdist](concurrency.md)**: running harnesses concurrently and in parallel test workers
- **[Testing index](index.md)**: harness overview and setup
