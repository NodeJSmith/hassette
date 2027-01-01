# State Conversion

Home Assistant sends state data as untyped dicts with string values. Two registries cooperate to produce typed Python objects: the [`StateRegistry`][hassette.conversion.state_registry.StateRegistry] maps domains to state classes, and the [`TypeRegistry`][hassette.conversion.type_registry.TypeRegistry] converts string values to typed Python values. This conversion runs automatically whenever a handler receives state via [dependency injection](../bus/dependency-injection.md) — the mechanism that fills in handler parameters like `D.StateNew[T]` from the event. Most apps benefit from it without touching either registry directly.

The registries become relevant when overriding domain mappings, registering custom converters, or debugging unexpected types. `self.state_registry` and `self.type_registry` reach the same registry instances from any `App`. App code uses those instance properties. `STATE_REGISTRY` and `TYPE_REGISTRY` stay available as top-level imports for use outside an app, such as in tests or data scripts.

## The Conversion Pipeline

Each state class declares a `value_type` class variable — the type (or tuple of types) the `value` field should hold. The conversion pipeline reads this and selects the right converter:

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/value_type_example.py"
```

`StateRegistry.try_convert_state()` runs the full pipeline on a raw state dict. It picks the class from the entity's domain on every call. Dependency injection converts straight to the annotated class, with no lookup. `self.states.light` resolves the domain's class once, when it builds the view, and converts each entity to that class. `self.states[CustomState]` skips the lookup entirely. Direct calls are for converting raw dicts outside a handler, such as in tests or data scripts. Given this raw input:

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/flow_raw_input.py"
```

The pipeline runs four steps:

1. `StateRegistry.resolve(domain="binary_sensor")` looks up the registered class for the domain.
   It returns [`BinarySensorState`][hassette.models.states.binary_sensor.BinarySensorState].

2. The conversion pipeline normalizes `"unknown"` and `"unavailable"` states to `None` before
   coercion, then reads `value_type` from the resolved class and delegates to `TypeRegistry`.

3. `TypeRegistry` looks up the `(str, bool)` converter and converts `"on"` to `True`.

4. The pipeline constructs the model from the prepared dict. The result is a fully typed state object:

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/flow_converted_output.py"
```

`StateRegistry` answers "which class?". `TypeRegistry` answers "which type for the value?". The state model handles shape normalization — extracting the domain from `entity_id` and mapping `"unknown"`/`"unavailable"` to `None` — but performs no value coercion. The conversion pipeline owns type conversion: reading `value_type`, selecting the right converter, and constructing the typed state.

### Strict and Forgiving Paths

The conversion paths handle failure differently, by design:

- `try_convert_state` is forgiving. It returns [`BaseState`][hassette.models.states.base.BaseState] for an unregistered domain.
  When the resolved class fails to validate, it falls back to `BaseState` and logs a WARNING.
- Dependency injection is strict. A typed annotation is a contract, so a failed conversion skips the handler.
- Domain views like `self.states.light` and shape views like `self.states.numeric_sensor` are strict.
  A view's declared model is a contract, so an entity that fails to convert is left out of the view.
  Looking it up by entity id on a domain view raises `UnableToConvertStateError`.
  A filtered view like `self.states.numeric_sensor` raises `EntityNotInViewError` instead.
- `self.states.get(entity_id)` is forgiving. It uses `try_convert_state` and falls back to `BaseState`.

`try_convert_state` serves callers with only an entity id or domain, where a generic `BaseState` beats an error.
To accept several types in a handler, annotate a union, as described in [Union Type Support](#union-type-support).

## Domain-to-Class Mapping

### How Registration Works

Any class that inherits from `BaseState` and declares a `domain: Literal["domain_name"]`
field registers itself automatically at class definition time. No explicit call is needed.

`BaseState.__pydantic_init_subclass__` runs once Pydantic has built the class. It calls
`get_domain()`, which reads the `Literal` type argument from the `domain` annotation,
and records the class under that domain. Classes without a `Literal["..."]` annotation
on `domain` are silently skipped.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/automatic_registration.py"
```

### Domain Lookup

`StateRegistry.resolve(domain=...)` returns the registered class for a domain, or `None`
when no class is registered.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/domain_lookup.py"
```

The `None` return is intentional. `try_convert_state` handles the fallback to `BaseState`
when `resolve` returns `None`.

### Overriding a Domain Mapping

A custom class with the same `Literal` domain as a built-in replaces the existing mapping.
Overriding is how custom attributes get typed — for example, a sensor integration that
reports a calibration field not present on the built-in `SensorState`. The override takes
effect at class definition time.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/domain_override.py"
```

!!! warning
    The registry replaces the previous mapping silently and globally — a typo in the
    `Literal` domain overrides a built-in with no warning.
    `self.state_registry.resolve(domain="sensor")` confirms which class is registered.

`try_convert_state` and domain views like `self.states.sensor` now produce `CustomSensorState` instances.
Dependency injection converts to the annotated class, so `D.StateNew[states.SensorState]` still yields a plain `SensorState`.
A handler that needs the custom attributes annotates `CustomSensorState` directly.

For classes that can't declare a `Literal` domain — built dynamically, or registered conditionally at runtime — [`register_state_converter`][hassette.conversion.register_state_converter] registers a class with the registry explicitly. It is the imperative equivalent of the `Literal`-based auto-registration.

`self.state_registry` reaches the same registry from any `App`. `STATE_REGISTRY` is also
available as a top-level import for direct access outside an app:
`from hassette import STATE_REGISTRY`.

### Union Type Support

A handler can accept multiple entity types at once with a union annotation. The union
converts to the first member type that successfully validates the raw state.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/union_type_support.py"
```

For `D.StateNew[states.SensorState | states.BinarySensorState]`, dependency injection
extracts the raw `new_state` dict and tries each union member in order — `SensorState`
first, then `BinarySensorState`. Each model validates its own `Literal` domain (derived
from `entity_id`), so the wrong type fails validation and the next member is tried. There
is no `BaseState` fallback, because the annotation is a contract. When no member matches,
dependency resolution fails and the handler is skipped (see [Dependency Injection](../bus/dependency-injection.md)).
To also accept other entities, add `BaseState` as the last union member.

## Value Conversion

### How It Works

`TypeRegistry` maps `(from_type, to_type)` pairs to converter functions. When a raw value
does not match the expected `value_type`, the registry looks up a matching converter and
applies it. A target of `typing.Any` skips conversion: `TYPE_REGISTRY.convert(5, Any)` returns `5` unchanged.

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/lookup_example.py"
```

When no registered converter exists, the registry tries the target type's constructor as a
fallback. A pydantic model or dataclass target is validated with pydantic instead, so a `dict`
becomes the model and any other value fails validation. A successful fallback does not register the pair — each miss goes through the constructor directly. Custom converters registered via `register_simple_type_converter` or `@register_type_converter_fn` are added normally.

!!! warning
    For tuple `value_type` declarations, order matters. A string value — every raw value
    from Home Assistant — is tried against each type in the order declared, and the first
    successful conversion wins. `(int, float, str)` turns `"42"` into `42` and `"4.5"` into
    `4.5`, falling back to the string only when neither number parses; `(str, int, float)`
    keeps `"42"` as a string because `str` matches first. Any other value that is already
    an instance of a type in the tuple, including a `str` subclass such as a `StrEnum`
    member, is returned unchanged.

### Built-in Converters

#### Numeric

| From | To | Notes |
|------|----|----|
| `str` | `int` | Direct parse |
| `str` | `float` | Direct parse |
| `str` | `Decimal` | High-precision parse |
| `float` | `Decimal` | Precision-preserving |
| `Decimal` | `int` | Truncates fractional part |
| `Decimal` | `float` | Precision loss accepted |
| `int` | `float` | Widening conversion |
| `float` | `int` | Truncates fractional part |

#### Boolean

The `str` → `bool` converter maps Home Assistant string values:

- `True`: `"on"`, `"true"`, `"yes"`, `"1"`
- `False`: `"off"`, `"false"`, `"no"`, `"0"`

The `bool` → `str` converter produces Python's `"True"` or `"False"`, not HA format.

#### DateTime

All datetime conversions use the [`whenever`](https://github.com/ariebovenberg/whenever)
library, which ships with Hassette.

**`whenever` types:**

| From | To | Method |
|------|----|--------|
| `str` | `ZonedDateTime` | Parses ISO, plain, or date-only strings (naive and date-only strings assume the configured `timezone`, or the system timezone when unset) |
| `str` | `Date` | `Date.parse_iso` |
| `str` | `Time` | `Time.parse_iso` |
| `str` | `OffsetDateTime` | `OffsetDateTime.parse_iso` |
| `str` | `PlainDateTime` | `PlainDateTime.parse_iso` |
| `ZonedDateTime` | `Instant` | `to_instant()` |
| `ZonedDateTime` | `PlainDateTime` | `to_plain()` |
| `ZonedDateTime` | `str` | `format_iso()` |
| `Time` | `str` | `format_iso()` |

**Stdlib datetime types** (for boundary compatibility):

| From | To | Method |
|------|----|--------|
| `str` | `datetime` | Via `ZonedDateTime` then `to_stdlib()` |
| `str` | `time` | Via `Time.parse_iso().to_stdlib()` |
| `str` | `date` | Via `Date.parse_iso().to_stdlib()` |
| `Time` | `time` | `to_stdlib()` |

## Custom Converters

### Decorator Registration

`@register_type_converter_fn` registers a converter by reading `from_type` and `to_type`
from the function's type annotations. The parameter must be named `value`; the return
annotation determines the target type.

```python
--8<-- "pages/core-concepts/bus/snippets/dependency-injection/custom_type_converter.py"
```

The decorator accepts keyword arguments for error handling:

| Parameter | Type | Default | Description |
|---|---|---|---|
| `error_message` | `str \| None` | `None` | Message on conversion failure. Supports `{value}`, `{from_type}`, `{to_type}` placeholders. |
| `error_types` | `tuple[type[BaseException], ...]` | `(ValueError,)` | Exceptions that trigger a wrapped `UnableToConvertValueError`. Other exceptions propagate as `RuntimeError`. |

### Simple Registration

`register_simple_type_converter` registers an existing callable (a constructor, a method,
or a lambda) without wrapping it in a dedicated function.

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/simple_registration.py"
```

When `fn` is omitted, the target type's constructor is used. `error_message` and
`error_types` accept the same arguments as the decorator form.

### Common Patterns

#### Enum Conversion

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/pattern_enum.py"
```

The decorator infers `str → FanSpeed` from the function signature. The converter is
available at module import time.

#### Structured Data

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/pattern_structured.py"
```

`json.loads` raises `json.JSONDecodeError` (a `ValueError` subclass), so the default
`error_types=(ValueError,)` catches parse failures automatically.

## Error Handling

### State Conversion Errors

`try_convert_state` raises specific exceptions for distinct failure modes.

#### `InvalidDataForStateConversionError`

Raised when the input is an event envelope (a dict with an `event` key) instead of a
state dict. The state dict to convert lives at `event.payload.data.new_state` or `old_state`.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/error_invalid_data.py"
```

#### `InvalidEntityIdError`

Raised when `entity_id` is missing, not a string, or lacks a `.` separator between domain
and entity name.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/error_invalid_entity_id.py"
```

#### `UnableToConvertStateError`

Raised when the conversion pipeline fails to construct a state object for both the resolved state class and the
`BaseState` fallback.

```python
--8<-- "pages/core-concepts/states/snippets/state-registry/error_unable_to_convert.py"
```

### Value Conversion Errors

#### `UnableToConvertValueError`

When a registered converter raises one of its `error_types`, the registry wraps it in
`UnableToConvertValueError`:

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/conversion_error.py"
```

When no converter is registered and the target type's constructor also fails:

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/missing_converter.py"
```

Custom error messages with `{value}` make failures easier to diagnose:

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/custom_error_msg.py"
```

## Inspection and Debugging

`self.type_registry` and `self.state_registry` reach the registries from any `App`.
`TYPE_REGISTRY` and `STATE_REGISTRY` are also available as top-level imports, for use
outside an app.

**List all registered value converters:**

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/inspect_list.py"
```

Output:

```
--8<-- "pages/core-concepts/states/snippets/type-registry/inspect_list_output.txt"
```

**Check whether a specific converter is registered:**

```python
--8<-- "pages/core-concepts/states/snippets/type-registry/inspect_check.py"
```

`TypeRegistry.conversion_map` is a dict keyed by `(from_type, to_type)` tuples. Each value
is a `TypeConverterEntry` with `func`, `from_type`, `to_type`, `error_types`, and
`error_message` fields.

!!! tip "Unexpected state type at runtime?"
    `self.state_registry.resolve(domain="the_domain")` confirms which class is registered.
    If a custom class override does not take effect, import order is the likely cause.
    The override class must be imported after the module that defines the original.

## See Also

- [Custom States](custom-states.md): defining state classes for custom integrations
- [Dependency Injection](../bus/dependency-injection.md): how `D.StateNew[T]` uses the registries
- [States Overview](index.md): the `self.states` cache that sits above the registries
