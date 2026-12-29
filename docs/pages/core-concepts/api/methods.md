# API Methods

[`Api`][hassette.api.Api] methods organized by task. Every method is `async` and requires `await`. See the [API overview](index.md) for when-to-use guidance and error handling.

---

## Reading State

### Which method to use

| Need | Method |
|---|---|
| Just the raw state string | `get_state_value` |
| Typed value, attributes, and timestamps | `get_state` |
| Domain action methods (`turn_on`, `turn_off`, `toggle`) | `get_entity` |
| Check whether an entity exists | `get_state_or_none` or `entity_exists` |
| Raw HA payload dict | `get_state_raw` |
| Single attribute by name | `get_attribute` |
| All entities at once | `get_states` |

### `get_state_value(entity_id)`

Returns the raw state string for an entity. This is the value Home Assistant stores in its
state machine: `"on"`, `"23.5"`, `"above_horizon"`. No attributes, no timestamps, no type
conversion.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_state_value.py"
```

This is the cheapest state call when the value string is all the code needs.

### `get_state(entity_id)`

Looks up the entity in the state registry and returns the domain-specific
[`BaseState`][hassette.models.states.base.BaseState] subclass: [`LightState`][hassette.models.states.light.LightState] for lights,
`SensorState` for sensors, and so on. Each subclass defines its own `.value` type
(`bool`, `float`, `str`, etc.), along with `.attributes`, `.last_changed`,
`.last_updated`, and `.context`.

The state registry is Hassette's map from each registered domain to its typed state class.
A domain with no registered class falls back to `BaseState`.
It lives in Hassette, separate from Home Assistant's state machine.
[State Conversion](../states/conversion.md) covers how it picks a class.

The return annotation is `BaseState`, so type checkers see the base type.
A cast narrows it to the specific subclass; `get_state().value` returns the
converted value directly when the base type isn't needed.

!!! warning "`.value` is typed Python, not the raw HA string"
    For toggle domains (`light`, `switch`, `binary_sensor`), `.value` is `True`/`False`, not `"on"`/`"off"` — `state.value == "on"` is always `False`. `get_state_value()` returns the raw HA string when string comparison is the goal. See [States](../states/index.md#what-a-state-object-contains) for the full conversion rules.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_state.py"
```

Raises `EntityNotFoundError` when the entity does not exist.

### `get_state_or_none(entity_id)`

Same as `get_state`, but returns `None` instead of raising when the entity is absent.

```python
--8<-- "pages/core-concepts/api/snippets/api_check_existence.py"
```

### `entity_exists(entity_id)`

Returns `True` if the entity exists, `False` otherwise.

```python
--8<-- "pages/core-concepts/api/snippets/api_entity_exists.py"
```

### `get_state_raw(entity_id)`

Returns the raw Home Assistant state payload as an untyped dict (`HassStateDict`). The payload skips
the type registry, the Hassette converters that turn HA's state strings into typed Python values.
It suits code that needs the original strings, and debugging the raw HA payload.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_state_raw.py"
```

### `get_attribute(entity_id, attribute)`

Returns a single attribute value. `attribute` supports dot-path notation for nested fields
(`"effect_list.0"`). The value comes from the entity's typed attributes model.
An attribute the model declares but HA omits returns the model default, usually `None`.
For example, `brightness` on a light that is off returns `None`.
An undeclared attribute HA omits, or a path step that fails, returns [`MISSING_VALUE`](../bus/dependency-injection.md#identity-extractors).
`MISSING_VALUE` is a falsy sentinel from `hassette.const`, returned instead of raising.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Entity ID. |
| `attribute` | `str` | — | Attribute name, or dot-separated path for nested access. |

```python
--8<-- "pages/core-concepts/api/snippets/api_get_attribute.py"
```

Compare against `MISSING_VALUE` with `is`, not truthiness — some valid attribute values are falsy (`0`, `False`, `""`).

### `get_entity(entity_id, model)`

Returns a [`BaseEntity`][hassette.models.entities.base.BaseEntity] subclass with
domain-specific action methods along with the entity's current state. The `model`
argument specifies which entity class to return.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Entity ID. |
| `model` | `type[EntityT]` | — | A `BaseEntity` subclass (e.g., `entities.LightEntity`). |

Entity classes live in [`hassette.models.entities`][hassette.models.entities] — one per domain, named `{Domain}Entity`: `LightEntity`, `SwitchEntity`, `ClimateEntity`, `MediaPlayerEntity`, `VacuumEntity`, `CoverEntity`, `FanEntity`, `LockEntity`, and so on. The API reference lists them all.

Every entity class defines its domain-specific action methods — `CoverEntity` has
`open_cover()`, `close_cover()`, `set_cover_position(position=...)`, and more;
`ClimateEntity` has `set_temperature(temperature=...)`, `set_hvac_mode(hvac_mode=...)`,
and others. `refresh()` is available on every entity. `turn_on()`, `turn_off()`, and
`toggle()` are available only on domains whose Home Assistant services include them
(light, switch, fan, and others) — domains like lock and button do not
expose these methods. Some domains (e.g., sensor) have no dedicated Entity class at all — use
`get_state` instead.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_entity.py"
```

`entity.refresh()` re-fetches the entity's state from Home Assistant and replaces `.state`
with the new snapshot. The updated state is also returned. If the fetched data doesn't fit the
entity's state type, `refresh()` raises pydantic's `ValidationError` and leaves `.state` unchanged.

#### Entity sync facades (`AppSync` only)

[`AppSync`][hassette.app.app.AppSync] is the app base class for blocking code. Its lifecycle
hooks run in a thread pool. `self.api.sync` is the synchronous counterpart to `self.api`. An
entity fetched through `self.api.sync.get_entity(...)` exposes a sync facade via `.sync`.

Domains with Home Assistant services get a typed, domain-specific facade. `cover.sync` returns
a `CoverEntitySyncFacade`; `climate.sync` returns a `ClimateEntitySyncFacade`. Each one mirrors
a domain action as a blocking synchronous call, with no `await` or `run_sync` boilerplate.
Domains without a dedicated Entity class (e.g., `sensor`) are not reachable via `get_entity`
— use `get_state` instead.

These methods block the calling thread until the call completes. They belong in `AppSync`
lifecycle hooks and [`run_in_thread`](../apps/task-bucket.md#offloading-blocking-code)
callbacks. Calling one from a regular `async` handler blocks the event loop. `await` the
entity's async method there instead.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_entity_sync.py:cover_app"
```

```python
--8<-- "pages/core-concepts/api/snippets/api_get_entity_sync.py:entity_sync_climate"
```

Where a domain's Home Assistant services include `turn_on`, `turn_off`, or `toggle`,
the domain facade exposes those methods with typed parameters — `LightEntitySyncFacade.turn_on`
accepts `brightness`, `color_temp_kelvin`, and the rest of the light service fields.
Domains without those services do not expose `turn_on`/`turn_off`/`toggle` at all. They
expose their own actions instead, such as `lock`, `unlock`, and `open` on `LockEntity`.
The IDE and Pyright know the parameter names and types for every domain-specific action.

!!! note "Facade signatures track the released service registry"

    Facade parameters reflect the Home Assistant service registry at the time a Hassette
    release was built. A parameter added to a service in a later Home Assistant release is
    not available on the facade until the next Hassette release. Call `call_service`
    directly to pass a parameter the facade does not yet expose.

### `get_entity_or_none(entity_id, model)`

Same as `get_entity`, but returns `None` when the entity is not found.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_entity_or_none.py"
```

!!! warning "Entity service methods must be awaited"
    Every entity service method (`entity.turn_on()`, `entity.set_humidity()`, etc.) returns a coroutine. Without `await`, the call is never sent and no error is raised at the call site. The only runtime signal is Python's `RuntimeWarning: coroutine '...' was never awaited`, logged when the coroutine is garbage-collected, and the warning names no app. Pyright's `reportUnusedCoroutine` catches this at edit time — see [Enabling Pyright](../../troubleshooting.md#enabling-pyright).

### `get_states()`

Retrieves all entities in a single call and returns them as a list of typed
`BaseState` objects. A state that fails its domain conversion comes back as a plain `BaseState`,
with a warning logged. A state that fails even the `BaseState` conversion is skipped and logged as an error.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_states.py"
```

Neither `get_states` nor `get_states_raw` accepts filtering parameters. Filtering
happens in Python after the call.

### `get_states_raw()`

Same as `get_states`, but returns a list of untyped `HassStateDict` dicts instead of
`BaseState` objects.

```python
--8<-- "pages/core-concepts/api/snippets/api_get_states_raw.py"
```

---

## Calling Services

!!! warning "Service methods must be awaited"
    `call_service`, `fire_event`, `set_state`, `turn_on`, `turn_off`, `toggle`, and `notify` all return coroutines. Without `await`, the call is never sent and no error is raised at the call site. The only runtime signal is Python's `RuntimeWarning: coroutine '...' was never awaited`, logged when the coroutine is garbage-collected, and the warning names no app. Pyright's `reportUnusedCoroutine` catches this at edit time — see [Enabling Pyright](../../troubleshooting.md#enabling-pyright).

### `call_service(domain, service, ...)`

The generic service call method. Service data passes as keyword arguments. They become
`service_data` on the wire.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `domain` | `str` | — | Service domain (e.g., `"light"`). |
| `service` | `str` | — | Service name (e.g., `"turn_on"`). |
| `target` | `dict \| None` | `None` | Entities, devices, areas, floors, or labels to act on. See [Targeting entities](#targeting-entities). |
| `return_response` | `bool` | `False` | When `True`, returns the service response payload. Only valid for services that declare a response — see [Getting a response](#getting-a-response). |
| `wait_for_ack` | `bool` | `False` | When `True`, waits for Home Assistant to confirm the call so failures raise instead of being dropped. |
| `**data` | `Any` | — | Service data fields passed as keyword arguments. |

```python
--8<-- "pages/core-concepts/api/snippets/api_call_service.py"
```

`call_service` is fire-and-forget by default. The payload goes out and the call returns at once, so
a Home Assistant-side failure — an unknown service, invalid service data — never raises. When the call
comes from an app, Hassette still tracks the reply in the background: a rejection logs a WARNING on the
app's `Api` logger, under the run that made the call, and lands on the call's
[API write record](../database-telemetry.md#what-is-collected).

Every write method on an app's `self.api` is recorded: `call_service` (and the helpers built on it),
`fire_event`, `set_state`, `delete_entity`, and helper `create`/`update`/`delete`. So are the
action methods of an entity the app fetched with `get_entity`, such as `turn_on` or `unlock`. A recorded
`success` means Home Assistant's handler returned, not that the device changed state.
`hassette execution <id>` lists a run's writes. The internal transport methods (`ws_send_json`,
`ws_send_and_wait`, `rest_request` and its GET/POST/DELETE variants) aren't recorded.

`wait_for_ack=True` waits for Home Assistant's confirmation instead, and raises
[`CommandRejectedError`][hassette.exceptions.CommandRejectedError] when the call fails. The wait
costs a round trip, so it suits calls where a silent failure would matter rather than every call.
Unlike `return_response=True`, it works with any service that returns no response, because it
asks for none. The exception is the small set of services Home Assistant declares as
*response-only* (`weather.get_forecasts`, `conversation.process`): those reject a call that does
not request the response. Pass `return_response=True` for them; it waits on the same confirmation.

For most entity services (`light.turn_on`, `switch.toggle`), a nonexistent entity id in `target`
or `entity_id` is not a failure, so `wait_for_ack` does not raise for it. Home Assistant logs a
warning and the call succeeds. Services that resolve the entity id themselves can still reject it:
`homeassistant.reload_config_entry` fails when no config entry matches, and `wait_for_ack` raises
`CommandRejectedError`. `self.states.get(...)` returns `None` for an unknown entity id, so a check
before the call catches the typo either way.

Whenever `call_service` waits, through either flag, it sends the call exactly once. If the
confirmation never arrives, it raises
[`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError] rather than re-sending, because
a service call can have side effects and Home Assistant may already have applied it. The outcome is
unknown, not skipped. [Errors and unknown outcomes](#errors-and-unknown-outcomes) covers how to
check what happened.

#### Targeting entities

`target` is the preferred way to choose which entities, devices, areas, floors, or labels a
call acts on. It keeps routing apart from the service's own fields, like the `target:` block in
a Home Assistant action. Its keys are `entity_id`, `device_id`, `area_id`, `floor_id`, and
`label_id`. Each takes one ID or a list of IDs.

```python
--8<-- "pages/core-concepts/api/snippets/api_call_service_target.py:target"
```

The porch light turns on at brightness 200. The same keys passed as keyword arguments have the
same effect:

```python
--8<-- "pages/core-concepts/api/snippets/api_call_service_target.py:data"
```

Home Assistant merges `target` into the service data before it validates the call. The service
receives the same data from both forms. Home Assistant applies the merge, so `target` wins when
both forms set the same key.

The equivalence covers what the service receives, not the `call_service` event a
`bus.on_call_service` listener sees. That event carries the data before the service validates
it, and Home Assistant only normalizes `target`. A single ID passed in `target` arrives in the
event as a list (`"entity_id": ["light.porch"]`), while the same ID passed as a keyword argument
stays a string (`"entity_id": "light.porch"`). `P.EntityMatches`, a string or glob for `entity_id` in `where=`,
and [`D.EntityIds`](../bus/dependency-injection.md#identity-extractors) handle both shapes. A listener that reads `entity_id` from the service data itself should accept both.

#### Passing secrets

`call_service`, `fire_event`, and `set_state` accept [`SecretStr`](../apps/index.md#secret-fields)
values anywhere in their payload, including nested dicts and lists. A lock code typed `SecretStr` in
the app config passes straight through, with no `get_secret_value()` call:

```python
--8<-- "pages/core-concepts/api/snippets/api_call_service_secret.py"
```

Hassette unwraps the value only in the message it sends, so Home Assistant receives the plaintext.
Hassette's debug log lines still print the masked value. The entity shorthands `turn_on`,
`turn_off`, `toggle`, and `notify` go through `call_service` and accept `SecretStr` too. Helper CRUD
parameters reject `SecretStr`, so a secret `initial` value needs `get_secret_value()` before the call.

### `turn_on(entity_id, domain, **data)`

Shorthand for `call_service(domain, "turn_on", ...)`. Extra keyword arguments pass
through as service data, so light-specific fields like `brightness` and `color_name`
work directly.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str \| StrEnum` | — | Entity to target. |
| `domain` | `str \| None` | `None` | Service domain. Derived from entity_id when omitted. |
| `**data` | `Any` | — | Service data fields, e.g. `brightness`, `color_name`. |

```python
--8<-- "pages/core-concepts/api/snippets/api_helpers.py:turn_on"
```

### `turn_off(entity_id, domain, **data)`

Shorthand for `call_service(domain, "turn_off", ...)`. Extra keyword arguments pass
through as service data.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str \| StrEnum` | — | Entity to target. |
| `domain` | `str \| None` | `None` | Service domain. Derived from entity_id when omitted. |
| `**data` | `Any` | — | Service data fields passed through to the service call. |

```python
--8<-- "pages/core-concepts/api/snippets/api_helpers.py:turn_off"
```

### `toggle(entity_id, domain, **data)`

Shorthand for `call_service(domain, "toggle", ...)`. Reverses the entity's current
on/off state. Extra keyword arguments pass through as service data.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str \| StrEnum` | — | Entity to target. |
| `domain` | `str \| None` | `None` | Service domain. Derived from entity_id when omitted. |
| `**data` | `Any` | — | Service data fields passed through to the service call. |

```python
--8<-- "pages/core-concepts/api/snippets/api_helpers.py:toggle"
```

### `notify(message, notifier, title=None, data=None)`

Shorthand for `call_service("notify", notifier, ...)`. Every Home Assistant notifier — a
phone running the companion app, a chat integration, `persistent_notification` — is a
service in the `notify` domain, so the notifier name is the only routing detail the call
needs.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `message` | `str` | — | The notification body. |
| `notifier` | `str` | — | Notify service name, with or without the `notify.` prefix. |
| `title` | `str \| None` | `None` | Optional title. Omitted from the call when `None`. |
| `data` | `dict \| None` | `None` | Platform-specific payload (push sounds, actions, images). Omitted when `None`. |

`notifier` accepts either form: `"mobile_app_phone"` and `"notify.mobile_app_phone"`
produce the same call. Anything else (a blank name, or another domain like
`"light.kitchen"`) raises `ValueError` at the call site rather than failing silently in
Home Assistant.

```python
--8<-- "pages/core-concepts/api/snippets/api_notify.py"
```

### `get_notify_services()`

Returns the notify service names registered on the connected Home Assistant instance,
sorted and stripped of the `notify.` prefix, so each value passes straight to `notify()`.
Checking a notifier name against this list at startup surfaces a typo there rather than
at send time.

```python
--8<-- "pages/core-concepts/api/snippets/api_notify_services.py"
```

### Getting a response

Some services return data. `weather.get_forecasts` returns forecast arrays; `conversation.process`
returns a reply. Set `return_response=True` to include the response payload. Without it,
`call_service` returns `None`.

Home Assistant rejects `return_response=True` for any service that does not declare a response,
and rejects a call that omits it for a service that returns *only* a response. `return_response`
is therefore not a way to confirm Home Assistant accepted a call — `wait_for_ack=True` covers that case.

```python
--8<-- "pages/core-concepts/api/snippets/api_response.py"
```

With `return_response=True`, `call_service` returns a [`ServiceResponse`][hassette.models.services.ServiceResponse] with two fields: `response` (the service's payload as a dict, empty when the service returned nothing) and `context` (the HA event context for the call).

---

## History & Logbook

### `get_history(entity_id, start_time, end_time=None, ...)`

Returns recorded state changes for a single entity over a time window. `start_time` is required.
Omitting `end_time` ends the window one day after `start_time`, as Home Assistant's history API does.
Passing `end_time=self.now()` reads a longer span or up to the present.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Single entity ID. Comma-separated strings raise `ValueError`. |
| `start_time` | `PlainDateTime \| ZonedDateTime \| Date \| str` | — | Start of the time window. Accepts [`whenever`](https://whenever.readthedocs.io/) types or an ISO 8601 string. |
| `end_time` | `PlainDateTime \| ZonedDateTime \| Date \| str \| None` | `None` | End of the time window. `None` means one day after `start_time`. |
| `significant_changes_only` | `bool` | `True` | Skips entries where only attributes changed. HA keeps them anyway for `climate`, `device_tracker`, `humidifier`, and `water_heater`. `False` returns them for every entity. |
| `minimal_response` | `bool` | `False` | Asks HA to send attributes only on the first entry per entity, which shrinks the payload. Hassette fills each later entry's missing fields from that first entry, so their `attributes` are copies, not the values at that point in time. |
| `no_attributes` | `bool` | `False` | Strips attributes entirely from every entry. |

`PlainDateTime` (a wall-clock time with no timezone), `ZonedDateTime`, `Date`, and `Instant` come
from `whenever`, the date/time library that ships with Hassette. `self.now()` is available on every
`App` and returns the current time as a `ZonedDateTime`.
[Dates and Times](../apps/index.md#dates-and-times) introduces both.

```python
--8<-- "pages/core-concepts/api/snippets/api_history.py"
```

`minimal_response=True` and `no_attributes=True` shrink the response for long time windows or large
attribute sets. `significant_changes_only=False` makes it larger.

`minimal_response=True` also drops attribute-only entries for most domains, even with
`significant_changes_only=False`. Leaving `minimal_response` off returns them all.

Both `get_history` and `get_histories` return [`HistoryEntry`][hassette.models.history.HistoryEntry] objects. Each carries `entity_id`, `state` (the raw value at that point), `attributes` (a dict, or `None` when stripped by a payload flag), and `last_changed`/`last_updated` timestamps as `whenever.Instant`.

### `get_histories(entity_ids, start_time, end_time=None, ...)`

Fetches multiple entities in a single request. `entity_ids` is `list[str]`. Returns a `dict`
mapping each entity ID to its list of history entries. Accepts the same three flags
as `get_history`.

`entity_ids` must be a list. Passing a comma-separated string to `get_history` raises `ValueError`.

### `get_logbook(entity_id, start_time, end_time)`

Returns human-readable log entries that Home Assistant records for an entity. Logbook entries
capture state changes and automation triggers in the format the HA UI displays.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Entity ID. |
| `start_time` | `PlainDateTime \| ZonedDateTime \| Date \| str` | — | Start of the time window. |
| `end_time` | `PlainDateTime \| ZonedDateTime \| Date \| str` | — | End of the time window. Required (unlike `get_history`). |

```python
--8<-- "pages/core-concepts/api/snippets/api_logbook.py"
```

Both `start_time` and `end_time` are required. `get_history` makes `end_time` optional;
`get_logbook` does not.

---

## Templates

### `render_template(template, variables=None)`

Evaluates a Jinja2 template string on the Home Assistant server and returns the result as a string.
Template evaluation runs server-side, so the full HA template environment is available: `states`,
`is_state`, sensor aggregations, and every other built-in helper.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `template` | `str` | — | Jinja2 template string. |
| `variables` | `dict \| None` | `None` | Values injected into the template context. |

```python
--8<-- "pages/core-concepts/api/snippets/api_template.py"
```

The `variables` parameter keeps the template string reusable across calls with different inputs.
Each dict key becomes a top-level template name. `variables={"entity": "sun.sun"}` renders `{{ entity }}` as `sun.sun`.

```python
--8<-- "pages/core-concepts/api/snippets/api_template_variables.py"
```

`render_template` is most useful when HA already knows how to compute something complex
(averaging across a device class, evaluating multi-sensor conditionals). Pulling all the
raw data into Python would be wasteful.

---

## Events & Synthetic State

### `fire_event(event_type, event_data=None)`

Sends an event to Home Assistant's event bus. Any HA automation, integration, or component
subscribed to that event type receives it.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `event_type` | `str` | — | Event type string (e.g., `"my_custom_event"`). |
| `event_data` | `dict \| None` | `None` | Payload attached to the event. |

```python
--8<-- "pages/core-concepts/api/snippets/api_utilities.py:fire_event"
```

`fire_event` waits for Home Assistant's confirmation and sends the event exactly once. If the
confirmation never arrives, it raises
[`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError]. The event may or may not have
fired; see [Errors and unknown outcomes](#errors-and-unknown-outcomes).

!!! note "Broadcasting between Hassette apps"
    `fire_event` leaves the framework. The event travels to Home Assistant and back. For
    broadcasting between apps in the same Hassette process,
    [`self.bus.emit()`](../bus/handlers.md#cross-app-communication) stays local, fires
    faster, and keeps the data typed end-to-end.

### `set_state(entity_id, state, attributes=None)`

Writes a state entry to Home Assistant's in-memory state machine. The entry appears in the HA
dashboard and REST API like any other entity state, but it does not control a real device.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str \| StrEnum` | — | Entity ID to write. |
| `state` | `Any` | — | New state value. |
| `attributes` | `dict \| None` | `None` | Attributes to overlay on the current attribute set. |

```python
--8<-- "pages/core-concepts/api/snippets/api_utilities.py:set_state"
```

Attributes are merged: the keys passed in `attributes` overlay the entity's current attributes,
and keys the call doesn't mention are kept. Home Assistant replaces the whole attribute set on a
write, so the merge happens before sending.

The current attributes come from Hassette's state cache, the one `self.states` reads, so a write
usually sends one request. `set_state` reads the entity from Home Assistant first in these cases:

- The cache doesn't hold the entity.
- The cache is stale after a lost connection.
- The cache hasn't yet received the `state_changed` event for an earlier `set_state` on the
  entity, from any app in this Hassette instance.
- The entity was deleted with `delete_entity` since its last successful `set_state`.
- An earlier `set_state` on the entity raised, including before it was sent, or Home Assistant's
  reply couldn't be read. Home Assistant may have applied that write.

A read that gets no answer raises `CommandNotSentError` (see
[Errors and unknown outcomes](#errors-and-unknown-outcomes)). When one write is awaited before the
next on the same entity, the next write keeps the first write's attributes, even if the first write
raised `OutcomeUnknownError` and Home Assistant applied it.

The cache never stores what `set_state` sends. `self.states` shows the written value once its
`state_changed` event arrives, which can be shortly after `set_state` returns.

!!! warning "The merge can overwrite attribute changes made elsewhere"
    The cache sees another writer's change only when its `state_changed` event arrives. Other
    writers include another app's REST call, Home Assistant itself, and an edit in the HA UI. A
    `set_state` sent before that event merges against the older attributes. The write then
    overwrites the other writer's change. Two `set_state` calls on one entity that overlap, such as
    two calls run with `asyncio.gather`, both merge from the same cached state, so the later one drops
    the earlier one's attributes. A `delete_entity` that overlaps a `set_state` on the same entity is
    also unordered: the delete can remove a just-recreated entity from `self.states` until its next
    event. One writer per entity, with each write and delete awaited before the next, avoids all of
    these.

States written with `set_state` live in HA's in-memory state machine, so they are lost when HA
restarts. Apps that need them to persist re-create them in `on_initialize`.

---

## Calendars & Camera

### `get_calendars()`

Returns all calendar entities registered in Home Assistant as a list of dicts.

```python
--8<-- "pages/core-concepts/api/snippets/api_utilities.py:get_calendars"
```

### `get_calendar_events(calendar_id, start_time, end_time)`

Returns events from a specific calendar within a time window. Both `start_time` and `end_time`
are required.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `calendar_id` | `str` | — | Calendar entity ID (e.g., `"calendar.work"`). |
| `start_time` | `PlainDateTime \| ZonedDateTime \| Date \| str` | — | Start of the window. |
| `end_time` | `PlainDateTime \| ZonedDateTime \| Date \| str` | — | End of the window. Required. |

```python
--8<-- "pages/core-concepts/api/snippets/api_utilities.py:get_calendar_events"
```

### `get_camera_image(entity_id, timestamp=None)`

Returns the latest camera image as `bytes`. Hassette forwards `timestamp` as a query parameter
to HA's `camera_proxy` endpoint, which ignores it. HA keeps no camera image history, so every call
returns the current frame. An app that needs past frames stores the bytes from each call.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `entity_id` | `str` | — | Camera entity ID (e.g., `"camera.front_door"`). |
| `timestamp` | `PlainDateTime \| ZonedDateTime \| Date \| str \| None` | `None` | Forwarded to HA, which ignores it. |

```python
--8<-- "pages/core-concepts/api/snippets/api_get_camera_image.py"
```

---

## System

### `get_config()`

Returns the Home Assistant configuration dict: version, location, unit system,
time zone, and installed components.

```python
--8<-- "pages/core-concepts/api/snippets/api_system.py:get_config"
```

### `get_services()`

Returns all registered services, keyed by domain then service name.

```python
--8<-- "pages/core-concepts/api/snippets/api_system.py:get_services"
```

### `get_panels()`

Returns all registered frontend panels, keyed by panel URL path.

```python
--8<-- "pages/core-concepts/api/snippets/api_system.py:get_panels"
```

### `delete_entity(entity_id)`

Removes an entity from the Home Assistant state machine. Raises `EntityNotFoundError` if the entity
does not exist, and `HttpRequestError` for other HTTP error statuses. Raises `RuntimeError` if Home
Assistant answers with a success status other than 204.

```python
--8<-- "pages/core-concepts/api/snippets/api_system.py:delete_entity"
```

`delete_entity` removes the entity from Home Assistant's state machine. It does not remove a
device or integration-backed entity from the HA entity registry. The HA UI handles that.

While the state cache is fresh, the entity also leaves `self.states` as soon as the call returns,
without waiting for its removal event. The next `set_state` on the entity reads Home Assistant
first, so a recreated entity starts from the caller's attributes alone.

---

## Errors and unknown outcomes

A connection or timeout failure from `Api` says whether the command reached Home Assistant. Three
classes cover the three answers. `CommandNotSentError` and `OutcomeUnknownError` apply to both
transports. `CommandRejectedError` is WebSocket-only; REST reports an error status as
`EntityNotFoundError` or `HttpRequestError` (below).

| Class | Delivery state | Applied? |
|---|---|---|
| [`CommandNotSentError`][hassette.exceptions.CommandNotSentError] | Never reached HA | No; safe to send again |
| [`CommandRejectedError`][hassette.exceptions.CommandRejectedError] | HA answered with an error | Usually not; a service may have partly run |
| [`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError] | Sent, no answer | Maybe |

A REST connect that hangs until the timeout raises `ResponseTimeoutError`, although nothing was
sent. One timeout covers the whole request, connect included, so Hassette reports the outcome as unknown.

A write that reads first (`set_state` fetches the current attributes when its state cache can't supply
them, `helpers.update` fetches the stored record) raises `CommandNotSentError` when that read gets no
answer. The write itself never went out, and the read's error is chained as the cause.

`(CommandNotSentError, OutcomeUnknownError)` catches connection and timeout failures on both
transports. It doesn't catch every outage: a Home Assistant restart can also surface as
`HttpRequestError` (a 503 on a read, covered below), and a response cut off while Hassette reads its
body raises the raw `aiohttp.ClientError` or `TimeoutError`. A REST error status is
`EntityNotFoundError` or `HttpRequestError` instead of `CommandRejectedError`.

The typed writes never re-send: `call_service` when it waits, `fire_event`, and helper
`create`/`update`/`delete`. A command that was sent but never answered raises a subclass of
[`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError]: `ResponseTimeoutError` when no
response arrived in time, or [`ResponseLostError`][hassette.exceptions.ResponseLostError] when the
connection dropped while waiting. One `except OutcomeUnknownError` handles both. Either way, the
command may or may not have applied. `fire_event` and `call_service` can't confirm their side
effect (a service response reports only what Home Assistant chose to return), so confirming the
effect means reading state directly — for example, the target entity's state. For helpers, [Managing
Helpers](managing-helpers.md#common-pitfalls) shows how to check with `helpers.list`.

REST-backed methods raise HTTP errors from Home Assistant as `HassetteError` subclasses. A 404
raises [`EntityNotFoundError`][hassette.exceptions.EntityNotFoundError] and is never retried. Any
other error status raises [`HttpRequestError`][hassette.exceptions.HttpRequestError]. On a GET
(every REST read except `render_template`), a 5xx, 408, or 429 raises it once Hassette's retries run out. A 503 during a Home Assistant restart
takes this path. Any other 4xx raises it on the first attempt. `HttpRequestError`'s `status`
attribute holds the HTTP status code, and `message` holds the reason phrase. Calling code can branch on `status` to retry a 5xx, 408, or
429 and give up on any other 4xx.

Any other REST request (`set_state`, `delete_entity`, and `render_template`, sent as a POST) raises
any error status on the first attempt: Home Assistant already processed the request, so a re-send
could apply it twice. These requests retry only `CommandNotSentError`.

---

## See Also

- [API Overview](index.md): when to use `self.api` vs `self.states`, error handling
- [Managing Helpers](managing-helpers.md): create and update HA helpers via the API
- [States](../states/index.md): synchronous state cache for instant lookups without a network call
- [Bus](../bus/index.md): subscribing to state changes and service call events
