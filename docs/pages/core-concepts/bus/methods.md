# Subscription Methods

[`Bus`][hassette.bus.Bus] provides typed subscription methods for each event category Home Assistant and Hassette emit. Each method returns a [`Subscription`][hassette.bus.listeners.Subscription] handle. Calling `sub.cancel()` removes the listener. Cancelling cancels a handler run already in flight without waiting for it to unwind, so the handler's cleanup can still be running after `cancel()` returns. A `parallel` listener's run in flight isn't cancelled and runs to completion.

Registration methods are plain calls, not coroutines, and take no `await`. Awaiting one raises `TypeError`. See [Registration](#registration) for what the call guarantees. [`wait_for`](#wait_fortopic) is the exception and is still `async`.

When a handler never fires, [`hassette listener --app <key>`](../../cli/commands.md#hassette-listener) lists each registered listener. A registered listener appears as a row naming its app, target entity or event, and handler:

```console
$ hassette listener --app bus_handler_app
┏━━━━┳━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━┳━━━━━━┳━━━━━┳━━━━━━┓
┃ ID ┃ App              ┃ Target                    ┃ Kind       ┃ Handler              ┃ Total ┃ OK ┃ Fail ┃ Avg ┃ Last ┃
┡━━━━╇━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━╇━━━━━━╇━━━━━╇━━━━━━┩
│ 10 │ bus_handler_app  │ light.kitchen_main        │ state_cha… │ on_light_change      │ 0     │ 0  │ 0    │ 0ms │      │
└────┴──────────────────┴───────────────────────────┴────────────┴──────────────────────┴───────┴────┴──────┴─────┴──────┘
```

A missing row can also mean its write is still pending or failed (see [Registration IDs and telemetry rows](../../operating/index.md#registration-ids-and-telemetry-rows)).

## Shared Parameters

Every subscription method accepts these parameters. Individual method tables below list only method-specific parameters.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `handler` | `HandlerType` | — | The function called when the event matches. See [Writing Handlers](handlers.md). |
| `name` | `str` | — | Required. Identifies this listener in logs and across restarts. Must be unique per app instance and topic. Omitting it raises `TypeError` (no default value). An empty string raises `ListenerNameRequiredError`. |
| `on_error` | `BusErrorHandlerType \| None` | `None` | Per-listener error handler. Overrides the app-level handler set via [`bus.on_error()`](#app-level-handler). See [Per-registration handler](#per-registration-handler). |
| `timeout` | `float \| None` | `None` | Per-listener timeout in seconds. If the handler runs longer, it is cancelled. `None` inherits `event_handler_timeout_seconds` from [`hassette.toml`](../configuration/index.md). |
| `timeout_disabled` | `bool` | `False` | Disables timeout enforcement for this listener regardless of config. |
| `debounce` | `float \| None` | `None` | Delays the handler until events have been quiet for N seconds. Each new event that passes this subscription's filters resets the timer; events it filters out, such as an `"on"` event on a `changed_to="off"` subscription, do not. To wait for a state to hold, use `duration` on `on_state_change` or `on_attribute_change`. |
| `throttle` | `float \| None` | `None` | Limits the handler to one invocation per N seconds. Events during the cooldown are dropped. |
| `once` | `bool` | `False` | Fires the handler exactly once, then cancels the subscription. |
| `kwargs` | `Mapping \| None` | `None` | Keyword arguments passed to the handler at invocation time. |
| `if_exists` | `"error"` \| `"skip"` \| `"replace"` | `"error"` | Behavior when a listener with the same name and topic already exists. See [Idempotent Registration](#idempotent-registration). |
| `mode` | `"single"` \| `"restart"` \| `"queued"` \| `"parallel"` \| `None` | `None`: `single` for app listeners | Overlap behavior when a trigger fires while the handler is still running. See [Execution Modes](execution-modes.md). |
| `backpressure` | `"block"` \| `"drop_newest"` | `"block"` | Behavior when all dispatch slots are busy. `"block"` waits for a slot; `"drop_newest"` skips the event. |

`debounce`, `throttle`, and `once` are mutually exclusive. Combining any two raises `ValueError`.

## Helper Modules: `D`, `C`, and `P`

Three short-named modules from `hassette` appear throughout this page. Each covers one job:

- `C` (conditions) tests a single value: `C.Increased()` matches a rising number, `C.Comparison(">", 25)` matches values above 25.
- `P` (predicates) tests a whole event and plugs into `where=`: `P.StateTo("on")` matches events whose new state is `"on"`.
- `D` (dependency injection) annotates handler parameters so Hassette extracts that part of the event for the handler. See [Dependency Injection](dependency-injection.md).

All three import together: `from hassette import C, D, P`. [Filtering & Predicates](filtering.md) covers `C` and `P` in depth.

## `on_state_change(entity_id)`

Fires when a Home Assistant entity's state changes. `entity_id` accepts glob patterns (`"light.*kitchen*"`).

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_state_change.py:basic"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Entity ID or glob pattern to match. |
| `changed` | `bool \| ComparisonCondition` | not set (acts as `True`) | `True` fires only when the state value changes. `False` fires on attribute-only updates too. A [`ComparisonCondition`](filtering.md) (e.g., `C.Increased()`) compares old and new values. Left unset, it filters like `True`, but the events it drops aren't recorded as [near-misses](filtering.md#near-misses); pass `changed=True` to record them. |
| `changed_from` | `ChangeType` | not set | Filters on the previous state value. Accepts a literal (`"on"`, `True`, `20`), a callable that takes the value and returns `bool`, or a single-value `C.*` condition such as `C.IsIn` or `C.Comparison`. Two-value conditions like `C.Increased()` compare old and new values and belong in `changed`. |
| `changed_to` | `ChangeType` | not set | Filters on the new state value. Accepts the same forms as `changed_from`. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates applied after value filters. See [Filtering & Predicates](filtering.md). |
| `immediate` | `bool` | `False` | Fires with the current state on registration, then on every subsequent change. Not supported with glob patterns. |
| `duration` | `float \| None` | `None` | Fires only after the state has held for N seconds continuously. Not supported with glob patterns. |

Home Assistant sends state values as strings. A string literal passed to `changed_from` or `changed_to` compares exactly, so `changed_to="on"` matches only `"on"`. A bool or number literal converts the state to the literal's type first, so `changed_to=True` matches `"on"` and `changed_to=20` matches `"20.0"`. A state that can't be converted, such as `"unavailable"`, doesn't match. Wrap the literal in `C.Exact` to compare without conversion. See [Literal coercion](predicate-reference.md#literal-coercion).

`immediate=True` and `duration` both raise `ValueError` when `entity_id` contains glob characters.

**Compatible [DI annotations](dependency-injection.md)**

Annotating a handler parameter with one of these [`D`](#helper-modules-d-c-and-p) types makes Hassette extract and convert that piece of the event automatically. Each method section below lists the annotations its events support.

| Annotation | Provides |
|---|---|
| `D.StateNew[T]` | New state object, converted to type `T`. Raises if absent. |
| `D.StateOld[T]` | Previous state object, converted to type `T`. Raises if absent. |
| `D.MaybeStateNew[T]` | New state object or `None` if not present. |
| `D.MaybeStateOld[T]` | Previous state object or `None` if not present. |
| `D.EntityId` | Entity ID string. Raises if absent. |
| `D.MaybeEntityId` | Entity ID string, or the falsy [`MISSING_VALUE`](dependency-injection.md#identity-extractors). Test it with `if entity_id:`. |
| `D.EntityIds` | The entity ID in a list. Useful for service calls, which can target several. |
| `D.Domain` | Domain string (e.g., `"light"`). Raises if absent. |
| `D.MaybeDomain` | Domain string, or the falsy `MISSING_VALUE`. |
| `D.TypedStateChangeEvent[T]` | Full event with new/old states converted to type `T`. |
| `D.EventContext` | HA event context (user_id, parent_id, etc.). |

Fire with the current value on registration, then on each subsequent change:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_state_change.py:immediate"
```

Fire only after the state has held for a set duration:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_state_change.py:duration"
```

Fire on every change whose new value matches, here any reading above 25:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_state_change.py:changed_to"
```

## `on_attribute_change(entity_id, attr)`

Fires when a specific attribute of an entity changes. `entity_id` accepts glob patterns.

!!! warning "`attr` does not support glob patterns"
    The `attr` parameter matches a single attribute name exactly. Glob characters in `attr` are treated as literal characters, not patterns. [Predicates](filtering.md) handle multi-attribute matching.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_attribute_change.py:basic"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Entity ID or glob pattern to match. |
| `attr` | `str` | — | Attribute name to monitor (e.g., `"volume_level"`). |
| `changed` | `bool \| ComparisonCondition` | not set (acts as `True`) | `True` fires only when the attribute value changes. `False` fires on any state event for the entity. Left unset, it filters like `True` without recording [near-misses](filtering.md#near-misses). |
| `changed_from` | `ChangeType` | not set | Filters on the previous attribute value. Accepts the same forms as `on_state_change`'s `changed_from`. |
| `changed_to` | `ChangeType` | not set | Filters on the new attribute value. Accepts the same forms as `changed_from`. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |
| `immediate` | `bool` | `False` | Fires with the current attribute value on registration. Not supported with glob patterns. |
| `duration` | `float \| None` | `None` | Fires only after the attribute has held the value for N seconds. Not supported with glob patterns. |

`changed_from` and `changed_to` compare the **attribute value**, not the entity's main state string.

`changed=False` fires on every state event for the entity, even when the monitored attribute did not change. `on_state_change` with `changed=False` provides that broader behavior.

**Compatible [DI annotations](dependency-injection.md)**

Same as [`on_state_change`](#on_state_changeentity_id).

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_attribute_change.py:changed_from_to"
```

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_attribute_change.py:immediate"
```

## `on_call_service(domain, service)`

Fires when Home Assistant calls a service.

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/non_state_call_service.py"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `domain` | `str \| None` | `None` | Service domain to match (e.g., `"light"`). `None` matches all domains. |
| `service` | `str \| None` | `None` | Service name to match (e.g., `"turn_on"`). `None` matches all services in the domain. |
| `where` | `Predicate \| Sequence[Predicate] \| Mapping[str, ChangeType] \| None` | `None` | Additional predicates, or a dict for service data matching. |

`where=` accepts a plain `dict` mapping service data fields to expected values. `{"entity_id": "light.kitchen"}` matches only calls targeting `light.kitchen`, alone or among other entities. A call that reaches the light through an area, device, label or `entity_id: all` doesn't match, because the event doesn't list the entities. This dict form is unique to `on_call_service`. `on_service_registered` does not support it.

No `changed`, `changed_from`, `changed_to`, `immediate`, or `duration` parameters.

**Compatible [DI annotations](dependency-injection.md)**

| Annotation | Provides |
|---|---|
| `D.EntityIds` | Every ID in the call's `entity_id`, as a list. Entities reached through an area, device or label aren't listed. Raises if the call has no `entity_id`. |
| `D.EntityId` | The one entity ID the call targets. Raises if absent, or if the call targets several. |
| `D.MaybeEntityId` | The one entity ID, or the falsy `MISSING_VALUE`. Raises if the call targets several. |
| `D.EventContext` | HA event context. |

## `on_service_registered(domain, service)`

Fires when Home Assistant registers a new service. Same parameter shape as `on_call_service`, with one difference. `where=` accepts only predicates, not a dict.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `domain` | `str \| None` | `None` | Domain to match. |
| `service` | `str \| None` | `None` | Service name to match. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |

## `on_component_loaded(component)`

Fires when Home Assistant finishes loading a component.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `component` | `str \| None` | `None` | Component name to match (e.g., `"light"`). `None` matches all components. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |

## `on_hassette_message(message)`

Fires when Home Assistant's `hassette.send` action sends a message. The action comes from the [Hassette integration](../../getting-started/home-assistant-integration.md#send-messages-to-your-apps), and each message carries a `name` and a `data` mapping.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_hassette_message.py:subscribe"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `message` | `str \| None` | `None` | Message name to match (e.g., `"tracker_done"`). `None` matches every message. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |

The filter is `message`, not `name`, because `name=` already names the listener.

**Compatible [DI annotations](dependency-injection.md)**

| Annotation | Provides |
|---|---|
| `D.MessageData[T]` | The message's `data`, validated into `T` (a pydantic model or dataclass). Invalid data skips the handler. |
| `D.EventContext` | HA event context. |

A message sent without `data` validates `{}`, so fields with defaults pass and a required field skips the handler. The handler can also take the whole [`HassetteMessageEvent`][hassette.events.hass.hass.HassetteMessageEvent]. Its `payload.data` has typed `name` and `data` attributes.

## Home Assistant Lifecycle Methods

Three shorthands cover Home Assistant starting, stopping, and restarting.

| Method | Equivalent |
|---|---|
| `on_homeassistant_start(handler, ...)` | `on(topic=Topic.HASS_EVENT_HOMEASSISTANT_STARTED, ...)` |
| `on_homeassistant_stop(handler, ...)` | `on_call_service("homeassistant", "stop", ...)` |
| `on_homeassistant_restart(handler, ...)` | `on_call_service("homeassistant", "restart", ...)` |

All three accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters).

`on_homeassistant_start` runs its handler when HA finishes starting and Hassette saw it happen. The event has empty `payload.data`. The handler does not run when:

- Hassette reconnects after HA has already finished starting. Under the [Home Assistant add-on](../../getting-started/addon/index.md) that is always the case, because the add-on can't connect until HA is running.
- Hassette starts at the same time as HA. Apps load after HA is ready, so they miss the event.

For work that must happen after every restart, use [`on_websocket_connected`](#on_websocket_connected-and-on_websocket_disconnected), which runs on every reconnect, and `on_initialize` for the first connection.

`on_homeassistant_stop` and `on_homeassistant_restart` match the `homeassistant.stop` and `homeassistant.restart` service calls, so their events are `CallServiceEvent`s. Stopping HA another way, such as restarting its container, calls no service and runs neither.

## `on(topic)`

Subscribes to any raw event topic string.

`Topic` (`from hassette import Topic`) is an enum of Hassette's internal and Home Assistant event topic strings — pass a member instead of hand-typing the string it holds.

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/non_state_raw_topic.py"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `topic` | `str` | — | The event topic to subscribe to: an exact topic string or a glob pattern, such as `"hass.event.state_changed.light.*"`. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |

`on()` does not support `immediate`, `duration`, `changed`, `changed_from`, or `changed_to`. All shared timing parameters (`debounce`, `throttle`, `once`, `timeout`, `timeout_disabled`) are accepted.

## `wait_for(topic)`

Suspends the calling coroutine until an event matching `topic` and `where` is dispatched, then returns that event. Every other registration method returns a `Subscription` and requires a handler function; `wait_for` returns the matched `Event` directly and needs no handler — it's the primitive for sequential automation logic, not for a standing subscription.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/wait_for.py:basic"
```

Entity-scoped state topics append the entity ID to `Topic.HASS_EVENT_STATE_CHANGED`. Since `Topic` is a `StrEnum`, `f"{Topic.HASS_EVENT_STATE_CHANGED!s}.light.kitchen"` interpolates as `"hass.event.state_changed.light.kitchen"` — building the exact topic string `wait_for` matches against.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `topic` | `str` | — | The exact event topic string to match. Glob patterns work the same as `on()`. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates applied to each candidate event. |
| `timeout` | `float \| None` | — | Mandatory. Seconds to wait before raising `asyncio.TimeoutError`. Pass `None` for no timeout — the wait persists until a match or listener removal. |
| `name` | `str \| None` | `None` | Optional. When omitted, an auto-generated name (`_wait_for_<hex id>`) is used for the underlying listener registration. |

Returns the matching `Event[Any]`.

Raises `asyncio.TimeoutError` when no matching event arrives within `timeout` seconds. Raises `asyncio.CancelledError` when the underlying listener is removed before a match — Bus shutdown, or an explicit `Subscription.cancel()` reaching the same registration.

`wait_for` only matches events dispatched after it starts running, either awaited directly or scheduled with `asyncio.create_task`. An entity that already reports the target value when `wait_for` starts does not resolve the wait — only a subsequent event does. [`self.states.get()`](../states/index.md#direct-entity-access) reads an entity's current state from Hassette's local cache, which covers the "already true" case; call it first when "already true or wait" is the desired behavior.

Unlike the other registration methods, `wait_for` is `async` and must be awaited. Without `await`, the call returns a coroutine instead of an `Event`, and Python logs `coroutine was never awaited` when it's garbage-collected.

!!! warning "`wait_for` holds resources for the entire wait — prefer a finite `timeout`"
    Nothing caps how many handlers can wait at once. A `mode="parallel"` handler starts another wait each time it fires, so waits pile up when the target event never comes. With `timeout=None`, a wait the handler is awaiting lasts until the handler's own [timeout](#shared-parameters) cancels it. Hassette logs a WARNING when many waits are pending.

    From sync code, always use a finite `timeout`. `self.bus.sync.wait_for` holds one of a small number of worker threads. Once every thread is waiting, event delivery can stop, including the events the waits need.

### Composition Recipes

`wait_for` composes with `self.api.call_service()` to write automations that wait for a physical effect before moving on. Two patterns cover most cases.

#### Arm before fire

The `wait_for` task starts *before* the service call, then the caller awaits it after:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/wait_for.py:arm_before_fire"
```

The ordering matters: the listener exists before Home Assistant can answer the call, so a fast response isn't missed.

#### Confirm started, then wait for idle

Media players and similar entities are idle most of the time. An update that still reports `"idle"` can arrive just after `media_play`, so a single wait for idle can end before playback starts.

Use two waits: confirm the entity left idle, then wait for it to return.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/wait_for.py:two_stage"
```

The first wait, `~P.StateTo("idle")`, matches anything other than idle and is armed before the service call.

## App and Connection Events

### `on_app_state_changed` and shorthands

`on_app_state_changed` fires when any app instance transitions to a new [`ResourceStatus`][hassette.ResourceStatus]. An instance reports `STARTING` when its initialization begins, then `RUNNING`, `STOPPING`, `STOPPED` or `FAILED`. The handler can take the whole event as `event: HassetteAppStateEvent` (from `hassette.events`). Its `event.payload.data` holds `app_key`, `instance_name`, `status` and `previous_status`. When a `FAILED` instance can't be started again until Hassette restarts, its `needs_restart` holds the reason. Two shorthands cover the most common cases.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_app_events.py:app_state_changed"
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `app_key` | `str \| None` | `None` | Filters to a specific app (the identifier from [`hassette.toml`](../configuration/index.md)). `None` matches all apps. |
| `status` | `ResourceStatus \| None` | `None` | Filters to a specific status. `None` matches all status transitions. |
| `where` | `Predicate \| Sequence[Predicate] \| None` | `None` | Additional predicates. |

`on_app_running(app_key=...)` delegates to `on_app_state_changed(status=ResourceStatus.RUNNING)`.
`on_app_stopping(app_key=...)` delegates to `on_app_state_changed(status=ResourceStatus.STOPPING)`.

An app's handler for its own `STOPPING` event may be cancelled partway or never start. An app's own cleanup belongs in [`on_shutdown`](../apps/lifecycle.md#shutdown). Subscribing to `STOPPING` suits watching other apps.

### `on_websocket_connected` and `on_websocket_disconnected`

Fire when the Hassette WebSocket connection to Home Assistant opens or closes. `websocket_connected` means a connection was established, not that it is still up. Every `websocket_disconnected` follows its own `websocket_connected`.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_app_events.py:websocket"
```

Both methods accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters).

### `on_hassette_service_status` and shorthands

`on_hassette_service_status` fires when a Hassette background service (WebSocket, database, bus, scheduler) transitions to a new [`ResourceStatus`][hassette.ResourceStatus]. It also fires for apps, and for the bus, scheduler and other parts that each app has of its own. `event.payload.data.top_level` is `True` only for Hassette's own services, so filter on it to ignore the rest. The WebSocket service also sends a `RUNNING` event each time its connection status changes, including when the connection drops. To track the connection, use [`on_websocket_connected` and `on_websocket_disconnected`](#on_websocket_connected-and-on_websocket_disconnected).

Nothing restarts a failed service in-process. A required service's failure stops Hassette, so a [supervisor](../../operating/index.md#health-and-supervisors) can restart it. An optional service stays down until Hassette restarts or the app that owns it reloads. This method exists for apps that pause work or alert when a service goes down. Three shorthands cover the common cases: `on_hassette_service_failed` (status `FAILED`), `on_hassette_service_crashed` (status `CRASHED`), and `on_hassette_service_started` (status `RUNNING`).

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_service_events.py:service"
```

All four accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters).

A service reports `FAILED` when its startup, a shutdown hook, or its `serve()` method (the loop that does the service's ongoing work) fails. It reports `CRASHED` when a [`FatalError`][hassette.exceptions.FatalError] escapes `serve()`. A required service's failure ends the process, so a handler for it may not get to run. [Service States](../../internals/index.md#service-states) has the full state diagram.

## Error Handling

### App-level handler

`bus.on_error(handler)` registers a fallback called when any listener on the bus raises — either in the handler itself or in a `where=` predicate. This call is synchronous — no `await` needed. The handler receives a [`BusErrorContext`][hassette.bus.error_context.BusErrorContext].

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/bus_error_handler_app.py"
```

### Per-registration handler

`on_error=` on a registration overrides the app-level fallback for that listener only. Every registration method that takes a `handler` accepts it, including the lifecycle, app-state, WebSocket, and service-status shorthands.

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/bus_error_handler_per_reg.py"
```

**`BusErrorContext` fields**

| Field | Type | Description |
|---|---|---|
| `exception` | `BaseException` | The raised exception, with `__traceback__` chain intact. |
| `traceback` | `str` | Full formatted traceback string. Always non-empty. |
| `topic` | `str` | The topic the event matched on. For a glob subscription this is normally the concrete topic, such as `hass.event.state_changed.light.kitchen_main`, not the registered pattern. |
| `listener_name` | `str` | Human-readable listener identity string. |
| `event` | `Event[Any]` | The event being processed when the exception occurred. |
| `execution_id` | `str \| None` | UUIDv7 identifying the execution that failed, or `None`. |

!!! warning "An error handler may not run during shutdown"
    If a handler fails while the app is stopping, its error handler can be cancelled or skipped, though the failure is still logged. [Error handlers during shutdown](../apps/task-bucket.md#error-handlers-during-shutdown) covers when each happens and where to put shutdown-time alerting instead.

## Timeout Configuration

`timeout=` overrides the global `event_handler_timeout_seconds` for a single listener. `timeout_disabled=True` removes timeout enforcement entirely for that listener.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_timeouts.py"
```

The global default comes from `event_handler_timeout_seconds` in `hassette.toml`. A listener with `timeout=None` (the default) inherits that value. Setting `timeout=30.0` overrides the global only for that listener. Other listeners are unaffected.

`timeout_disabled=True` is appropriate for handlers that legitimately run longer than the global limit. A backup job triggered by a boolean is a typical case. `timeout=` is appropriate when a specific handler needs a tighter or looser bound than the global.

## Registration

### `name=` requirement

Every registration method requires `name=`. The parameter has no default, so omitting it raises Python's `TypeError`. Passing an empty string raises `ListenerNameRequiredError` at call time. [`wait_for`](#wait_fortopic) is the exception — its `name` is optional.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_registration_identity.py:registration_identity"
```

The `name` forms a natural key together with the app identifier, instance name, and topic. The instance name tells apart [multiple instances](../apps/configuration.md#multiple-instances) of one app class, each configured by its own `[[hassette.apps.<key>.config]]` block. After a restart, the same name and topic continue the same listener's history. [Idempotent registration](#idempotent-registration) covers what happens when a name is used twice.

### Synchronous completion

Registration is complete when the call returns: the listener is routing events, and `sub.listener.db_id` is set. The listener's row in Hassette's database is written afterwards, so it may not be on disk yet; see [Registration IDs and telemetry rows](../../operating/index.md#registration-ids-and-telemetry-rows).

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/bus_subscription_patterns.py:db_id_on_return"
```

### Cancel-then-resubscribe

Cancelling a subscription and registering a new one is deterministic. The old handler is removed before the new registration begins. No overlap, no gap.

```python
--8<-- "pages/core-concepts/bus/snippets/handlers/bus_subscription_patterns.py:resubscribe"
```

### Idempotent registration

Listener names must be unique per app instance and topic. Registering a second listener with the same name and topic raises `DuplicateListenerError` by default. The `if_exists` parameter controls this behavior.

| Value | Behavior |
|---|---|
| `"error"` (default) | Raises `DuplicateListenerError` when a listener with the same name and topic already exists. |
| `"skip"` | Returns the existing subscription when the new registration's configuration matches. Raises `ValueError` naming the changed fields when it differs. The returned subscription is shared, so cancelling it removes the listener for every holder. |
| `"replace"` | Cancels the existing listener and registers the new one. The new configuration does not need to match the old one. |

`if_exists` matters when one running app instance can register the same listener more than once, such as from a method called repeatedly. A reload doesn't need it: the reloaded app starts with no listeners.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_idempotent_registration.py:idempotent_registration"
```

`"skip"` works when the listener configuration is the same on every call. `"replace"` is the right choice when the handler, filter, or timing options may change between calls.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_idempotent_registration.py:replace_registration"
```

Names are per topic: the same name on a different topic is a different listener. Scheduler job names are unique across all of an app instance's jobs.

!!! note "A fresh lambda never matches under `skip`"
    Lambdas and closures compare by identity, so re-registering the same filter built from a fresh lambda raises under `if_exists="skip"`. Use a named function, a built-in predicate (from `P.*`), or `if_exists="replace"`.

## See Also

- [Writing Handlers](handlers.md): handler signature patterns and DI annotation usage
- [Filtering & Predicates](filtering.md): `where=`, `P.*` predicates, and `C.*` conditions
- [Dependency Injection](dependency-injection.md): full `D.*` annotation reference
- [Bus Overview](index.md): bus overview and getting started
