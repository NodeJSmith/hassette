# Bus

The event bus delivers Home Assistant events (state changes, service calls, component loads) to any app handler that subscribes. It also delivers Hassette-internal events.

`self.bus` is available on every [App](../apps/index.md) instance. Hassette creates it at startup.

## Subscribing to Events

[`Bus`][hassette.bus.Bus] provides typed subscription methods for common event types. Each returns a [`Subscription`][hassette.bus.listeners.Subscription] handle — call `sub.cancel()` to unregister the handler.

Subscription methods are plain calls and take no `await`. Each returns the `Subscription` as soon as the listener is registered.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_basic_subscribe.py"
```

[`D`](dependency-injection.md) is `hassette.event_handling.dependencies`, a module of type annotations that tell Hassette what to extract from each event. [`states`][hassette.models.states] is `hassette.models.states`, typed state classes for each Home Assistant domain. `D.StateNew[states.BinarySensorState]` extracts the new state and passes it as a typed [`BinarySensorState`][hassette.models.states.binary_sensor.BinarySensorState]. The handler receives clean, typed data instead of a raw event dictionary. [Dependency Injection](dependency-injection.md) covers the full annotation reference.

`name=` is required on every subscription. Omitting it raises `TypeError`; passing an empty string raises `ListenerNameRequiredError` at call time. The name, app instance, and topic identify the listener in logs and across restarts. The monitoring UI and `hassette listener` show the handler's method name instead.

[Subscription Methods](methods.md) covers each method, its parameters, and compatible DI annotations.

## Matching Multiple Entities

`Subscription` methods accept glob patterns for entity matching.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_glob_patterns.py:glob_patterns"
```

`"light.*"` matches any entity in the `light` domain. `"sensor.bedroom_*"` matches sensors with a `bedroom_` prefix. The same patterns work for `domain` and `service` parameters on `on_call_service`.

!!! warning "Glob patterns do not match states or attributes"
    Glob patterns do not match attribute names, state values, or attribute values. Predicates (functions that decide whether to run the handler — see [Filtering](filtering.md)) handle those cases. Service data is the exception: a glob string in an `on_call_service(where={...})` mapping [matches as a glob](filtering.md#dict-filtering).

??? note "Synchronous usage (AppSync only)"
    `self.bus.sync` exposes a [`BusSyncFacade`][hassette.bus.sync.BusSyncFacade] that mirrors all subscription methods as blocking calls. It exists for [`AppSync`][hassette.app.app.AppSync] lifecycle hooks, which run in a worker thread outside the async event loop. The [Apps](../apps/index.md) page covers the `AppSync` pattern.

## Verify It's Working

Run `hassette listener --app <key>` to see registered listeners and invocation counts, where `<key>` is the app identifier from `hassette.toml` (e.g., `motion_lights`). Run `hassette log --app <key> --since 5m` to see handler log output. The [monitoring UI's](../../web-ui/index.md) app page shows each handler's runs and when it last ran.

## Next Steps

- [Writing Handlers](handlers.md): start here — handler signature patterns and choosing the right one
- [Subscription Methods](methods.md): full method reference, parameters, error handling, timeouts, and registration
- [Execution Modes](execution-modes.md): control what happens when a trigger fires while the handler is still running
- [Backpressure Policy](backpressure.md): control what a listener does when every dispatch slot is in use
- [Filtering & Predicates](filtering.md): predicates, conditions, and accessors for complex event matching
- [Dependency Injection](dependency-injection.md): the full `D.*` annotation reference and how Hassette resolves handler parameters
