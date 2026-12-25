# Check Listeners, Jobs and Logs

An [`AppTestHarness`](harness.md) test can look at what the app registered and what it logged. `harness.bus` lists the app's listeners, `harness.scheduler` lists its jobs, and pytest's `caplog` holds its log output.

## Check the Behavior First

A test that simulates an event proves more than one that finds a listener. The simulated event shows that the listener is there, its filters let the event through, and the handler does the right thing. The same goes for jobs: [advancing the clock](time-control.md) shows that the job runs on time and does its work.

Checking a registration directly suits three cases:

- The app builds its registrations from config, and the question is whether it covered every entry.
- The app removes a listener or job, and the test needs to see that it's gone.
- The scheduled time is what's being tested.

## Listeners

`harness.bus.get_listeners()` returns the listeners the app has now. Each one's `identity.name` is the `name=` the app registered it with. This app registers one listener for each window in its config:

```python
--8<-- "pages/testing/snippets/listeners-jobs-logs/check_listeners.py"
```

Comparing the whole set catches a listener that's missing and one that shouldn't be there.

`listener.entity_watch.entity_id` holds the entity for a listener made with `on_state_change` or `on_attribute_change`. For other listeners `entity_watch` is `None`, and `listener.topic` says what they listen to.

A listener leaves the list when the app cancels its subscription. A listener registered with `once=True` leaves after it fires.

## Jobs

`harness.scheduler.list_jobs()` returns the app's jobs, and `list_jobs(group="morning")` returns those in one group. Each job has the `name` it was registered with, and `next_run`, the time it's due. This app schedules a reminder when the door opens and removes it when the door closes:

```python
--8<-- "pages/testing/snippets/listeners-jobs-logs/check_jobs.py"
```

The harness clock moves only when the test moves it, so a test can compare `next_run` to an exact time.

!!! warning "A job that has finished is still listed"
    A one-time job stays in `list_jobs()` after it runs, with `next_run` set to `None` and `schedule_status` set to `completed`. Only a removed job leaves the list. To check that a one-time job has no run left, assert on `next_run`. [Schedule status](../core-concepts/scheduler/management.md#schedule-status) lists the other values.

## Logs

The app's `self.logger` writes to Python's standard logging, so pytest's [`caplog`](https://docs.pytest.org/en/stable/how-to/logging.html) fixture captures it with no setup. This app logs a warning when a sensor drops out:

```python
--8<-- "pages/testing/snippets/listeners-jobs-logs/check_logs.py"
```

`caplog` also captures Hassette's own messages, such as the one that says the app started. The first test calls `caplog.clear()` to drop everything logged during startup, then keeps only the records from the app's logger. `"some text" in caplog.text` is enough when the message can't come from anywhere else.

### `DEBUG` messages

The app's logger drops `DEBUG` messages by default, before `caplog` sees them. `"log_level": "DEBUG"` in the app's config lets them through from startup on, as in the second test above.

`caplog.set_level(logging.DEBUG, logger=harness.app.logger.name)` does the same from inside the block, for messages logged after that line. Calling it before the block has no effect, because building the app sets the logger's level again.

### Startup messages with a fixture

pytest keeps a fixture's log output apart from the test's. When a [fixture starts the harness](harness.md#sharing-setup-between-tests), messages from `on_initialize` aren't in `caplog.text` or `caplog.records`. `caplog.get_records("setup")` returns them.

## In a `make_app` Test

A [`make_app`](make-app.md) app has mocks for its bus and scheduler, so nothing is registered. The test checks the call the app made instead, such as `app.bus.on_state_change.assert_called_once_with(...)`.

!!! warning "The list methods return mocks there"
    `app.bus.get_listeners()` and `app.scheduler.list_jobs()` return a mock that is empty when looped over. An assertion that a listener or job is absent passes whatever the app does. Use the harness for those checks.

[Check Log Output](make-app.md#check-log-output) covers `caplog` with `make_app`.

## Next Steps

- [Test Harness Reference](harness.md): simulate events and assert on API calls
- [Time Control](time-control.md): run the jobs a test finds
- [Job Management](../core-concepts/scheduler/management.md): what else a `Job` can report
