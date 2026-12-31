# Managing Helpers

Home Assistant helpers (`input_boolean`, `input_number`, `input_text`, `input_select`,
`input_datetime`, `input_button`, `counter`, `timer`) are persistent entities stored in
HA's `.storage/` directory. They survive restarts and appear in the HA UI.
`self.api.helpers` is a [`HelperClient`][hassette.api.helpers.HelperClient] with 4 generic
CRUD methods (`list`, `create`, `update`, `delete`) covering all 8 domains, plus 3 counter
shortcuts (`increment`, `decrement`, `reset`). Each CRUD method dispatches to the right
domain from its argument: a domain string for `list`/`delete`, a typed params model for
`create`/`update`. `create` and `update` return the domain-specific record type, `list`
returns a list of them, and `delete` returns `None`.

The record and params models import from `hassette.models.helpers`, and the Hassette
exceptions on this page import from `hassette.exceptions`. `ValidationError` is Pydantic's.

## Creating a Helper on Startup

The most common pattern provisions a helper once during [`on_initialize`](../apps/lifecycle.md) (the app startup hook), then holds the
returned record — a Pydantic model with the helper's `id`, `name`, and configuration — for the app's lifetime. Because helpers persist across restarts, the
idempotent approach checks for an existing record before creating:

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/bootstrap_helper.py"
```

`on_initialize` calls `ensure_vacation_mode()` and stores the record on `self.vacation_mode`.
`helpers.list("input_boolean")` fetches all `input_boolean` records from Home Assistant. The loop exits early if a matching id is found, so `helpers.create(...)` only runs on first startup.

!!! warning "Concurrent provisioning"
    When two apps run the same list-then-create sequence simultaneously, both may pass
    the gap between list and create. HA does not raise an error. It silently appends `_2`
    to the second helper's id. No error code signals the collision. The correct mitigation
    is naming discipline: each helper's name should carry a prefix unique to its owning app
    (for example, `motionapp_cycles` rather than `cycles`), and only one app should ever
    provision a given helper.

## Common Pitfalls

**HA auto-suffixes on name collision.** When `helpers.create(...)` receives a `name` that
slugifies to an `id` already in storage, HA does not raise an error. It silently
appends `_2`, `_3`, and so on until it finds a free slot. Two concurrent creators of
the same-named helper both succeed, leaving two semantically-duplicate records. There
is no `name_in_use` error code to catch. Each helper's name should carry a prefix
unique to its owning app, and only one app should provision it.

**`helper_id` is the storage id, not the `entity_id`.** `helpers.update` and
`helpers.delete` take the record's `id` field (`"vacation_mode"`), not the entity id used
in states and automations (`"input_boolean.vacation_mode"`). Passing the `entity_id` raises
`CommandRejectedError(code="not_found")`. The two often look alike, but nothing keeps them in
sync: renaming the entity under Settings → Entities changes only the `entity_id`, and name
collisions can give the stored `id` and the `entity_id` different suffixes. Stripping the
domain from an `entity_id` is not a reliable way to get the stored `id`;
`helpers.list(domain)` returns every record with its stored `id`.

**`CreateInputDatetimeParams` requires `has_date=True` or `has_time=True`.** Both
fields `False` raises `ValidationError` at construction time, before any network call.
`UpdateInputDatetimeParams` does not enforce it, because an update keeps the stored value of
every field it leaves out. Home Assistant checks the merged record.

**Leaving a field out vs passing `None`.** On `update`, an omitted field keeps its stored
value. An optional field passed as `None` goes back to Home Assistant's default:
`UpdateCounterParams(icon=None)` removes the counter's icon. `None` for a required field
(`name`, `input_number`'s `min`/`max`, `input_select`'s `options`) raises
`CommandRejectedError`. On `create`, an omitted field is not sent at all, while one passed
as `None` is sent as `null`.

**`CounterRecord` and [`CounterState`][hassette.models.states.counter.CounterState] are two different models.** `CounterRecord`
represents stored configuration, returned by `helpers.list("counter")`, `helpers.create(...)`, and
`helpers.update(...)`. `CounterState` represents the live runtime value, returned by
`get_state("counter.mycounter")`. Config updates apply immediately: the state's
attributes reflect them and the current value is clamped to any new `minimum` or
`maximum`. Updating `initial` does not change the current value; the next
`helpers.reset` (or an HA restart without `restore`) uses it. `helpers.increment`,
`helpers.decrement`, and `helpers.reset` are immediate but do not modify stored config.

**Helper creation persists across HA restarts.** HA stores helpers in `.storage/`.
A helper created during `on_initialize` is still present on the next run. The
idempotent bootstrap pattern in [Creating a Helper on Startup](#creating-a-helper-on-startup)
exists for this reason.

**A create, update, or delete can end with its outcome unknown.** Hassette sends each of these
exactly once. If Home Assistant's reply never arrives, the call raises
[`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError], meaning the change was sent but
nobody can say whether it applied. It comes as one of two subclasses:
[`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError] when the reply timed out, or
[`ResponseLostError`][hassette.exceptions.ResponseLostError] when the WebSocket disconnected while
waiting. Catch `OutcomeUnknownError` to handle both, then call `helpers.list(domain)` to see
whether the change landed:

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/outcome_unknown.py:recover"
```

!!! warning "The change may already have applied"
    Don't re-send a create, update, or delete after an `OutcomeUnknownError` without checking
    first. A re-sent create that already landed makes a duplicate helper with a `_2` id, and a
    re-sent delete that already landed raises `CommandRejectedError(code="not_found")`.

A call made while the WebSocket is disconnected raises
[`CommandNotSentError`][hassette.exceptions.CommandNotSentError] instead. So does an update whose
read of the stored record gets no answer. Neither call left Hassette, so both are safe to send
again once the connection is back.

## CRUD Operations

The create, list, update, and delete pattern is identical across all 8 domains. The
examples below use `input_boolean`; the same `helpers.*` methods apply to every domain in
the [reference table](#all-supported-domains) — only the domain string or params model
type changes. Each fragment runs inside an `async` method of an `App`, such as
`on_initialize`.

### Create

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/create_helper.py"
```

The returned `InputBooleanRecord` carries the `id` HA assigned, typically the slugified
form of the `name` passed in, for example `"vacation_mode"`. Storing or logging the `id`
is useful, as `helpers.list("input_boolean")` is the only retrieval path if the id is not cached.

### List

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/crud_operations.py:list"
```

`helpers.list(domain)` returns all records for the domain, regardless of which app created them.

### Update

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/crud_operations.py:update"
```

`helpers.update(helper_id, params)` accepts a `helper_id` string (the stored `id` field, not the
display name or the `entity_id`; see [Common Pitfalls](#common-pitfalls)) and a params object
holding only the fields to change. Omitted fields keep their stored values. `Update*Params`
models import from `hassette.models.helpers`, like the create models.
Home Assistant replaces the whole stored record on update, so Hassette reads the record first
and sends it back with the changes applied. A `helper_id` that does not exist raises
`CommandRejectedError(code="not_found")`, and a read that gets no answer raises
`CommandNotSentError`. Nothing is sent in either case.

!!! warning "Concurrent edits to the same helper are lost"
    An edit made to the same helper between that read and the write (in the Home Assistant UI,
    or by another app or client) is overwritten with the values Hassette read. Updates are safe
    when each helper has one writer and its configuration isn't edited in the UI while an app
    updates it. A lock inside an app doesn't help, because UI edits never pass through it.

### Delete

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/crud_operations.py:delete"
```

`helpers.delete(domain, helper_id)` returns `None`. Like `update`, it takes the stored `id`, not
the `entity_id`. It raises `CommandRejectedError(code="not_found")` if the id is absent from storage.

### All Supported Domains

`HelperClient` exposes 7 methods. `list` and `delete` dispatch on a domain string; `create`
and `update` dispatch on the params model's type — passing `CreateCounterParams` routes the
call to the `counter` domain and returns a `CounterRecord`, no domain argument needed.

| Method | Signature | Dispatches on |
|---|---|---|
| `helpers.list` | `list(domain: HelperDomain) -> list[Record]` | `domain` string |
| `helpers.create` | `create(params: Create*Params) -> Record` | `type(params)` |
| `helpers.update` | `update(helper_id: str, params: Update*Params) -> Record` | `type(params)` |
| `helpers.delete` | `delete(domain: HelperDomain, helper_id: str) -> None` | `domain` string |
| `helpers.increment` | `increment(entity_id: str) -> None` | n/a (counter only) |
| `helpers.decrement` | `decrement(entity_id: str) -> None` | n/a (counter only) |
| `helpers.reset` | `reset(entity_id: str) -> None` | n/a (counter only) |

`HelperDomain` is the literal union of the 8 supported domain strings: `input_boolean`,
`input_number`, `input_text`, `input_select`, `input_datetime`, `input_button`, `counter`,
`timer`. Passing an unsupported string is a type error under Pyright, since `HelperDomain`
rejects it at the call site before the code ever runs.

`@overload` declarations on each method narrow the return type per domain — `helpers.list("counter")`
returns `list[CounterRecord]`, not a generic `list[BaseModel]`. The params models for
`create` and `update` live in `hassette.models.helpers` (for example
`CreateInputBooleanParams`, `UpdateCounterParams`) and need an explicit import at each call
site — see the collapsible reference table below for the full list.

## Counter Shortcuts

`helpers.increment`, `helpers.decrement`, and `helpers.reset` operate on the live entity
state, not stored configuration. They call HA's `counter` service domain and take effect
immediately:

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/counter_shortcuts.py"
```

The app finds its counter by the stored `id` and increments it by `entity_id`, so it holds the
two separately. A new counter named `motionapp_cycles` gets the `entity_id`
`counter.motionapp_cycles` unless another entity already has it. A rename or a name collision
can make the two differ (see [Common Pitfalls](#common-pitfalls)). In that case,
`cycle_counter_entity` in the [app's configuration](../apps/configuration.md) needs the
counter's current `entity_id`. The stored `id` stays the same.

!!! warning "A wrong `entity_id` raises no error"
    When no entity has the `entity_id`, Home Assistant accepts the call and no counter changes.
    `increment`, `decrement`, and `reset` return normally. The only sign is a warning in Home
    Assistant's log, such as `Referenced entities counter.motionapp_cycles are missing or not
    currently available`. [`self.api.entity_exists(entity_id)`](methods.md#entity_existsentity_id)
    returns `False` for a missing entity.

Timer actions (`timer.start`, `timer.pause`, `timer.cancel`) are not wrapped as
shortcuts. They go through `call_service` directly:

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/timer_call_service.py:timer"
```

Counter shortcuts are high-frequency operations. The shorter call site makes a difference
when a handler runs on every motion event. Timer actions are typically one-off; the full
`call_service` signature makes the intent explicit at those call sites.

## Testing

`AppTestHarness` exposes a `seed_helper(record)` method that pre-populates the harness's
helper store. The harness derives the domain from the record's class, so no `domain`
parameter is needed.

The tests below run `VacationModeApp`, the app from [Create](#create). `my_apps.vacation_mode`
stands for the module that defines the app. The tests are async, so pytest needs the setup in
[Write Your First Test](../../testing/index.md#install):

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/testing_harness.py"
```

By default the harness runs `on_initialize` before the test body starts. `seed_helper` then adds
to a store that already holds any helpers the app created. Seeding an id the app already created
raises `ValueError`. A different id avoids the collision.

`harness.api.helpers.update` changes the stored configuration of a helper the app already
created. It doesn't change the entity's state:

```python
--8<-- "pages/core-concepts/api/snippets/managing-helpers/testing_update_created.py"
```

With `start_app=False`, helpers seeded before `await harness.start_app()` are in the store when
`on_initialize` reads it (see
[Arranging Before the App Starts](../../testing/harness.md#arranging-before-the-app-starts)).
An app that checks for the helper before creating it, as in
[Creating a Helper on Startup](#creating-a-helper-on-startup), uses the seeded one.
`VacationModeApp` above always calls `create`, so it gets a second helper with the id
`vacation_mode_2`, as it would from Home Assistant.

Seeded records are stored as deep copies. Later mutations to the record passed into
`seed_helper` do not affect harness state.

Record models hold what Home Assistant stores. Fields Home Assistant fills in default to its
values, so `CounterRecord(id="visits", name="Visits")` has `step=1`, and an
`InputDatetimeRecord` needs `has_date=True` or `has_time=True`, as on create.

??? note "Typed model reference"

    Each domain exposes three Pydantic model classes in `hassette.models.helpers`:

    | Model | Purpose | `extra` policy |
    |---|---|---|
    | `{Domain}Record` | Stored configuration returned by `helpers.list`, `helpers.create`, and `helpers.update` | `"allow"`: unknown HA fields pass through |
    | `Create{Domain}Params` | Required and optional fields for a create call | `"forbid"`: typos raise `ValidationError` at construction |
    | `Update{Domain}Params` | Partial update payload with all fields optional | `"ignore"`: extra fields from round-tripped records are silently dropped |

    The create model for each domain takes these fields:

    | Domain | Create model | Required | Optional |
    |---|---|---|---|
    | `input_boolean` | `CreateInputBooleanParams` | `name` | `icon`, `initial` |
    | `input_number` | `CreateInputNumberParams` | `name`, `min`, `max` | `initial`, `step`, `icon`, `unit_of_measurement`, `mode` |
    | `input_text` | `CreateInputTextParams` | `name` | `min`, `max`, `initial`, `icon`, `unit_of_measurement`, `pattern`, `mode` |
    | `input_select` | `CreateInputSelectParams` | `name`, `options` | `initial`, `icon` |
    | `input_datetime` | `CreateInputDatetimeParams` | `name` | `has_date`, `has_time`, `icon`, `initial` |
    | `input_button` | `CreateInputButtonParams` | `name` | `icon` |
    | `counter` | `CreateCounterParams` | `name` | `icon`, `initial`, `minimum`, `maximum`, `step`, `restore` |
    | `timer` | `CreateTimerParams` | `name` | `icon`, `duration`, `restore` |

    Each `Update{Domain}Params` model has the same fields as its create model, all optional.
    `CreateInputDatetimeParams` also needs `has_date=True` or `has_time=True`.
    `counter` spells its bounds `minimum` and `maximum`, while `input_number` and `input_text` use `min` and `max`.

    Omitting a field and passing it as `None` mean different things; see
    [Common Pitfalls](#common-pitfalls).

## See Also

- [API Overview](index.md): when to use `self.api` vs `self.states`
- [API Methods](methods.md): `call_service` for timer actions and other service calls
- [Testing Apps](../../testing/index.md): full harness documentation
- [Apps](../apps/index.md): lifecycle hooks including `on_initialize`
- [Buttons, Switches and Sensors](../apps/integration-entities.md): entities an app declares through the Hassette integration, and when to use them instead of helpers
