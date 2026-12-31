# Apps Overview

An app is a Python class that reacts to Home Assistant events and controls devices. Each app has its own config, state, and a set of typed accessors — `self.bus`, `self.scheduler`, `self.api`, `self.states`, `self.store`, and `self.task_bucket` — for interacting with HA.

`self.store` keeps data across restarts as JSON, and every data method is `await`ed.

## Defining an App

Every app is a Python class that inherits from [`App`][hassette.app.app.App]. `App` manages handlers, scheduling, and the connection to Home Assistant. The `on_initialize` lifecycle hook runs at startup, before any events arrive.

```python
--8<-- "pages/core-concepts/apps/snippets/example_app.py"
```

!!! info "What's `D.StateNew[states.LightState]`?"
    That annotation is [dependency injection](../bus/dependency-injection.md). The handler declares what data it needs, and Hassette extracts and types it from the event automatically. The [Writing Handlers](../bus/handlers.md) page covers how it works. For now, just notice the pattern.

The example defines every method with `async def`. Bus and scheduler registration calls are plain calls with no `await`. API calls take `await`, and without it they never run (see [Call Services](#call-services) below). [Async Basics](../../migration/async-basics.md) explains why. Every subscription requires `name=`. The name identifies the listener in logs.

`self.logger` is a standard `logging.Logger` scoped to the app. Hassette creates it, so it needs no setup. Its level follows the app's `log_level` setting.

## Configuration

[`AppConfig`][hassette.app.app_config.AppConfig] loads and validates an app's settings from `hassette.toml` and environment variables. `hassette.toml` is Hassette's main configuration file; it registers each app and holds its config values ([Configuration](../configuration/index.md) covers where it lives). A subclass declares typed fields; Hassette populates them at startup.

```python
--8<-- "pages/core-concepts/apps/snippets/app_config_definition.py"
```

`self.app_config` on the app instance is typed as the declared subclass, so the IDE and Pyright know the exact shape.

### Environment Variables

`SettingsConfigDict(env_prefix="...")` scopes environment variable injection to a prefix, preventing collisions between multiple apps running in the same process.

```python
--8<-- "pages/core-concepts/apps/snippets/app_config_env_prefix.py"
```

With `env_prefix="MYAPP_"`, the field `api_key` reads from `MYAPP_API_KEY` when the app's config in `hassette.toml` doesn't set it. A field set in neither place falls back to its declared default. Required fields (no default) raise a validation error at startup if absent.

Declare every secret as `SecretStr`, as `api_key` is here. The web UI and the web API show an app's settings, values read from the environment included, and hide only [secret types](#secret-fields).

Choose a prefix that doesn't start with `HASSETTE__`. Hassette reads its own settings from variables with that prefix, using `__` to separate nested levels (`HASSETTE__LOGGING__LOG_LEVEL` is `[hassette.logging] log_level`). It [refuses to start](../configuration/index.md#unknown-keys) on a `HASSETTE__` name that matches none of its settings, so with `env_prefix="hassette__myapp_"` a variable like `HASSETTE__MYAPP_API_KEY` stops startup.

Hassette's own variables can still carry app config, through the app's entry in `hassette.toml`. `HASSETTE__APPS__<APP_KEY>__CONFIG__<FIELD>` overrides one `config` value for an app registered with a single `[hassette.apps.<APP_KEY>.config]` table: `HASSETTE__APPS__MY_MONITOR__CONFIG__LOCATION_NAME=Kitchen` sets `location_name` for a `my_monitor` app registered that way. Hassette reads that variable itself and passes the value to the app, so it works whatever the app's `env_prefix` is, as long as the app key is lowercase. Use it to override a value set in `hassette.toml` for one deployment; use the app's own prefix for values the app should read straight from the environment, such as secrets. See [App Configuration](configuration.md) for the TOML side.

Hassette refuses to start when such a variable targets an app with `[[hassette.apps.<APP_KEY>.config]]` blocks, even one block like the [TOML Registration](#toml-registration) example below. The error names the variable. No variable targets a single block, so per-instance values belong in `hassette.toml`.

### Base Fields

Every `AppConfig` includes four built-in fields. Three identify and log the app:

- `instance_name`: a required string that names one running instance of the app. It must be unique across the whole config and follow the [naming rules](configuration.md#instance-names).
- `log_level`: controls the logging verbosity for this app's logger. When not set, the app inherits the global `logging.apps` level from `[hassette.logging]` in `hassette.toml`.
- `framework_log_level`: controls the logging verbosity for the lines Hassette writes about this instance, leaving `log_level` alone. See [Per-App Log Levels](../../operating/log-levels.md#hassettes-lines-about-one-app).

The remaining one, `blocking_io_behavior`, overrides the global blocking-call setting for one app. See [Developer Settings](configuration.md#developer-settings).

The app's key from `hassette.toml` is not an `AppConfig` field. Hassette exposes it at runtime as `self.app_key`.

`AppConfig` allows arbitrary extra fields by default. A subclass can tighten this by setting `extra="forbid"` in its own `model_config`.

### Secret Fields

A field declared [`SecretStr`][pydantic.SecretStr] (or `SecretBytes`, or `Secret[...]`) is masked wherever Hassette surfaces the config — the dashboard Config tab shows `Set, hidden`, never the value. Masking follows the type, not the name or where the value came from: a `str` named `api_key` renders in full, even when it was read from an environment variable, while a `SecretStr` named anything renders masked. Marking a `str` field as a password in its JSON schema, with `format: "password"` or `writeOnly`, doesn't mask it.

Hassette masks a field only when its type can hold one of those secret types, directly or inside another type. It shows every other field, including one typed `Any` or with a custom class. It also shows a config key that the `AppConfig` doesn't declare. Reading the types takes the app's code. When Hassette hasn't loaded it, as with a disabled app that never started, it hides everything but on/off and empty values.

Inside a type that holds a secret, the other values stay readable in a plain `BaseModel`, a `list`, `set`, `tuple` or `dict` (or their `collections.abc` forms), and any of those made optional with `| None`. Anything else is hidden whole: a union of two or more types, a `RootModel`, `TypedDict`, dataclass, named tuple, `Json[...]`, a custom container, or a model that types its extra keys with `__pydantic_extra__`.

A key spelled like a declared secret field, or one of its aliases, is masked even inside a value that would otherwise be shown. So is a secret field's key written in the wrong case. On/off and empty values are never masked.

The rejected input is also left out of a config validation error, in the log and in the app's error message.

```python
--8<-- "pages/core-concepts/apps/snippets/app_config_secret.py"
```

App code reads the real value with `get_secret_value()`. The plaintext of a masked value stays server-side and never reaches the browser.

!!! warning "Only declared secrets are masked"
    A secret under a mistyped key appears in plain text. With `tokn` in the config file for a field named `token`, nothing marks the value as a secret. Correcting the key to match the `SecretStr` field masks it.

    Earlier versions masked fields whose name matched `token`, `password`, `secret`, and similar. That heuristic is removed — it missed names like `pat` or `connection_string` and gave false confidence. Type a field `SecretStr` to mask it.

### Setting Order and Descriptions

The dashboard's Config tab lists each field by its name in code, with the field's docstring or `description` under it. Fields that were set, and required ones, are listed under **Overrides**, and the rest under **Defaults**. Within each list, fields appear in declaration order, then the settings every app has. A field with a `ui.order` hint under `json_schema_extra` comes before the app's other fields in its list, lowest first.

```python
--8<-- "pages/core-concepts/apps/snippets/app_config_ui_metadata.py"
```

### TOML Registration

The `hassette.toml` file registers each app and supplies its config values. See [App Configuration](configuration.md) for the full reference.

```toml
--8<-- "pages/core-concepts/apps/snippets/app_config.toml"
```

The double brackets in `[[hassette.apps.my_monitor.config]]` are TOML's array-of-tables syntax. Each block creates one instance of the app. A second block runs the same class again with different values ([Multiple Instances](configuration.md#multiple-instances)).

## Dates and Times

`self.now()` returns the current time as a `ZonedDateTime` from the [`whenever`](https://whenever.readthedocs.io/en/latest/) library, which ships with Hassette — no separate install needed. All scheduler parameters, persistent storage examples, and custom state definitions use `whenever` types.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_whenever_dates.py:imports"
```

```python
--8<-- "pages/core-concepts/apps/snippets/apps_whenever_dates.py:usage"
```

`whenever` is always timezone-aware and immutable. Mixing naive and aware times is a type error that Pyright catches before the code runs. Python's stdlib `datetime` permits that class of mistake; `whenever` does not.

## What an App Can Do

### React to Events

[`self.bus`](../bus/index.md) subscribes to Home Assistant state changes, attribute changes, and service calls. The bus delivers each matching event to every registered handler.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_subscribe_state_change.py:subscribe_state_change"
```

See the [`Bus`](../bus/index.md) page for filtering, predicates, debounce, and throttle options.

### Schedule Jobs

[`self.scheduler`](../scheduler/index.md) runs functions on a schedule.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_run_hourly.py:run_hourly"
```

See the [`Scheduler`](../scheduler/index.md) page for triggers, job groups, and jitter.

### Read Entity States

[`self.states`](../states/index.md) provides instant access to the current state of any entity, without an API call.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_check_state.py:check_state"
```

`self.states.light` holds every entity in the `light` domain. Its keys accept the name after the dot, so `self.states.light["kitchen"]` reads `light.kitchen`.

`self.states` reads a local cache that Hassette keeps current from Home Assistant's state-change events. A lookup returns immediately, with no network call. `self.api` sends a request to Home Assistant on every call, so each call is awaited.

See the [States](../states/index.md) page for typed domain access and custom state models.

### Call Services

[`self.api`](../api/index.md) calls Home Assistant REST and WebSocket services.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_call_service.py:call_service"
```

!!! warning "Forgetting `await` on API calls"
    Every `self.api.*` method is a coroutine and takes `await`. Without `await`, `self.api.call_service(...)` returns a coroutine object and calls no service. The call site raises no error. Python logs `RuntimeWarning: coroutine '...' was never awaited` at garbage collection, which is easy to miss. An API call with no effect may lack `await`. [Pyright](../../troubleshooting.md#enabling-pyright) flags it as the code is typed.

See the [API](../api/index.md) page for state access, entity management, and more.

### Persist Data

[`self.store`](../store/index.md) stores values that survive app restarts. It's scoped to the app instance and stores values as JSON, and every read and write is `await`ed.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_store_counter.py:store_counter"
```

See the [App Store](../store/index.md) page for what can be stored, how reads come back, and TTL.

### Run Background Work

[`self.task_bucket`](task-bucket.md) spawns fire-and-forget coroutines and offloads blocking calls to a thread pool. All tracked tasks cancel automatically on shutdown.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_task_bucket.py:spawn"
```

See the [Task Bucket](task-bucket.md) page for `run_in_thread`, `make_async_adapter`, and cross-thread communication.

### Declare Buttons, Switches and Sensors

[`self.integration`](integration-entities.md) declares Home Assistant entities that belong to the app instance: a button that runs a handler, a switch the app controls, a sensor the app sets, a binary sensor the app turns on and off. They need the [Hassette integration](../../getting-started/home-assistant-integration.md).

## Restricting Which Apps Run

`hassette run --app <key>` starts Hassette with only the named app. Every other enabled app is excluded and reports status `blocked` — shown as [`BLOCKED`](../../web-ui/manage-apps.md) in the web UI and listed by [`hassette app`](../../cli/commands.md#hassette-app). Disabled apps remain `disabled`. A startup log line names the apps that will run. The key is the `[hassette.apps.<key>]` section name from `hassette.toml`.

```bash
hassette run --app kitchen_lights
```

Repeat the flag, or pass a comma-separated list, to isolate more than one app:

```bash
hassette run --app kitchen_lights --app porch_motion
hassette run --app kitchen_lights,porch_motion
```

Nothing in the source changes, so there is nothing to remember to remove before deploying. The flag is honored in production mode as well — typing it is an explicit choice, made once, for one process. A key that matches no enabled app is reported as an error and matches nothing, so a typo starts no apps rather than silently starting all of them.

`only_apps = ["kitchen_lights"]` under `[hassette]` in `hassette.toml` does the same, and a [config reload](../configuration/index.md#what-a-reload-applies) applies an edit to it.

## Broadcasting Between Apps

[`self.bus.emit()`](../bus/index.md) broadcasts an in-process event to all apps subscribed to a given topic. The event never reaches Home Assistant and is not persisted across restarts.

`self.bus.on(topic=...)` subscribes to a named topic. [`D.EventData[T]`](../bus/dependency-injection.md) follows the same dependency injection pattern as `D.StateNew` — replace `T` with the payload class, so `D.EventData[LightsSyncedData]` delivers the payload as a `LightsSyncedData` object.

```python
--8<-- "pages/core-concepts/apps/snippets/apps_bus_emit.py:sender"
```

```python
--8<-- "pages/core-concepts/apps/snippets/apps_bus_emit.py:receiver"
```

!!! note "Self-delivery"
    An app that both emits and subscribes on the same topic receives its own events. To filter self-emitted events, include a `source` field on the emitted dataclass (as `LightsSyncedData` does above) and guard in the handler: `if data.source == self.instance_name: return`. `self.instance_name` is shorthand for `self.app_config.instance_name`.

## Synchronous Apps

[`AppSync`][hassette.app.app.AppSync] runs automations written without `async`/`await`. Hassette executes the app's lifecycle hooks in a thread pool so blocking code does not stall the event loop. The bus, scheduler, and API expose synchronous facades via `.sync` (`self.bus.sync`, `self.scheduler.sync`, `self.api.sync`), so registrations and calls work without `await`. Registering directly on `self.bus` or `self.scheduler` from a sync hook or handler raises `RuntimeError`. The `.sync` facade handles that case. Entity objects from `self.api.sync.get_entity(...)` expose the same pattern. `entity.sync` returns a typed domain facade — a `CoverEntitySyncFacade`, `ClimateEntitySyncFacade`, and so on. The facade makes every domain action callable without `await`: `cover.sync.set_cover_position(position=60)`, `climate.sync.set_temperature(temperature=21.0)`. See [API Methods](../api/methods.md#entity-sync-facades-appsync-only) for the full facade reference.

`AppSync` fits apps built on blocking libraries and migrations from synchronous frameworks. Prefer async `App` for new code. See [Lifecycle](lifecycle.md#synchronous-lifecycle) for the sync hook details and a full example.

## Next Steps

- **[Lifecycle](lifecycle.md)**: `on_initialize`, `on_shutdown`, and automatic resource cleanup.
- **[Task Bucket](task-bucket.md)**: background tasks, thread offloading, and cross-thread communication.
- **[Buttons, Switches and Sensors](integration-entities.md)**: Home Assistant entities an app declares and controls.
