# Configuration

AppDaemon splits configuration across two YAML files: `appdaemon.yaml` for global settings and `apps.yaml` for per-app arguments. Hassette uses a single `hassette.toml` for everything, and replaces raw argument dictionaries with typed [`AppConfig`][hassette.app.app_config.AppConfig] models — `AppConfig` is a class you define once per app, declaring each setting's name and type; Hassette fills it from `hassette.toml` and hands it to your app as `self.app_config`.

## Global Configuration

=== "AppDaemon"

    ```yaml
    --8<-- "pages/migration/snippets/config_appdaemon_yaml.yaml"
    ```

=== "Hassette"

    ```toml
    --8<-- "pages/migration/snippets/config_migration_toml.toml"
    ```

AppDaemon's `time_zone` becomes `timezone` (see [Timezone](../core-concepts/configuration/index.md#timezone)). Set it when Hassette runs in a different timezone than Home Assistant, such as a UTC Docker container. Without it, `run_daily` jobs fire at the wrong wall-clock time. `latitude`, `longitude`, `elevation` and `use_dictionary_unpacking` have no equivalent, so drop them. Handlers declare only the parameters they use, which replaces dictionary unpacking.

The Home Assistant token is read from the `HASSETTE__TOKEN` environment variable or a `.env` file. It does not go in `hassette.toml`.

## Per-App Configuration

This is the bigger change. In AppDaemon, you declare app arguments in `apps.yaml` and read them through a nested dictionary. In Hassette, arguments go in `hassette.toml` and you define an `AppConfig` subclass to describe them.

=== "AppDaemon"

    ```yaml
    --8<-- "pages/migration/snippets/config_apps_yaml.yaml"
    ```

    Arguments are accessible via `self.args["args"]["key"]`, a nested dictionary with no type information:

    ```python
    --8<-- "pages/migration/snippets/config_appdaemon_access.py"
    ```

=== "Hassette"

    ```toml
    --8<-- "pages/migration/snippets/config_hassette_toml.toml"
    ```

    You define a subclass of `AppConfig` to declare each parameter with a type and optional default. Access configuration through `self.app_config`:

    ```python
    --8<-- "pages/migration/snippets/config_hassette_appconfig.py"
    ```

Missing required fields raise a validation error at startup, before any handler runs — the error names the missing key, so a failed config migration surfaces immediately rather than as a `KeyError` mid-automation. `self.app_config.entity` carries a type your IDE can check.

!!! note "`[[double brackets]]`: TOML array-of-tables"
    `[[hassette.apps.my_app.config]]` is a TOML array-of-tables. You can repeat the block to run the same app class with multiple independent configurations. Either form works for a single instance: `[hassette.apps.my_app.config]` (single brackets) defines one config table, and `[[...]]` defines a list of one. These examples use `[[...]]` so adding a second instance means repeating the block.

## Multi-Instance Apps

To run the same class in multiple rooms, add another `[[hassette.apps.my_app.config]]` block:

```toml
[hassette.apps.motion_lights]
filename = "motion_lights.py"
class_name = "MotionLights"

[[hassette.apps.motion_lights.config]]
instance_name = "living_room"
motion_sensor = "binary_sensor.living_room_motion"
light = "light.living_room"
off_delay = 300

[[hassette.apps.motion_lights.config]]
instance_name = "bedroom"
motion_sensor = "binary_sensor.bedroom_motion"
light = "light.bedroom"
off_delay = 120
```

Each block becomes a separate app instance, and each needs its own unique `instance_name` (a lowercase letter, then lowercase letters, digits and `_`, not ending in `_`; see [Instance Names](../core-concepts/apps/configuration.md#instance-names)). Both run the same `MotionLights` class with different config values, and each instance's `self.app_config` holds the values from its own block — the Python class needs no changes. See [App Configuration](../core-concepts/apps/configuration.md) for the full reference.

## See Also

- [App Configuration](../core-concepts/apps/configuration.md): app registration, multi-instance config, and TOML syntax
- [Configuration Overview](../core-concepts/configuration/index.md): `hassette.toml` structure
