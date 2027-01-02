# Apps — Lifecycle

Hassette manages app initialization and shutdown. The app declares what to do at each stage through lifecycle hooks.

## Initialization

Hassette transitions the app through `STARTING` to `RUNNING` at startup. All core services (API, `Bus`, `Scheduler`, and the internal SQLite [database](../database.md)) are ready before any hook runs.

At startup, apps wait for Home Assistant. Hassette initializes no app until the connection is up. The state cache must also hold a full snapshot, so `self.states` is populated when `on_initialize` runs. A later disconnect doesn't stop or re-initialize a running app. Its handlers stay registered. `self.states` serves the last-known values until the connection returns ([What apps see during reconnection](../../operating/index.md#what-apps-see-during-reconnection)).

Three hooks fire in order:

1. `before_initialize`
2. `on_initialize`, the primary hook where the app subscribes to HA events and schedules recurring tasks
3. `after_initialize`

```python
--8<-- "pages/core-concepts/apps/snippets/lifecycle_hooks.py"
```

`on_initialize` is where most apps do their setup. `self.bus.on_state_change` registers a handler that fires on entity state changes. `self.scheduler.run_in` schedules a one-shot job after a fixed delay. Both are plain calls with no `await`. By the time `on_initialize` runs, the bus, scheduler, API, and database are all ready.

`before_initialize` and `after_initialize` exist for setup that must happen strictly before or after the main registration. Most apps only need `on_initialize`.

Initialization (`before_initialize`, `on_initialize` and `after_initialize` together) has [`app_startup_timeout_seconds`](../../operating/index.md#startup-and-shutdown-timeouts) to finish, 20 seconds by default, under `[hassette.lifecycle]`. An app that fetches external data at startup may need a larger value.

!!! note
    The base `before_initialize`, `on_initialize`, and `after_initialize` are empty, so overrides need no `super()` call. Hassette initializes `self.store` itself before `before_initialize` runs.

## Shutdown

Hassette transitions the app through `STOPPING` to `STOPPED` during shutdown or reload.

Three hooks fire in order:

1. `before_shutdown`
2. `on_shutdown`
3. `after_shutdown`

`on_shutdown` is for releasing external resources the app allocated directly: open files, raw sockets, or third-party connections. `Bus` subscriptions, scheduled jobs, and [`task_bucket`](task-bucket.md) tasks are cleaned up automatically.

Hooks run under the app's own task bucket. A task a hook starts, even with a raw `asyncio.create_task()`, belongs to the app and is cancelled when the app stops or reloads. A shutdown hook can create and await tasks.

A shutdown hook that raises makes the stop `FAILED`, and the stop counts as failed in action outcomes. The app can still be restarted.

Each hook gets [`shutdown_timeout_seconds`](../../operating/index.md#startup-and-shutdown-timeouts) before Hassette cancels it. The field sits under `[hassette.lifecycle]` in `hassette.toml` and defaults to 10 seconds. At process exit, apps stop concurrently, so one slow app doesn't shorten another's hooks. `AppSync` hooks are the exception: they share a thread pool, and time spent waiting for a free thread counts against the hook's limit. A stop whose hook timed out is reported `FAILED` with a "timed out" reason, even when the hook ended as soon as it was cancelled. See [How shutdown is bounded](../../operating/index.md#how-shutdown-is-bounded) for the stage limits above each hook.

!!! warning "Shutdown hooks must let cancellation through"
    Hassette stops a timed-out hook by cancelling it. A shutdown hook must let `asyncio.CancelledError` propagate and clean up promptly once cancelled. A hook that swallows the cancellation keeps its app stopping until its stage's deadline. Hassette then stops waiting and marks the app failed. It also flags the app as [needing a restart](../../operating/index.md#instances-that-need-a-restart), since the hook may still be running. A hook that blocks the event loop stops every deadline from firing until it returns. A synchronous network call or `time.sleep()` blocks it. Use `await` for I/O in async hooks. Put blocking calls in an `AppSync` `_sync` hook, which runs in a worker thread.

## Starting and Stopping Apps from a Hook {#app-actions-from-a-hook}

`self.hassette.app_handler` starts, stops and reloads apps by key, with `start_app()`, `stop_app()` and `reload_app()`. All three are async, as in `await self.hassette.app_handler.reload_app("presence")`. `reload_app()` leaves a stopped instance stopped, whether it was stopped by hand or never started, and only `start_app()` runs it. It tries a failed instance again. Each call returns once Hassette has finished the action. Hassette acts on one set of changes at a time, and waits for the hooks of every app it is starting or stopping.

A lifecycle hook that makes one of these calls would wait for itself, so the call raises [`AppActionFromHookError`][hassette.exceptions.AppActionFromHookError] at once. This covers every hook on this page, the `_sync` variants, and tasks a hook starts while it is still running. Event handlers and scheduled jobs can make the call.

A handler or job that stops its own app is cancelled partway through the call, when the app's tasks are cancelled. The stop still completes.

## Automatic Cleanup

After the shutdown hooks complete, Hassette cancels all bus subscriptions created via `self.bus`, all scheduled jobs created via `self.scheduler`, and all background tasks tracked by `self.task_bucket`. Manual unsubscription or job cancellation in `on_shutdown` is unnecessary.

Scheduled jobs stop starting new runs earlier, before the shutdown hooks run. [Jobs stop automatically when the app stops](../scheduler/management.md#jobs-stop-automatically-when-the-app-stops) covers what happens to a job that is due, queued, or running at that point.

!!! warning
    `initialize()` and `shutdown()` are the framework methods that run the hooks above in order, and `cleanup()` performs the automatic cleanup. An app never calls them on itself: `initialize()` or `shutdown()` called from the app's own hook, handler, job, or task raises [`LifecycleReentryError`][hassette.exceptions.LifecycleReentryError] and changes nothing. A handler, job, or task that raises it leaves the app running. A hook that lets it escape fails, as with any other exception. All three are marked `@final`, and overriding any of them raises [`CannotOverrideFinalError`][hassette.exceptions.CannotOverrideFinalError] at class load time. The `before_*`, `on_*`, and `after_*` hooks are the extension points.

To make an app stop reacting while it keeps running, call `cancel()` on its [subscriptions](../bus/index.md) and [`remove()`](../scheduler/management.md) on its jobs. To stop the app itself, use the web UI or [`hassette app stop`](../../cli/commands.md#hassette-app-stop-key).

## If `on_initialize` Fails

When `on_initialize` raises or times out, Hassette marks the app instance as failed and shuts it down. A timed-out `on_initialize` is cancelled, so `asyncio.CancelledError` is raised inside it at the `await` it was waiting on. The shutdown removes the bus subscriptions and scheduled jobs the instance registered, and cancels its `self.task_bucket` tasks.

The app's own shutdown hooks (`before_shutdown`, `on_shutdown`, `after_shutdown`) don't run after a failed initialization. Resources the app created itself stay open until Hassette restarts, such as an `aiohttp.ClientSession`, a third-party client, or an open file. The app closes them itself: a `try`/`except BaseException` around the steps after the resource is created closes it and re-raises.

```python
--8<-- "pages/core-concepts/apps/snippets/lifecycle_failed_init_cleanup.py"
```

The `except` block runs whether the subscription or `refresh` raised, or the startup timeout cancelled them. Catching `BaseException` rather than `Exception` matters for the timeout: the cancellation is an `asyncio.CancelledError`, which `except Exception` doesn't catch. The re-raise lets the error or cancellation finish, and the app is still marked failed. On a normal stop, `on_shutdown` closes the session instead.

The same applies to `after_initialize`: if it raises, the app is marked failed and its shutdown hooks are skipped. An app that overrides `after_initialize` needs the same `try`/`except` there.

!!! warning "Let the cancellation through"
    An `on_initialize` that catches `asyncio.CancelledError` without re-raising it, or a background task that ignores its cancellation, keeps running after Hassette gave up on it. Python can't stop a coroutine that refuses to be cancelled. Hassette then reports the instance as failed and [needing a restart](../../operating/index.md#instances-that-need-a-restart), and only restarting Hassette stops that work.

## When a Lifecycle Call Fails

Most apps never see this exception. It applies to an app that adds its own [`Resource`][hassette.resources.base.Resource] children with `self.add_child()`, such as a custom `Service`. [Internals](../../internals/index.md#required-and-optional-services) shows one. Awaiting another resource's `initialize()` raises [`ResourceFailedError`][hassette.exceptions.ResourceFailedError] when that initialization fails. A task that waits on a child resource the app added is one example. `shutdown()` raises it only when Hassette's own shutdown step fails. Failing shutdown hooks don't raise. Hassette has already logged the failure with its traceback by then. The exception carries `resource_name`, `operation` (`"initialize"` or `"shutdown"`), and `original`. `original` is the exception that actually failed. A failure that passes through several resources chains one `ResourceFailedError` per hop. `original` still names the root cause.

A resource can't be started while it is shutting down: `initialize()` raises `RuntimeError`. Restarting a resource takes two steps: awaiting its `shutdown()`, then its `initialize()`.

Wherever Hassette catches a `ResourceFailedError`, it logs one WARNING naming the failed resource. It doesn't log a second traceback. App code raises the underlying exception, not a `ResourceFailedError` of its own. One raised by app code is logged only as that one-line WARNING.

## Synchronous Lifecycle

??? note "`AppSync` lifecycle hooks"

    [`AppSync`][hassette.app.app.AppSync] is for apps that wrap blocking (non-async) third-party libraries. It provides `_sync`-suffixed variants of each hook. Hassette runs each variant in a thread pool via `task_bucket.run_in_thread`, so blocking calls do not stall the event loop. The `_sync` hooks are synchronous and cannot use `await`.

    | `App` (async) | `AppSync` (sync) |
    |---|---|
    | `before_initialize` | `before_initialize_sync` |
    | `on_initialize` | `on_initialize_sync` |
    | `after_initialize` | `after_initialize_sync` |
    | `before_shutdown` | `before_shutdown_sync` |
    | `on_shutdown` | `on_shutdown_sync` |
    | `after_shutdown` | `after_shutdown_sync` |

    The async hooks (`on_initialize`, `on_shutdown`, etc.) are marked `@final` on `AppSync` and delegate to the `_sync` variants via the thread pool. Overriding them raises [`CannotOverrideFinalError`][hassette.exceptions.CannotOverrideFinalError] at class load time.

    The API is async, and bus and scheduler registration must run on the event loop. The `.sync` facades provide synchronous access from `_sync` hooks: `self.bus.sync`, `self.scheduler.sync`, and `self.api.sync`.

    ```python
    --8<-- "pages/core-concepts/apps/snippets/lifecycle_sync.py"
    ```

## See Also

- [Apps overview](index.md): app structure and configuration
- [Task Bucket](task-bucket.md): background task lifecycle and shutdown behavior
- [`Bus`](../bus/index.md): handler registration in `on_initialize`
