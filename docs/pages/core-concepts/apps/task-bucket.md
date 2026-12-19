# Task Bucket

`self.task_bucket` is available on every [`App`](../apps/index.md) instance. It runs background work and offloads blocking calls to threads. Handlers run on Hassette's event loop ([Async Basics](../../migration/async-basics.md) covers the event loop model), so anything slow that cannot be awaited — an HTTP library without async support, file I/O, heavy computation — goes through the task bucket instead of blocking every other handler. The bucket tracks all spawned tasks and cancels them on shutdown; manual cleanup is not required, except as noted in [Shutdown](#shutdown).

## Spawning Background Tasks

`self.task_bucket.spawn(coro, *, name=None)` creates a tracked background task from a coroutine — an `async def` method *called with parentheses* but not awaited. `self.poll_sensor()` creates the coroutine; `spawn` schedules it to run. The task bucket owns the task's lifecycle.

`spawn()` is a plain method, not a coroutine, so it isn't awaited. It returns the `asyncio.Task` straight away, and the caller keeps running. Awaiting the returned task waits for the work to finish, so `await self.task_bucket.spawn(...)` blocks the caller like a direct call. The task can be stored for inspection or cancellation; most apps ignore it.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_task_bucket.py:spawn"
```

The spawned method is an ordinary `async def` loop:

```python
--8<-- "pages/core-concepts/apps/snippets/apps_task_bucket.py:poll"
```

The polling loop runs indefinitely without blocking the handler that started it. On shutdown, the bucket cancels it.

## Offloading Blocking Code

A blocking call made directly in a handler — `requests.get(...)`, a database driver, heavy file I/O — freezes every other handler until it finishes. `run_in_thread(fn, *args, **kwargs)` moves the call to a thread pool so the event loop keeps running. Awaiting it pauses only the calling handler: `await` waits for the thread to finish and returns the function's result.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_task_bucket.py:run_in_thread"
```

`run_in_thread` suits HTTP clients without async support, database drivers, file I/O, and CPU-bound computation.

The call runs on Hassette's dedicated sync-handler thread pool, not Python's default executor. Sync handlers and `AppSync` hooks share that pool. `lifecycle.sync_executor_max_workers` sets its size ([Sync-handler pool](../../operating/index.md#sync-handler-pool)).

`run_in_thread` runs the call in a copy of the caller's context, so the thread reads the app's clock and timezone.

!!! warning "Threads you start yourself have no Hassette instance"

    A thread started directly with `threading.Thread`, or a library's own callback thread, has no Hassette instance in its context. Code there that reads the current time through that context, such as a state's `time_since_last_change`, raises `HassetteNotInitializedError`. Timestamps parsed there come out in the system timezone instead of the configured one. `self.now()` and the scheduler's `.sync` facade still work, since they read the app's clock directly. Start such threads through `run_in_thread`, or run their target with `contextvars.copy_context().run(...)`.

## Normalizing Sync/Async Callables

??? note "Advanced: make_async_adapter"

    `make_async_adapter(fn)` wraps any callable, sync or async, into a consistent async callable. Sync functions route through `run_in_thread()` automatically.

    ```python
    --8<-- "pages/core-concepts/apps/snippets/apps_task_bucket_advanced.py:make_async_adapter"
    ```

    Apps that wrap third-party integrations often receive callables of unknown type — a config-provided callback or a library hook that may or may not be async. The adapter normalizes them into one interface.

## Cross-Thread Communication

??? note "Advanced: cross-thread primitives"

    Four methods handle the narrow case where code in one thread needs to reach into another. Apps that only use `spawn()` and `run_in_thread()` never need these.

    ### Posting to the Event Loop

    `post_to_loop(fn, *args, **kwargs)` schedules a callable on the main event loop from any thread. The call is non-blocking. It queues the work and returns immediately.

    ```python
    --8<-- "pages/core-concepts/apps/snippets/apps_task_bucket_advanced.py:post_to_loop"
    ```

    ### Running Async from Sync Code

    `run_sync(fn)` submits a coroutine to the event loop and blocks the calling thread until it completes. It accepts a coroutine object, not a callable — `run_sync(self.api.get_state("sensor.x"))` works because the call expression creates the coroutine that `run_sync` then executes.

    ```python
    --8<-- "pages/core-concepts/apps/snippets/apps_task_bucket_advanced.py:run_sync"
    ```

    !!! warning
        `run_sync()` is safe only inside `run_in_thread()` callbacks and [`AppSync`][hassette.app.app.AppSync] lifecycle methods. Calling it from a regular `async` handler (the event loop thread) raises `RuntimeError` — `await` the async method directly there instead.

    !!! note "Entity domain actions: use `entity.sync.<method>()` instead"
        Entity objects from `self.api.sync.get_entity(...)` expose their own sync facade.
        Given `cover = self.api.sync.get_entity("cover.living_room", entities.CoverEntity)`,
        the calls `cover.sync.open_cover()` and `cover.sync.set_cover_position(position=60)`
        run synchronously without `run_sync`. `run_sync` handles arbitrary coroutines —
        API calls, template rendering, history lookups. `entity.sync.<method>()` handles
        domain entity actions. See [API Methods](../api/methods.md#entity-sync-facades-appsync-only)
        for the full facade reference.

    ### Running on the Loop Thread

    `run_on_loop_thread(fn, *args, **kwargs)` runs a synchronous function on the main event loop thread. Loop-affine code that must not run in a worker thread belongs here.

    ### Creating Tasks on the Loop

    `create_task_on_loop(coro, *, name=None)` creates a task on the event loop. It must be called from the main event loop thread — unlike `spawn()`, it does no thread-safe dispatch. The bucket tracks it like any other spawned task.

## Task Ownership

Lifecycle hooks (`on_initialize`, `on_shutdown`, and the rest) run under the app's own task bucket. A task started in a hook belongs to the app, including one created with a plain `asyncio.create_task()`, so the bucket tracks it and cancels it when the app stops or reloads. An error handler is a callback that runs when a bus handler or scheduled job raises. `bus.on_error()`, `scheduler.on_error()`, and the `on_error=` parameter register one ([bus](../bus/methods.md#error-handling), [scheduler](../scheduler/management.md#handle-errors)). Error handlers run in the owner bucket of the handler or job that failed (the app's `Bus` or `Scheduler`), so they are cancelled with the app and their failures name it.

A task created after the owner bucket finished its shutdown cancel stage never runs. Shutdown logs it and cancels it, as the late-task warning in [Shutdown](#shutdown) describes.

## Task Failures

A task's failure counts only if nobody retrieved its exception. Awaiting the task, or collecting it with `asyncio.gather(..., return_exceptions=True)`, handles the failure. An exception nobody retrieved is reported when the task is garbage-collected. In CPython that typically happens soon after the task ends, but it isn't guaranteed. A task caught in a reference cycle is reported only when the cycle collector runs.

A task you hold a reference to is reported only once the reference goes away, so await or observe any task you keep.

Every absorbed failure is logged once, as an `ERROR` with traceback on the owning app's logger. Hassette routes it through `Hassette.report_failure(owner, exc)`, which logs it and then passes it to `Hassette.failure_sink`. Most reporting sites attach their context (which callback failed, what happens next) to the exception as a note. `report_failure()` doesn't de-duplicate: every call logs, and every call reaches the sink unless it was handed a `ResourceFailedError` (see below). So in custom `Resource` or `Service` code, report a failure only at the site that catches it and doesn't re-raise it. The sink is a single slot, and the [test harness](../../testing/harness.md#failures-at-exit) sets itself there to collect failures.

A [`ResourceFailedError`][hassette.exceptions.ResourceFailedError] is the exception: a task that awaited another resource's `initialize()` ends with one when that initialization fails. That failure was already logged and collected where it happened, so `report_failure()` logs one `WARNING` naming the failed resource instead, with the site's context appended. It logs no traceback, adds no note to the exception, and makes no sink entry. See [Lifecycle failures](lifecycle.md#when-a-lifecycle-call-fails).

### Writing a sink

A custom test harness can collect failures by setting `Hassette.failure_sink` to a function that takes the owning resource and the exception. Hassette calls it synchronously, sometimes from inside garbage collection, so it must not block or await: append to a list and inspect it later. It receives each failure once, after the failure was logged and its note attached. An exception the sink raises is logged and swallowed, so a sink can't fail a test by raising. Collect the failure and raise it from your own teardown instead.

This context manager installs a collecting sink, restores the previous sink on exit, and then raises the first collected failure. `Failure` pairs the owning resource with its exception. Every `Resource`, an `App` included, holds the running `Hassette` instance as `.hassette`. `run_app` passes `app.hassette` to the context manager:

```python
--8<-- "pages/core-concepts/apps/snippets/apps_task_bucket_failure_sink.py:failure_sink"
```

The sink keeps the owning resource next to each exception, so a harness can filter failures by owner before raising.

`run_app` belongs in a custom harness's own test helpers. That harness builds the app and drives its lifecycle itself, so it calls `initialize()` and `shutdown()` directly. Tests built on `AppTestHarness` skip all of this. That harness is already the sink and raises collected failures at exit ([Failures at Exit](../../testing/harness.md#failures-at-exit)).

## Shutdown

Shutdown cancels the bucket's tasks repeatedly until none remain, so a task created while the bucket is still stopping is swept as well. The wait is bounded by `task_cancellation_timeout_seconds` (default: 5s, or 10s in dev mode; configurable in [global settings](../configuration/index.md)). A shutdown hook can create and await tasks like any other hook.

Tasks that exit within that window are gone. Tasks that don't are logged and their names are recorded as evidence that the app's teardown did not fully complete. See [Instances that need a restart](../../operating/index.md#instances-that-need-a-restart) for what that evidence means for restarting the app. Python task cancellation is cooperative, so a task that ignores it stays alive past the bounded wait.

!!! warning "A task that arrives after the bucket's cancel stage is cancelled before it runs"
    Once shutdown has finished cancelling the bucket's tasks, a task that arrives, such as one started by a bus or scheduler callback that was still running, is logged at `WARNING` and cancelled before it runs. (This covers tasks your app's own code starts; they carry the app's bucket. A task created with no bucket in context during process exit is only warned about.) To do work at stop, `await` it in `on_shutdown`. In a callback that can outlive the app, check `self.task_bucket.shutdown_stage_finished` and skip the work when it is true.

### Error handlers during shutdown

An error handler can miss a failure that happens during shutdown. If a handler or job fails while the app is stopping, its error handler is cancelled with the app. If the owning `Bus` or `Scheduler` has already stopped, Hassette skips the error handler and records it in a `DEBUG` line. The failure itself is still logged at `ERROR` either way, and the test harness raises it [at exit](../../testing/harness.md#failures-at-exit). Shutdown-time cleanup and alerting belong in `on_shutdown`, not in an error handler.

## Migrating from Earlier Versions

| Earlier versions | Now |
|---|---|
| `TaskBucketSealedError`, `is_sealed`, `seal()`, `reopen()` | A bucket never raises for a task; one that arrives after its owner stopped is cancelled before it runs. Check `shutdown_stage_finished` to tell whether the owner has stopped. `Job.submit()` on a stopped scheduler raises [`SchedulerStoppedError`][hassette.exceptions.SchedulerStoppedError]. |
| `install_exception_recorder()`, `uninstall_exception_recorder()` | Set `Hassette.failure_sink` (see [Writing a sink](#writing-a-sink)). |
| `PROTECT_TASK` | Removed; nothing replaces it. |
| A task started with `asyncio.create_task()` in `on_initialize` kept running after the app stopped or reloaded | It belongs to the app and is cancelled when the app stops. |
| A task failure was logged by the bucket as soon as the task ended | It is reported only if nobody retrieved the exception, when the task is garbage-collected. |

## Inspecting and Cancelling Tasks

Apps rarely need these directly — shutdown calls them automatically. `pending_tasks()` returns a
list of the bucket's tasks that are still running; `pending_task_names()` returns a synchronous, sorted
snapshot of their names, safe to call without awaiting anything. `cancel_all()` cancels every
tracked task and returns a tuple of the names still pending after the bounded wait described above
— an empty tuple means every task finished. `cancel_all_sync()` is the fire-and-forget variant for
sync contexts. Custom
teardown sequences use these, as do the [test harness](../../testing/harness.md)'s drain helpers.
Drain helpers are test-only methods that wait until the app's pending handlers and tasks finish; tasks
from listeners registered directly on a Bus outside an App aren't covered.

## See Also

- [Apps Overview](index.md) for core capabilities and common patterns
- [Lifecycle](lifecycle.md) for when shutdown happens and in what order
- [App Store](../store/index.md) for persisting data across restarts (the task bucket is for in-memory work only)
