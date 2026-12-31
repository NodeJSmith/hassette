# Scheduler

Hassette scheduling lives on `self.scheduler`. All scheduling methods are plain calls, like AppDaemon's, and return a [`Job`][hassette.scheduler.classes.Job] object for removal.

!!! note "Coming from synchronous AppDaemon?"
    The mechanical rule: declare `on_initialize` as `async def` and call scheduling methods without `await`, exactly as you call `self.run_in` in AppDaemon. Home Assistant API calls, bus `emit`/`wait_for` and `self.store` access are still awaited. [Migration Concepts](concepts.md#async-vs-sync) covers the async model.

## Method Equivalents

| AppDaemon | Hassette | Notes |
|-----------|----------|-------|
| `self.run_in(cb, 60)` | `self.scheduler.run_in(cb, delay=60, name="cb")` | Delay in seconds |
| `self.run_once(cb, time(7, 30))` | `self.scheduler.run_once(cb, at="07:30", name="cb")` | `"HH:MM"` string or `ZonedDateTime` (from the [`whenever`](https://whenever.readthedocs.io/) library, which ships with Hassette) |
| `self.run_every(cb, "now", 300)` | `self.scheduler.run_every(cb, seconds=300, name="cb")` | Use `hours=`, `minutes=`, or `seconds=`. The first run comes one interval after registration, not immediately. To match AppDaemon's `"now"`, also call the callback once in `on_initialize` |
| `self.run_minutely(cb)` | `self.scheduler.run_minutely(cb, name="cb")` | Every 1 minute |
| `self.run_hourly(cb, time(0, 30))` | `self.scheduler.run_cron(cb, "30 * * * *", name="cb")` | `run_hourly` takes an hour interval, not a start time. Use `run_cron` for a minute offset |
| `self.run_daily(cb, time(7, 30))` | `self.scheduler.run_daily(cb, at="07:30", name="cb")` | Wall-clock, DST-safe |
| `self.cancel_timer(handle)` | `job.remove()` | Remove via the returned job object |
| — | `self.scheduler.run_cron(cb, "0 7 * * *", name="cb")` | Hassette-only; cron expression |
| — | `self.scheduler.schedule(cb, trigger, name="cb")` | Hassette-only; custom [trigger object](../core-concepts/scheduler/triggers.md) |

!!! note "`run_daily` is now cron-backed"
    Hassette's `run_daily` fires at the specified wall-clock time every day, handling DST transitions correctly. An interval-based approach drifts by an hour across a DST boundary. The cron-backed implementation does not.

Every scheduling call takes a required `name=` that identifies the job in logs and across restarts. The web UI lists the job by its method name. Each call returns a [`Job`][hassette.scheduler.classes.Job]. Call `.remove()` on it to stop the job.

## Callback Signatures

AppDaemon requires all schedule callbacks to match `def my_callback(self, **kwargs)`. The `kwargs` dict carries any data you passed at registration, plus an internal `__thread_id` key.

Hassette accepts any callable, async or sync, with any parameters. To pass data to the handler, give the scheduling call `args=` or `kwargs=` — the values arrive as parameters on the handler. `App[MyConfig]` in the example pairs the app with its config class; `self.app_config` replaces AppDaemon's `self.args` (see [Configuration](configuration.md)):

```python
--8<-- "pages/migration/snippets/scheduler_hassette.py"
```

`kwargs={"entity_id": "light.porch"}` arrives as the `entity_id` parameter of `light_on`. `args=` works the same way for positional parameters. No fixed signature. No `**kwargs` unwrapping.

## Migration Example

The complete before/after for an app that uses `run_in`, `run_daily`, and `run_every`:

=== "AppDaemon"

    ```python
    --8<-- "pages/migration/snippets/scheduler_appdaemon.py"
    ```

=== "Hassette"

    ```python
    --8<-- "pages/migration/snippets/scheduler_migration.py"
    ```

**Key changes:**

- Call scheduling methods on `self.scheduler`, not directly on `self`
- Don't `await` scheduling calls; they return the `Job` directly
- `run_daily` takes `at="HH:MM"` instead of a `datetime.time` object
- `run_every` takes `hours=`, `minutes=`, or `seconds=` instead of a positional interval
- `run_every` first fires one interval after registration; for AppDaemon's `"now"` start, call the callback once directly in `on_initialize`
- Jobs return `Job` objects; remove with `job.remove()` instead of `self.cancel_timer(handle)`

## Blocking Work

In AppDaemon, every callback runs in its own thread, so blocking IO is safe anywhere.

In Hassette, sync callables passed to the scheduler run in a thread pool automatically. Write a plain `def` callback and Hassette detects it is not a coroutine. No extra configuration needed.

```python
--8<-- "pages/migration/snippets/scheduler_blocking.py:sync"
```

Async callbacks run in the event loop directly. For blocking IO inside an `async def` callback, offload with `asyncio.to_thread()` or `self.task_bucket.run_in_thread()` — `self.task_bucket` is a helper on every `App` instance for running blocking code without stalling other apps:

```python
--8<-- "pages/migration/snippets/scheduler_blocking.py:async"
```

[`AppSync`][hassette.app.app.AppSync] is for sync lifecycle hooks (`on_initialize_sync`, `on_shutdown_sync`). Sync scheduler callbacks already run in a thread pool regardless of base class — for migrating scheduling alone, `App` is the right choice.

## Verify the Migration

Run `hassette job --app <key>` to confirm the jobs registered with the expected next-run times, and `hassette log --app <key>` to watch callbacks fire.

## See Also

- [`Scheduler` Overview](../core-concepts/scheduler/index.md). The full scheduler API.
- [Scheduling Methods](../core-concepts/scheduler/methods.md). All helpers with examples.
- [Job Management](../core-concepts/scheduler/management.md). Inspecting and removing jobs.
