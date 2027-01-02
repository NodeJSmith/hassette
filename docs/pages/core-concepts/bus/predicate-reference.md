# Predicate, Condition & Accessor Reference

!!! note "Prerequisite"
    This page is a lookup reference. Read [Filtering](filtering.md) first for explanations of how predicates, conditions, and accessors compose — this page assumes that context.

`P` (predicates) filter events on the [bus](index.md). `C` (conditions) match individual values. `A` (accessors) extract specific fields from events. All three are top-level imports:

```python
from hassette import P, C, A
```

**Event types:** Tables below reference three event types. [`RawStateChangeEvent`][hassette.events.hass.hass.RawStateChangeEvent] fires on entity state changes. [`CallServiceEvent`][hassette.events.hass.hass.CallServiceEvent] fires on service calls. [`HassEvent`][hassette.events.hass.hass.HassEvent] is the base type for all Home Assistant events.

**Key types in signatures:** `ChangeType` is a union of a literal value, `None`, a `FalseySentinel` member (`MISSING_VALUE`, `NOT_PROVIDED`, `ANY_VALUE`), a `C.*` condition instance or callable `(value) -> bool`, or a `ComparisonCondition`. A bare string is a literal, compared by equality, so `"light.*"` matches only that exact text. Wrap a glob pattern in `C.Glob` to match it as a glob. The exception is [`P.ServiceDataWhere`](#entity-domain-service-matching) (and a mapping passed to `on_call_service(where=...)`, which builds on it): with `auto_glob=True`, the default, it wraps bare glob strings in `C.Glob` for you. `ComparisonCondition` is a two-argument callable `(old_value, new_value) -> bool` — accepts `C.Increased`, `C.Decreased`, `C.CrossedAbove`, `C.CrossedBelow`, or a custom function. [`MISSING_VALUE`][hassette.const.MISSING_VALUE] is a falsy sentinel from `hassette.const` indicating a field does not exist on the event (distinct from `None`). Its sibling [`NOT_PROVIDED`][hassette.const.NOT_PROVIDED] is the default for the `changed_from=`/`changed_to=` parameters on [`on_state_change()`](methods.md#on_state_changeentity_id) — it marks an argument the caller did not pass, so `None` stays usable as a real filter value.

## Predicates (`P`)

A predicate accepts an event and returns `bool`. Pass predicates to `where=` on any bus subscription, or compose them with other predicates.

### Logic Combinators

Works with: any event type.

| Predicate | Signature | Description |
|---|---|---|
| `P.AllOf` | `AllOf(predicates: tuple[Predicate, ...])` | Returns `True` when all contained predicates return `True`. |
| `P.AnyOf` | `AnyOf(predicates: tuple[Predicate, ...])` | Returns `True` when at least one contained predicate returns `True`. |
| `P.Not` | `Not(predicate: Predicate)` | Negates the result of the wrapped predicate. |
| `P.Guard` | `Guard(fn: Predicate[EventT])` | Gives a plain callable the operator shorthand described below, and tells type checkers which event type it takes. `AllOf`, `AnyOf`, and `Not` accept a callable without it. |

`AllOf` and `AnyOf` each have a classmethod `ensure_iterable(where)` that wraps a single predicate or sequence into the combinator.

Built-in `P.*` predicate objects also support operator shorthand for these three: `a & b` builds `AllOf((a, b))`, `a | b` builds `AnyOf((a, b))`, and `~a` builds `Not(a)`. Chains flatten: `a & b & c` is `AllOf((a, b, c))`, not a nested pair. Wrap custom callables in `P.Guard` when you want them to participate in operator chains. Conditions (`C.*`) have no operator support.

### Value / Field Matching

Works with: any event type.

| Predicate | Signature | Description |
|---|---|---|
| `P.ValueIs` | `ValueIs(source: Callable, condition: ChangeType = ANY_VALUE)` | Extracts a value via `source`, then tests it against `condition`. When `condition` is `ANY_VALUE`, always returns `True`. A bool or number literal coerces a string value first — see [Literal coercion](#literal-coercion). |
| `P.DidChange` | `DidChange(source: Callable[..., tuple[Any, Any]])` | Returns `True` when the two values returned by `source` differ. |
| `P.IsPresent` | `IsPresent(source: Callable)` | Returns `True` when the value extracted by `source` is not `MISSING_VALUE`. |
| `P.IsMissing` | `IsMissing(source: Callable)` | Returns `True` when the value extracted by `source` is `MISSING_VALUE`. |

`condition` accepts a literal value, a `C.*` condition instance, or any callable `(value) -> bool`. A bare string compares by equality, not as a glob. For glob matching, pass `C.Glob("light.*")`.

### Entity / Domain / Service Matching

Works with: `HassEvent`, [`CallServiceEvent`][hassette.events.hass.hass.CallServiceEvent].

| Predicate | Signature | Description |
|---|---|---|
| `P.DomainMatches` | `DomainMatches(domain: str)` | Returns `True` when the event domain matches `domain`. Glob patterns are auto-detected. |
| `P.EntityMatches` | `EntityMatches(entity_id: str)` | Returns `True` when the event `entity_id` matches. A service call that targets several entities matches when any of them does. Glob patterns are auto-detected. |
| `P.ServiceMatches` | `ServiceMatches(service: str)` | Returns `True` when the called service matches. Glob patterns are auto-detected. |
| `P.ServiceDataWhere` | `ServiceDataWhere(spec: Mapping[str, ChangeType], auto_glob: bool = True)` | Returns `True` when each key in `spec` satisfies its condition against the event's `service_data`. |

`ServiceDataWhere.from_kwargs(*, auto_glob=True, **spec)` is an ergonomic constructor for literal keyword arguments:

```python
P.ServiceDataWhere.from_kwargs(entity_id="light.*", brightness=200)
```

When `auto_glob=True` (the default), bare glob strings in `spec` values are automatically wrapped in `C.Glob`.

### State Change Predicates

Works with: [`RawStateChangeEvent`][hassette.events.hass.hass.RawStateChangeEvent].

| Predicate | Signature | Description |
|---|---|---|
| `P.StateFrom` | `StateFrom(condition: ChangeType)` | Returns `True` when the old state value satisfies `condition`. |
| `P.StateTo` | `StateTo(condition: ChangeType)` | Returns `True` when the new state value satisfies `condition`. |
| `P.StateComparison` | `StateComparison(condition: ComparisonCondition)` | Returns `True` when `condition(old_state_value, new_state_value)` is `True`. Accepts `C.Increased`, `C.Decreased`, or any two-argument callable. |
| `P.StateDidChange` | `StateDidChange()` | Returns `True` when the state string changed. |
| `P.AttrFrom` | `AttrFrom(attr_name: str, condition: ChangeType)` | Returns `True` when the named attribute's old value satisfies `condition`. |
| `P.AttrTo` | `AttrTo(attr_name: str, condition: ChangeType)` | Returns `True` when the named attribute's new value satisfies `condition`. |
| `P.AttrComparison` | `AttrComparison(attr_name: str, condition: ComparisonCondition)` | Returns `True` when `condition(old_attr, new_attr)` is `True` for the named attribute. |
| `P.AttrDidChange` | `AttrDidChange(attr_name: str)` | Returns `True` when the named attribute changed. When `old_state` is `None`, returns `True` if the attribute is present on the new state. |
| `P.EventEntityFresh` | `EventEntityFresh(max_age: float)` | Returns `True` when an `event.*` or `input_button.*` entity's new state timestamp is at most `max_age` seconds before its `last_changed`. Non-timestamp states also return `True`. Guards button listeners against Home Assistant restart replays, and needs composing for handlers that act without other checks — see [Filtering](filtering.md#ignoring-restart-replays-pevententityfresh). |

No `StateFromTo` predicate exists. For from-to matching, combine `P.StateFrom` and `P.StateTo` inside `P.AllOf`:

```python
P.AllOf((P.StateFrom("off"), P.StateTo("on")))
```

### Literal Coercion

Home Assistant sends every state value as a string, and attributes can be strings too. Literal conditions of type `bool`, `int`, or `float` trigger coercion. Hassette converts a string value to the literal's type before comparing:

| Literal | Converts the string with | Example matches |
|---|---|---|
| `True` / `False` | `TYPE_REGISTRY`'s bool converter (case-insensitive) | `True` matches `"on"`, `"true"`, `"yes"`, `"1"`; `False` matches `"off"`, `"false"`, `"no"`, `"0"` |
| `int` | `int()` via `TYPE_REGISTRY`, falling back to `float()` for decimal strings | `20` matches `"20"` and `"20.0"` |
| `float` | `float()` via `TYPE_REGISTRY` | `21.5` matches `"21.5"` |

A string that can't be converted (`"unavailable"`, `"open"`) does not match. String literals are never coerced, and non-string values (most attributes) are compared as-is.

Coercion applies to literal conditions on `P.ValueIs` and everything built on it. That covers `P.StateFrom`, `P.StateTo`, `P.AttrFrom`, `P.AttrTo`, and `P.ServiceDataWhere`. It also covers the `changed_from=` / `changed_to=` arguments of `on_state_change()` and `on_attribute_change()`. `C.Comparison` uses the same conversion. So `changed_to=True` and `changed_to=C.Comparison("==", True)` match the same states.

```python
--8<-- "pages/core-concepts/bus/snippets/filtering/literal_coercion.py:literal_coercion"
```

To compare the raw value without coercion, wrap the literal in `C.Exact`. It works anywhere a condition does, including `changed_to=`:

```python
--8<-- "pages/core-concepts/bus/snippets/filtering/exact_match.py:exact_match"
```

## Conditions (`C`)

A condition is a single-value callable `(value) -> bool`. Predicates like `P.ValueIs` accept a condition as their `condition` argument. The `changed_to=` and `changed_from=` subscription helpers also accept conditions directly.

### String Matching

| Condition | Signature | Description |
|---|---|---|
| `C.Glob` | `Glob(pattern: str)` | Returns `True` when the string value matches the glob pattern. |
| `C.StartsWith` | `StartsWith(prefix: str)` | Returns `True` when the string value starts with `prefix`. |
| `C.EndsWith` | `EndsWith(suffix: str)` | Returns `True` when the string value ends with `suffix`. |
| `C.Contains` | `Contains(substring: str)` | Returns `True` when the string value contains `substring`. |
| `C.Regex` | `Regex(pattern: str)` | Returns `True` when the pattern matches at the start of the string value (`re.match`). `Regex("abc")` matches `"abcdef"` but not `"xabc"`. Prefix the pattern with `.*` to match anywhere, or end it with `$` to match the whole value. |

### Exact Match

| Condition | Signature | Description |
|---|---|---|
| `C.Exact` | `Exact(value: Any)` | Returns `True` when the value equals `value` with no [literal coercion](#literal-coercion). |

### Collection Membership

| Condition | Signature | Description |
|---|---|---|
| `C.IsIn` | `IsIn(collection: Sequence[Any])` | Returns `True` when the value is in `collection`. |
| `C.NotIn` | `NotIn(collection: Sequence[Any])` | Returns `True` when the value is not in `collection`. |
| `C.Intersects` | `Intersects(collection: Sequence[Any])` | Returns `True` when the value (itself a sequence) shares at least one element with `collection`. |
| `C.NotIntersects` | `NotIntersects(collection: Sequence[Any])` | Returns `True` when the value (itself a sequence) shares no elements with `collection`. |
| `C.IsOrContains` | `IsOrContains(condition: Any)` | For a non-string sequence, returns `True` when any item equals `condition`. For any other value, returns `True` when the value equals `condition`. |

`collection` must be a sequence, not a string. Passing a string raises `ValueError`.

### None / Missing Checks

| Condition | Signature | Description |
|---|---|---|
| `C.IsNone` | `IsNone()` | Returns `True` when the value is `None`. |
| `C.IsNotNone` | `IsNotNone()` | Returns `True` when the value is not `None`. |
| `C.Present` | `Present()` | Returns `True` when the value is not `MISSING_VALUE`. |
| `C.Missing` | `Missing()` | Returns `True` when the value is `MISSING_VALUE`. |

[`MISSING_VALUE`][hassette.const.MISSING_VALUE] and `None` are distinct. `C.IsNone` / `C.IsNotNone` test for Python `None`; `C.Present` / `C.Missing` test for Hassette's falsy sentinel that indicates a field does not exist on the event. See [Identity Extractors](dependency-injection.md#identity-extractors) for more on `MISSING_VALUE`.

### Numeric Comparison

| Condition | Signature | Description |
|---|---|---|
| `C.Comparison` | `Comparison(op: OPS, value: Any)` | Returns `True` when `extracted_value op value` holds. A string value goes through [literal coercion](#literal-coercion) first. An unconvertible string returns `False`. `op` is one of `">"`, `"<"`, `">="`, `"<="`, `"=="`, `"!="` (or their spelled-out equivalents `"gt"`, `"lt"`, `"ge"`, `"le"`, `"eq"`, `"ne"`). |
| `C.Increased` | `Increased()` | Two-argument condition. Returns `True` when `float(new) > float(old)`. For use with `P.StateComparison` or `P.AttrComparison`. |
| `C.Decreased` | `Decreased()` | Two-argument condition. Returns `True` when `float(new) < float(old)`. For use with `P.StateComparison` or `P.AttrComparison`. |
| `C.CrossedAbove` | `CrossedAbove(threshold: float)` | Two-argument condition. Returns `True` when `float(old) <= threshold < float(new)`. A missing or non-numeric value returns `False`. For use with `changed=`, `P.StateComparison`, or `P.AttrComparison`. |
| `C.CrossedBelow` | `CrossedBelow(threshold: float)` | Two-argument condition. Returns `True` when `float(old) >= threshold > float(new)`. A missing or non-numeric value returns `False`. For use with `changed=`, `P.StateComparison`, or `P.AttrComparison`. |

No `C.InRange` condition exists. For range checks, combine two `C.Comparison` instances inside `P.AllOf`:

```python
--8<-- "pages/core-concepts/bus/snippets/filtering/range_check.py:range_check"
```

## Accessors (`A`)

An accessor is a callable `(event) -> value`, or a factory that takes arguments and returns one. Single-value accessors work with `P.ValueIs`, `P.IsPresent`, and `P.IsMissing`. Tuple-returning accessors (the `*_old_new` variants) work with `P.DidChange`. Some accessors are used directly (e.g., `A.get_state_value_new`); others are factories that require a call first (e.g., `A.get_attr_new("brightness")`). `Bus` helpers use accessors internally. Direct use is needed only when pointing a predicate at a non-standard field.

### State Value

Works with: `RawStateChangeEvent`.

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_state_value_old` | `get_state_value_old` | `Any \| MISSING_VALUE` | The old state string, or `MISSING_VALUE` when `old_state` is `None`. |
| `A.get_state_value_new` | `get_state_value_new` | `Any \| MISSING_VALUE` | The new state string, or `MISSING_VALUE` when `new_state` is `None`. |
| `A.get_state_value_old_new` | `get_state_value_old_new` | `tuple[Any, Any]` | `(old_state_value, new_state_value)` as a tuple. |

### State Object

Works with: `RawStateChangeEvent`.

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_state_object_old` | `get_state_object_old` | `HassStateDict \| None` | The full old state dict, or `None` when absent. |
| `A.get_state_object_new` | `get_state_object_new` | `HassStateDict \| None` | The full new state dict, or `None` when absent. |
| `A.get_state_object_old_new` | `get_state_object_old_new` | `tuple[HassStateDict \| None, HassStateDict \| None]` | Both state objects as a tuple. |

### Attribute

Works with: `RawStateChangeEvent`.

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_attr_old` | `get_attr_old(name: str)` | `Any \| MISSING_VALUE` | The named attribute from the old state; `MISSING_VALUE` when absent. |
| `A.get_attr_new` | `get_attr_new(name: str)` | `Any \| MISSING_VALUE` | The named attribute from the new state; `MISSING_VALUE` when absent. |
| `A.get_attr_old_new` | `get_attr_old_new(name: str)` | `tuple[Any, Any]` | `(old_attr, new_attr)` for the named attribute. |
| `A.get_attrs_old` | `get_attrs_old(names: Sequence[str])` | `dict[str, Any]` | A dict of the named attributes from the old state. Missing names map to `MISSING_VALUE`. |
| `A.get_attrs_new` | `get_attrs_new(names: Sequence[str])` | `dict[str, Any]` | A dict of the named attributes from the new state. Missing names map to `MISSING_VALUE`. |
| `A.get_attrs_old_new` | `get_attrs_old_new(names: Sequence[str])` | `tuple[dict, dict]` | Both attribute dicts as a tuple. |
| `A.get_all_attrs_old` | `get_all_attrs_old` | `dict[str, Any] \| MISSING_VALUE` | All attributes from the old state, or `MISSING_VALUE` when `old_state` is `None`. |
| `A.get_all_attrs_new` | `get_all_attrs_new` | `dict[str, Any] \| MISSING_VALUE` | All attributes from the new state, or `MISSING_VALUE` when `new_state` is `None`. |
| `A.get_all_attrs_old_new` | `get_all_attrs_old_new` | `tuple[dict \| MISSING_VALUE, dict \| MISSING_VALUE]` | Both full attribute dicts as a tuple. |

### Identity

Works with: `HassEvent` (any event).

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_domain` | `get_domain` | `str \| MISSING_VALUE` | The domain portion of the event (e.g., `"light"` from `"light.kitchen"`). |
| `A.get_entity_id` | `get_entity_id` | `str \| list[str] \| MISSING_VALUE` | The `entity_id` from the event payload, or from `service_data` for `CallServiceEvent`. A list only when a service call targets several entities. |
| `A.get_entity_ids` | `get_entity_ids` | `list[str] \| MISSING_VALUE` | The same entity IDs, always as a list. |
| `A.get_context` | `get_context` | `HassContext` | The `HassContext` object (`id`, `parent_id`, `user_id`) from the event payload. |

### Service

Works with: `CallServiceEvent`.

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_service` | `get_service` | `str \| MISSING_VALUE` | The service name being called. |
| `A.get_service_data` | `get_service_data` | `dict[str, Any]` | The full `service_data` dict; an empty dict when the call carried no service data. |
| `A.get_service_data_key` | `get_service_data_key(key: str)` | `Any \| MISSING_VALUE` | A specific key from `service_data`; `MISSING_VALUE` when absent. |

### Other

| Accessor | Signature | Returns | Description |
|---|---|---|---|
| `A.get_path` | `get_path(path: str)` | `Any \| MISSING_VALUE` | Extracts a nested value by dot-separated path (e.g., `"payload.data.new_state.attributes.brightness"`); `MISSING_VALUE` on any access failure. |
| `A.get_all_changes` | `get_all_changes(exclude: Sequence[str] = DEFAULT_EXCLUDE)` | `dict[str, Any]` | A recursive diff between old and new state. Each changed key maps to `(old_value, new_value)`; a key that holds a dict in both states, such as `attributes`, maps to a nested dict of the same shape. Excludes `last_reported`, `last_updated`, `last_changed`, and `context` by default. |

`get_path` works with any event type. `get_all_changes` works with `RawStateChangeEvent`.

For writing custom accessors, see [Custom Extractors](custom-extractors.md).

## See Also

- [Filtering](filtering.md). How predicates, conditions, and accessors compose in practice.
- [Custom Extractors](custom-extractors.md). Writing accessors for non-standard event fields.
