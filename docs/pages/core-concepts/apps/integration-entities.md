# Buttons, Switches and Sensors

`self.integration` declares Home Assistant entities that belong to an app instance: buttons that run a handler when pressed, switches whose state the app controls, sensors whose value the app sets, and binary sensors the app turns on and off. The [Hassette integration](../../getting-started/home-assistant-integration.md) shows them in Home Assistant, grouped under the instance's device.

Declared entities appear in Home Assistant only once the Hassette integration is installed and paired. Without it, Home Assistant shows none of them. [Control Apps from Home Assistant](../../getting-started/home-assistant-integration.md) covers the install and pairing.

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:declare"
```

Each `add_*` call returns a handle: `IntegrationButton`, `IntegrationSwitch`, `IntegrationSensor` or `IntegrationBinarySensor`, all importable from `hassette`. The app keeps the handle to set the entity's state later. `Instant` comes from the [`whenever`](https://whenever.readthedocs.io/) library (`from whenever import Instant`), which Hassette uses for times.

!!! warning "Declare entities only in `on_initialize`"
    Hassette commits an instance's declared entities once, after `on_initialize` returns and before the instance is marked running. A later `add_*` call raises `IntegrationDeclarationClosedError`. The committed set replaces the one from the last run, so an entity the app stops declaring is removed, with its state.

    An app whose declarations depend on a lookup, such as a config file or an API call, should let a failed lookup fail `on_initialize`. A failed instance keeps the entities it declared last time. A running instance that skipped some declarations loses them.

## Buttons

A button runs its `on_press` handler each time it is pressed in Home Assistant:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:press"
```

Hassette registers `on_press` as a bus listener named `integration.button.<key>`. The handler gets the same execution modes, error handling and telemetry as any other listener, and shows in the app's listeners view. `mode=` on `add_button` takes the bus's [`ExecutionMode`](../bus/execution-modes.md), as a string or as an `ExecutionMode` imported from `hassette`. The default, `single`, drops a press that arrives while the previous one is still running. `"queued"` runs presses one after another:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:mode"
```

Up to 10 presses wait while one runs. A press that arrives when the queue is full is dropped. `"parallel"` drops no presses, but their runs can overlap.

## Switches

A switch runs its `on_toggle` handler with the commanded state. `D.SwitchCommand` passes it in as a `bool`:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:toggle"
```

The switch's state changes only when the app calls `set()`. Home Assistant shows the old state until then, so the handler calls `set()` first. A handler that refuses a toggle leaves the state alone, and the switch goes back to where it was.

A new switch starts off. `initial=True` starts it on instead, and `initial=None` starts it `unknown`. `initial` applies only to a switch with no stored state: changing it later has no effect on an existing switch.

`set(None)` makes a switch `unknown`, for an app that can't tell whether the thing it controls is on. `is_on` reads `False` while the switch is unknown, and `is_unknown` tells the two apart.

## Sensors

A sensor's device class, unit and state class decide which values `set()` accepts. The rules follow Home Assistant's own:

| Sensor | `set()` accepts |
|---|---|
| A `unit`, a `state_class`, or a numeric device class such as `temperature` | An `int` or `float` |
| `device_class="enum"` with `options=[...]` | One of `options` |
| `device_class="timestamp"` or `"uptime"` | A `whenever` `Instant`, `ZonedDateTime` or `OffsetDateTime`, stored as an `Instant` |
| `device_class="date"` | A `whenever` `Date` |
| Anything else | A `str` |

The valid sensor device classes are Home Assistant's, listed in the `DEVICE_CLASS` literal in `hassette.const.sensor`. Every class except `date`, `enum`, `timestamp` and `uptime` is numeric. `NON_NUMERIC_DEVICE_CLASSES`, in the same module, holds those four.

`set(None)` makes any sensor `unknown`, which is also where a new sensor starts. A value the sensor doesn't accept raises `ValueError` from `set()`, before anything is stored.

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:sensor"
```

An unknown device class, an enum sensor whose `options` isn't a non-empty list or tuple of strings, an enum sensor with a `unit` or `state_class`, or `options` on any other sensor raises `ValueError` from `add_sensor`.

## Binary Sensors

A binary sensor is an on/off reading the app sets, such as whether the car is home or a bowl is empty. Home Assistant shows it but can't change it:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:binary_sensor"
```

`set(True)` turns it on, `set(False)` off, and `set(None)` makes it `unknown`, which is where a new binary sensor starts. Any other value raises `ValueError` from `set()`. `is_on` reads it back: `True`, `False`, or `None` while it's unknown.

`device_class` takes one of Home Assistant's binary sensor device classes, such as `"door"`, `"motion"`, `"presence"` or `"problem"`. It decides how Home Assistant words the two states (Open/Closed, Detected/Clear, Home/Away, Problem/OK) and which icon it shows. `BinarySensorDeviceClass`, from `hassette.models.states`, lists them. Any other value raises `ValueError` from `add_binary_sensor`.

Unlike a state written with `self.api.set_state`, a binary sensor survives a Home Assistant restart: Home Assistant gets it back from the integration rather than losing it.

!!! note "Needs a Hassette integration that supports binary sensors"
    The Hassette integration in Home Assistant creates binary sensors only from the release that adds them ([hass-hassette#90](https://github.com/NodeJSmith/hass-hassette/issues/90)). An older integration skips them and still shows the instance's other entities.

## State and Attributes

`set(value, attributes=...)` replaces the value and the attributes together, as a Home Assistant state write does. `set(5)` after `set(4, attributes={"x": 1})` leaves no attributes. A `set()` that matches the current state writes nothing, so re-publishing the same value on a timer costs nothing.

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:enum"
```

Hassette stores each switch's, sensor's and binary sensor's state in `hassette-state.db`, in the `data_dir`, and restores it at the next start, as long as the entity stays declared. During `on_initialize`, a handle reads its restored state, and a `set()` there is held and stored with the commit. After the commit, `set()` stores the state before Home Assistant sees it, and raises if the write fails. A stored value survives a power cut as well as a crash.

`hassette-state.db` is separate from `hassette.db`, which holds [Hassette's history](../database.md#files), so deleting `hassette.db` to recover from a problem leaves these values alone. Deleting `hassette-state.db` resets every declared switch, sensor and binary sensor to its default; the declarations come back at the next start. In the Home Assistant add-on, the next start restores the values from the last backup unless `hassette-state.snapshot.db` is deleted too. If you remove an app instance from your configuration, its stored values stay in the file, and they come back if the instance returns.

If `hassette-state.db` is damaged or was written by a newer Hassette, every app instance that declares entities fails to start, and the file is left untouched. See [Entity State File Refused](../../troubleshooting.md#entity-state-file-refused).

A restored sensor value that no longer fits a changed declaration, such as a number on a sensor that became an enum, resets to `unknown` with a warning in the log.

A handle's `state` and `attributes` are copies. Changing them changes nothing until they're passed to `set()`.

After the instance stops, reading or setting its handles' state raises `IntegrationHandleClosedError`, as it does when the instance's declarations fail to commit. A task that outlives a reload can't read or overwrite the state of the instance that replaced it.

## Unavailable Entities

`set_unavailable()` marks a switch, sensor or binary sensor unavailable while the app instance keeps running, such as when the device it reports on stops answering:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:unavailable"
```

!!! warning "Marking a setting switch unavailable erases the setting"
    `set_unavailable()` clears the value Hassette stores for the entity. A switch that holds the app's own setting, rather than a device's state, loses its saved on/off, and a restart doesn't bring it back. Mark one unavailable only if the app can rebuild that setting itself and `set()` it again.

The entity's value and attributes are cleared, and the next `set()` makes it available again with the value it brings. Calling `set_unavailable()` on an entity that is already unavailable writes nothing.

Every stateful handle reads back which of the two "no value" states it's in, with the same names as Hassette's [state models](../states/index.md):

| Handle reads | After `set(None)` | After `set_unavailable()` |
|---|---|---|
| `is_unknown` | `True` | `False` |
| `is_unavailable` | `False` | `True` |
| `value` (sensor), `is_on` (binary sensor) | `None` | `None` |
| `is_on` (switch) | `False` | `False` |

Reloading the app instance, such as after loaded app code changes or restarting the app from the web UI, keeps the mark: the entity stays unavailable until the app sets it. Restarting the Hassette process doesn't. Hassette stores the cleared value, not the mark, so after a Hassette restart the entity is `unknown` until the app checks again and calls `set()` or `set_unavailable()`.

An app doesn't need to mark its entities unavailable in `on_shutdown`: the Hassette integration already shows every entity of a stopped instance as unavailable.

Home Assistant skips commands sent to an unavailable entity, so toggling an unavailable switch doesn't reach its `on_toggle` handler.

!!! note "Needs a Hassette integration that supports unavailable entities"
    The Hassette integration in Home Assistant shows an entity as unavailable only from the release that adds support for it ([hass-hassette#93](https://github.com/NodeJSmith/hass-hassette/issues/93)). An older integration shows it as `unknown`, and toggles of an unavailable switch still reach `on_toggle`.

## Keys and Entity IDs

The key identifies an entity within its instance. It follows the `instance_name` rule: lowercase letters, digits and `_`, starting with a letter and not ending in `_`. A key is at most 128 characters long, and one that breaks the rule raises `ValueError`. Each key is used once per instance, across every platform. Changing a key makes a new entity and removes the old one.

Home Assistant picks the entity ID from the device and entity names when it first creates the entity. `default_entity_id="sensor.cat_feeder_mode"` suggests one instead. Home Assistant applies it only at creation, so changing it later does nothing, and a rename in Home Assistant wins. An app that replaces an existing helper gets a new entity ID, so automations and dashboards that used the helper need updating.

Every `add_*` call raises `ValueError` when `name` isn't a non-empty string, or when `default_entity_id` isn't a string of the form `<platform>.<object_id>` on the entity's own platform.

## Entity Categories

`entity_category` tells Home Assistant where an entity belongs on its device page. Every `add_*` method takes it:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:category"
```

`"config"` files the entity under the device's Configuration section, for controls that maintain or reset it. `"diagnostic"` files it under Diagnostic, for readings that only help debug it. Home Assistant leaves both kinds off auto-generated dashboards. An entity without a category is a primary control or sensor. Any other value raises `ValueError` from the `add_*` call.

!!! note "Needs a Hassette integration that supports categories"
    The Hassette integration in Home Assistant applies the category only from the release that adds support for it ([hass-hassette#94](https://github.com/NodeJSmith/hass-hassette/issues/94)). An older integration ignores it and shows the entity as a primary control.

## Icons

`icon` gives an entity its icon in Home Assistant. Every `add_*` method takes it:

```python
--8<-- "pages/core-concepts/apps/snippets/integration_entities.py:icon"
```

An icon name has the form `prefix:name`, such as `mdi:food-drumstick`. Any other value raises `ValueError` from the `add_*` call. Without an icon, Home Assistant picks one from the platform and device class. An icon set by hand in Home Assistant's entity settings overrides the declared one.

The Hassette integration drops an `icon` passed in `set(attributes=...)`, because Home Assistant owns that attribute. Only the `icon` argument sets it.

!!! note "Needs a Hassette integration that supports icons"
    The Hassette integration in Home Assistant applies the icon only from the release that adds support for it ([hass-hassette#91](https://github.com/NodeJSmith/hass-hassette/issues/91)). An older integration ignores it and shows Home Assistant's default icon.

## Integration Entities or Helpers

[`Api.helpers`](../api/managing-helpers.md) creates `input_button`, `input_boolean` and `input_number` helpers from code. Declared entities differ from helpers in five ways:

- A press while Hassette is down fails in Home Assistant, where a helper would change with nobody listening.
- A switch changes only when the app confirms it with `set()`.
- A binary sensor is read-only in Home Assistant, where an `input_boolean` can be flipped by hand.
- A sensor is read-only in Home Assistant and carries a unit, device class and state class. Home Assistant records long-term statistics only for a sensor with a `state_class`, like the `portion` example above.
- An entity the app stops declaring is removed.

Helpers suit an app that has to work without the Hassette integration installed.

## Synchronous Apps

`AppSync` apps use `self.integration.sync`, which has the same `add_*` methods, a `set(handle, value, attributes=None)` and a `set_unavailable(handle)` for any switch, sensor or binary sensor handle.

## Testing

`AppTestHarness` presses and toggles declared entities with `simulate_button_press` and `simulate_switch_toggle`. See [Declared Buttons, Switches and Sensors](../../testing/harness.md#declared-buttons-switches-and-sensors).

The harness doesn't save declared entities between tests. Its `restored_entities=` argument sets the values an app finds at startup, as if an earlier run had saved them. See [Restoring Declared Entities](../../testing/harness.md#restoring-declared-entities).

## Next Steps

- **[Control Apps from Home Assistant](../../getting-started/home-assistant-integration.md)**: install and pair the Hassette integration, which these entities need.
- **[Execution Modes](../bus/execution-modes.md)**: what a press does while the previous handler is still running.
- **[Lifecycle](lifecycle.md)**: where `on_initialize` fits in an app's start.
