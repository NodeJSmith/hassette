# Factories

All factory functions listed here are exported from `hassette.testing`.

```python
--8<-- "pages/testing/snippets/testing_factory_imports.py"
```

## State Factories

State factories build raw HA-format state dicts. Each one returns a plain dict for code that reads raw states. `make_typed_state(state_class, state_dict)` converts that dict into a typed state object through the production conversion path.

The harness doesn't accept these dicts. `await harness.set_state(entity_id, state, **attributes)` seeds an entity from a state string and attributes instead.

### `make_state_dict`

`make_state_dict` builds a minimal state dict in Home Assistant wire format.

```python
--8<-- "pages/testing/snippets/testing_make_state_dict.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `entity_id` | required | Entity ID, e.g. `"sensor.temperature"`. |
| `state` | required | State string, e.g. `"on"`, `"25.5"`. |
| `attributes` | `None` | Attributes dict. Defaults to `{}`. |
| `last_changed` | `None` | ISO timestamp string. Defaults to now. Use Home Assistant's format (see the warning under [`create_state_change_event`](#create_state_change_event)). |
| `last_updated` | `None` | ISO timestamp string. Defaults to now. Use Home Assistant's format (see the warning under [`create_state_change_event`](#create_state_change_event)). |
| `context` | `None` | Context dict. Defaults to a generated UUID context. |

### `make_light_state_dict`

`make_light_state_dict` builds a state dict for a light entity with `brightness` and `color_temp` support.

```python
--8<-- "pages/testing/snippets/testing_make_light_state_dict.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `entity_id` | `"light.kitchen"` | Light entity ID. |
| `state` | `"on"` | `"on"` or `"off"`. |
| `brightness` | `None` | Brightness 0–255. Omitted from attributes if not set. |
| `color_temp` | `None` | Color temperature in mireds. Omitted from attributes if not set. |
| `**kwargs` | | Extra attributes or top-level state dict fields (`last_changed`, `last_updated`, `last_reported`, `context`). |

### `make_sensor_state_dict`

`make_sensor_state_dict` builds a state dict for a sensor entity.

```python
--8<-- "pages/testing/snippets/testing_make_sensor_state_dict.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `entity_id` | `"sensor.temperature"` | Sensor entity ID. |
| `state` | `"25.5"` | Sensor value as a string. |
| `unit_of_measurement` | `None` | Unit string, e.g. `"°C"`, `"%"`. Omitted from attributes if not set. |
| `device_class` | `None` | HA device class, e.g. `"temperature"`, `"humidity"`. Omitted from attributes if not set. |
| `**kwargs` | | Extra attributes or top-level state dict fields. |

### `make_switch_state_dict`

`make_switch_state_dict` builds a state dict for a switch entity.

```python
--8<-- "pages/testing/snippets/testing_make_switch_state_dict.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `entity_id` | `"switch.outlet"` | Switch entity ID. |
| `state` | `"on"` | `"on"` or `"off"`. |
| `**kwargs` | | Extra attributes or top-level state dict fields. |

### `make_typed_state`

`make_typed_state` converts a state dict from any factory above into a typed state object.

```python
--8<-- "pages/testing/snippets/testing_make_typed_state.py"
```

The result is a `LightState` with `value` set to `True` and `attributes.brightness` set to `200`. Typed states convert the raw state string, so `"on"` becomes `True` for a light. Tests pass the result to code that takes a typed state, such as a handler called directly.

| Parameter | Default | Description |
|-----------|---------|-------------|
| `state_class` | required | State model class, e.g. `states.LightState`. |
| `state_dict` | required | State dict from `make_state_dict` or a domain factory. |

## Event Factories

Event factories build typed event objects for direct bus dispatch. Most tests call `harness.simulate_state_change()` or `harness.simulate_call_service()` instead. [`harness.simulate_event(event)`](harness.md#arbitrary-events) sends a factory-built event through the bus and drains its handlers. Tests use it for shapes the `simulate_*` helpers don't build, such as a state change with a hand-picked `timestamp=`.

### `create_state_change_event`

`create_state_change_event` builds a [`RawStateChangeEvent`][hassette.events.hass.hass.RawStateChangeEvent] suitable for direct bus dispatch.

```python
--8<-- "pages/testing/snippets/testing_create_state_change_event.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `entity_id` | required | Entity ID. |
| `old_value` | required | Old state value. `None` simulates entity creation. |
| `new_value` | required | New state value. `None` simulates entity removal. |
| `old_attrs` | `None` | Attributes for the old state dict. |
| `new_attrs` | `None` | Attributes for the new state dict. |
| `timestamp` | `None` | ISO timestamp for both states' `last_changed` and `last_updated` and the event's `time_fired`. `None` uses the harness clock's time, or wall time outside a harness. |

!!! warning "Write timestamps in Home Assistant's format"

    Factory defaults use Home Assistant's format: UTC with six-digit microseconds, such as `2026-11-01T05:00:01.000000+00:00`. Hassette compares these stamps as text, so a valid ISO timestamp with another offset or precision can sort out of order and leave the cached state unchanged. Write any `timestamp=`, `last_changed=`, or `last_updated=` you pass in that format.

When `old_value` or `new_value` is `None`, the corresponding state dict is `None` in the event, not `{"state": None, ...}`. This matches HA's wire format for entity creation and removal.

### `create_call_service_event`

`create_call_service_event` builds a [`CallServiceEvent`][hassette.events.hass.hass.CallServiceEvent].

```python
--8<-- "pages/testing/snippets/testing_create_call_service_event.py"
```

| Parameter | Default | Description |
|-----------|---------|-------------|
| `domain` | required | Service domain, e.g. `"light"`. |
| `service` | required | Service name, e.g. `"turn_on"`. |
| `service_data` | `None` | Service data dict. Defaults to `{}`. |

## `make_test_config`

`make_test_config` builds a `HassetteConfig` without a TOML file, env file, or CLI args. Only the values passed are read. Pydantic validation still runs.

```python
--8<-- "pages/testing/snippets/testing_make_test_config.py"
```

`AppTestHarness` creates a config internally. `make_test_config` covers tests that need a `HassetteConfig` directly without the full harness, such as config parsing or validation logic.

`data_dir` is required. All other fields have test-appropriate defaults:

| Field | Default |
|-------|---------|
| `data_dir` | required (no default) |
| `token` | `"test-token"` |
| `base_url` | `"http://test.invalid:8123"` |
| `web_api` | `{"run": False}` |

`**overrides` replace any of the defaults.

## RecordingApi Coverage Boundary

`RecordingApi` records write-method calls and delegates read methods to the seeded [`StateProxy`][hassette.core.state_proxy.StateProxy]. Methods requiring a live HA connection raise `NotImplementedError`.

**Explicit stubs** that raise `NotImplementedError` directly:

- `get_history()`
- `render_template()`
- `delete_entity()`

`ws_send_and_wait()`, `ws_send_json()`, and `rest_request()` also raise `NotImplementedError`. These transport methods are internal and unsupported for app code.

Any other public name not defined on `RecordingApi` also falls through to `__getattr__` and raises `NotImplementedError`.

`harness.set_state()` seeds data for read methods. Read methods that delegate to `StateProxy` (`get_state()`, `get_states()`, `get_entity()`, `get_entity_or_none()`, `entity_exists()`, `get_state_or_none()`, `get_state_value()`, `get_attribute()`) return seeded values directly.

`harness.api_recorder.sync` is a `RecordingSyncFacade`. Write calls made via `self.api.sync.*` appear in the same `api_recorder.calls` list as their async counterparts. The same assertion API works for both:

```python
--8<-- "pages/testing/snippets/testing_sync_facade.py"
```

The sync facade covers the same methods as the async `RecordingApi`. Writes are recorded, and reads return seeded values. Methods the async side stubs also raise `NotImplementedError` here, so a test fails instead of silently succeeding.

`self.api.sync.helpers` is the one exception. Every helper method on it raises `NotImplementedError`, though the async `harness.api_recorder.helpers` works. Helper CRUD tests call the async API instead.

## Next Steps

- [Testing overview](index.md): harness basics and test patterns
- [Time Control](time-control.md): advance or set the harness clock for scheduler tests
- [Concurrency & pytest-xdist](concurrency.md): concurrent harnesses and xdist isolation
