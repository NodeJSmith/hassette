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

A missing row doesn't prove the registration never ran. The row can still be pending, or missing because its write failed or was skipped, which Hassette logs as a framework ERROR. See [Registration IDs and telemetry rows](../../operating/index.md#registration-ids-and-telemetry-rows).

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
| `D.MaybeEntityId` | Entity ID string or missing-value sentinel. |
| `D.EntityIds` | The entity ID in a list. Useful for service calls, which can target several. |
| `D.Domain` | Domain string (e.g., `"light"`). Raises if absent. |
| `D.MaybeDomain` | Domain string or missing-value sentinel. |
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

Fire only on a specific state transition:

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

`changed_from` and `changed_to` compare the **attribute value**, not the entity's main state string. They accept the same forms as in `on_state_change`, with the same [literal coercion](predicate-reference.md#literal-coercion): a string literal compares exactly, a bool or number literal converts a string attribute value first, and `C.Exact` opts out.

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
| `D.MaybeEntityId` | The one entity ID, or missing-value sentinel. Raises if the call targets several. |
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

All three accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters) (`debounce`, `throttle`, `once`, `timeout`, `timeout_disabled`, `mode`, `backpressure`, `if_exists`).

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

`on()` does not support `immediate`, `duration`, `changed`, `changed_from`, or `changed_to`. All shared timing parameters (`debounce`, `throttle`, `once`, `timeout`, `timeout_disabled`) are accepted. Internal topics used by Hassette shorthands (WebSocket events, app state events) are also accessible via `on()` for raw topic access.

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

`wait_for` only matches events dispatched *after* the call is awaited. An entity that already reports the target value when `wait_for` starts does not resolve the wait — only a subsequent event does. [`self.states.get()`](../states/index.md#direct-entity-access) reads an entity's current state from Hassette's local cache, which covers the "already true" case; call it first when "already true or wait" is the desired behavior.

Unlike the other registration methods, `wait_for` is `async` and must be awaited. Without `await`, the call returns a coroutine instead of an `Event`, and Python logs `coroutine was never awaited` when it's garbage-collected.

!!! warning "`wait_for` holds resources for the entire wait — prefer a finite `timeout`"
    A pending `wait_for` ties up shared resources until it resolves, times out, or is cancelled. Three cases matter:

    - **Memory.** A handler waiting in `wait_for` doesn't count toward `max_concurrent_dispatches`, so nothing caps how many can wait. A `mode="parallel"` handler starts another wait each time its event fires, so waits pile up when the target event never comes. With `timeout=None`, a wait the handler is awaiting lasts until the handler's own [timeout](#shared-parameters) (10 minutes by default) cancels it, and a wait in a task the handler no longer awaits lasts until a match or app shutdown. A short `timeout` clears them sooner. Hassette logs a WARNING when many waits are pending.
    - **Sync worker threads.** `self.bus.sync.wait_for(topic, timeout=None)` pins one of the small, fixed `SyncExecutor` pool threads. The thread stays pinned until an event matches or the listener is removed, for example at app shutdown. Once every thread is waiting, new non-async handlers pile up behind them and can stop event delivery, including the events the waits need. Always use a finite `timeout` from sync code.
    - **Shutdown race.** `wait_for` registers its listener when its task first runs. If `remove_all_listeners()` runs before that task has run, the listener misses the sweep. The wait then stays pending until it times out or a later step of the app's shutdown cancels the task. The window is extremely narrow in practice.

### Composition Recipes

`wait_for` composes with `self.api.call_service()` to write automations that wait for a physical effect before moving on. Two patterns cover most cases.

#### Arm before fire

The `wait_for` task starts *before* the service call, then the caller awaits it after:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/wait_for.py:arm_before_fire"
```

The ordering matters. `asyncio.create_task` schedules `wait_for`, which registers its listener synchronously the first time its task runs. That first run is already queued on the event loop when `call_service` sends its message, so the listener exists before Home Assistant's reply or the triggering event can be dispatched.

#### Confirm started, then wait for idle

Media players and similar entities sit in an idle-like state most of the time, so the target state a caller wants to wait for is frequently the *current* state too. A single `wait_for(where=P.StateTo("idle"))` armed right after calling `media_play` can resolve against a state_changed event that still reports `"idle"` — a refresh or attribute-only update that carries the pre-play value — well before playback has actually finished. That event is real, dispatched after registration, and matches the predicate; it just isn't the one the automation is waiting for. The after-registration guarantee described above protects against the literal pre-existing state, not against a *different* idle event that arrives before the action completes.

The fix is two waits instead of one: confirm the entity left idle (proof the action actually started), then wait for it to return:

```python
--8<-- "pages/core-concepts/bus/snippets/methods/wait_for.py:two_stage"
```

The first `wait_for` uses `~P.StateTo("idle")` — anything other than idle — armed before the service call, same arm-before-fire ordering as above. Once that resolves, the entity is confirmed off idle, so the second `wait_for(where=P.StateTo("idle"))` is now waiting on a transition that can only mean the action actually finished, not a stray restatement of the pre-existing value.

!!! note "Waiting only for idle can resolve before playback starts"
    Skipping the first stage was the original production failure this primitive was built to prevent: a media-player automation that called `media_play` and immediately waited for `"idle"` resolved instantly against the not-yet-changed state, and the rest of the automation ran before playback had even started.

## App and Connection Events

### `on_app_state_changed` and shorthands

`on_app_state_changed` fires when any app instance transitions to a new [`ResourceStatus`][hassette.ResourceStatus]. An instance reports `STARTING` when its initialization begins, then `RUNNING`, `STOPPING`, `STOPPED` or `FAILED`. A failed instance that is started again reports `NOT_STARTED` first. Each event's `previous_status` is the status the instance held just before. A `FAILED` event whose instance can't be started again until Hassette restarts (its teardown may have left work running) carries that reason in `needs_restart` (a `NeedsRestartInfo` from `hassette.schemas`); every other event has `needs_restart=None`. Two shorthands cover the most common cases.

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

Both shorthands accept `on_error` and forward it to `on_app_state_changed`.

An app's handler for its own `STOPPING` event isn't guaranteed to run. Hassette sends the event, then shuts the app down without waiting for handlers. That shutdown removes the app's listeners and cancels its running handlers. The handler may finish, be cancelled partway, or never start. An app's own cleanup belongs in [`on_shutdown`](../apps/lifecycle.md#shutdown), which Hassette waits for up to a time limit. Subscribing to `STOPPING` suits watching other apps.

### `on_websocket_connected` and `on_websocket_disconnected`

Fire when the Hassette WebSocket connection to Home Assistant opens or closes. The two alternate, starting with connected: every `websocket_disconnected` follows its own `websocket_connected`. `websocket_connected` means a connection was established, not that it is still up. A connection that drops while Hassette is announcing it still produces both events, back to back. One that drops before the announcement starts produces neither.

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_app_events.py:websocket"
```

Both methods accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters) (`debounce`, `throttle`, `once`, `timeout`, `timeout_disabled`, `mode`, `backpressure`, `if_exists`). Both delegate to `on()` internally.

### `on_hassette_service_status` and shorthands

`on_hassette_service_status` fires when a Hassette background service (WebSocket, database, bus, scheduler) transitions to a new [`ResourceStatus`][hassette.ResourceStatus]. It also fires for apps, and for the bus, scheduler and other parts that each app has of its own. `event.payload.data.top_level` is `True` only for Hassette's own services, so filter on it to ignore the rest. The WebSocket service also sends a `RUNNING` event each time its connection status changes, including when the connection drops. To track the connection, use [`on_websocket_connected` and `on_websocket_disconnected`](#on_websocket_connected-and-on_websocket_disconnected).

Nothing restarts a failed service in-process. A required service's failure stops Hassette, so a [supervisor](../../operating/index.md#health-and-supervisors) can restart it. An optional service stays down until Hassette restarts or the app that owns it reloads. This method exists for apps that pause work or alert when a service goes down. Three shorthands cover the common cases: `on_hassette_service_failed` (status `FAILED`), `on_hassette_service_crashed` (status `CRASHED`), and `on_hassette_service_started` (status `RUNNING`).

```python
--8<-- "pages/core-concepts/bus/snippets/methods/on_service_events.py:service"
```

All four accept `handler`, `where`, `kwargs`, `name`, `on_error`, and the [shared parameters](#shared-parameters) (`debounce`, `throttle`, `once`, `timeout`, `timeout_disabled`, `mode`, `backpressure`, `if_exists`).

A service reports `FAILED` when its startup, a shutdown hook, or its `serve()` method (the loop that does the service's ongoing work) fails. It reports `CRASHED` when a [`FatalError`][hassette.exceptions.FatalError] escapes `serve()`. When a required service's `serve()` loop fails, Hassette also publishes a `CRASHED` event for it, because the failure ends the process. That event is best-effort: shutdown has already begun, so a handler may not get to run. A required service that raises `FatalError` can send `CRASHED` twice: this event and its own. [Service States](../../internals/index.md#service-states) has the full state diagram.

## Error Handling

### App-level handler

`bus.on_error(handler)` registers a fallback called when any listener on the bus raises — either in the handler itself or in a `where=` predicate. This call is synchronous — no `await` needed. The handler receives a [`BusErrorContext`][hassette.bus.error_context.BusErrorContext]. Error handlers, including those for `where=` predicates, run in the owner bucket of the listener that failed. The app's shutdown cancels them, and their failures name the app.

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
| `exception` | `BaseException` | The raised exception, with `__traceback__` chain intact. A handler that awaited another resource's `initialize()` or `shutdown()` and failed with it gets a [`ResourceFailedError`][hassette.exceptions.ResourceFailedError]; its `original` is the exception that actually failed. |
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

The `name` forms a natural key together with the app identifier, instance name, and topic. The instance name tells apart [multiple instances](../apps/configuration.md#multiple-instances) of one app class, each configured by its own `[[hassette.apps.<key>.config]]` block. Two registrations with the same name on the same topic within a session raise `DuplicateListenerError`. Across sessions (app restart), the same name and topic performs an upsert — Hassette persists listener metadata to a local SQLite [telemetry database](../database-telemetry.md), and the existing record is updated, not duplicated.

### Synchronous completion

Registration is complete when the call returns: the listener is routing events, and `sub.listener.db_id` is set. The listener's row in the telemetry database is written afterwards, so it may not be on disk yet; see [Registration IDs and telemetry rows](../../operating/index.md#registration-ids-and-telemetry-rows).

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
| `"skip"` | Returns the existing subscription when the new registration's configuration matches. Raises `ValueError` naming the changed fields when configurations differ. Two listeners match when they share the same handler, filter predicate, timing options (`once`, `debounce`, `throttle`, `timeout`, `timeout_disabled`), execution `mode`, `backpressure`, handler kwargs, per-registration error handler, and entity settings (`duration`, `immediate`, and the tracked attribute). The returned subscription is the same live handle as the original registrant's — cancelling it removes the listener for all holders. |
| `"replace"` | Cancels the existing listener and registers the new one. The new configuration does not need to match the old one. |

`if_exists` matters most in `on_initialize`, which re-runs on app reload.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_idempotent_registration.py:idempotent_registration"
```

`"skip"` works when the listener configuration is stable across reloads. `"replace"` is the right choice when the handler, filter, or timing options may change between reloads.

```python
--8<-- "pages/core-concepts/bus/snippets/bus_idempotent_registration.py:replace_registration"
```

**Key shape: bus vs. scheduler.** The bus resolves `if_exists` per `(name, topic)` — the same name on a different topic is a different listener and does not collide. The scheduler resolves `if_exists` per `name` alone, because job names are unique across the scheduler regardless of trigger type. `if_exists="skip"` on the bus is safe to use when registering the same handler on multiple topics under different names; `if_exists="replace"` on the bus targets exactly the `(name, topic)` pair, not all listeners sharing that name.

!!! note "Filter comparison limits under `skip`"
    Lambdas and closures compare by identity, not by value. Re-registering "the same" filter built from a fresh lambda reports drift and raises under `if_exists="skip"`. Use a named function or a built-in predicate (from `P.*`) for stable comparison. `if_exists="replace"` is not affected by this constraint.

    Conversely, literal filter values compare with `==`, so values Python treats as equal across bool, int and float (`True` and `1`, `False` and `0`) are not drift. Changing a condition from `True` to `1` (in `where=` or a `P.*` predicate) keeps the old listener under `skip`, even though `1` matches different events. Use `if_exists="replace"` when you make that kind of change.

!!! note "Once-listeners and `if_exists`"
    `once=True` listeners participate in name+topic collision tracking like durable listeners. Two `once=True` registrations with the same name and topic raise `DuplicateListenerError` by default. Pass `if_exists="skip"` or `if_exists="replace"` to control the behavior explicitly.

## See Also

- [Writing Handlers](handlers.md): handler signature patterns and DI annotation usage
- [Filtering & Predicates](filtering.md): `where=`, `P.*` predicates, and `C.*` conditions
- [Dependency Injection](dependency-injection.md): full `D.*` annotation reference
- [Bus Overview](index.md): bus overview and getting started
