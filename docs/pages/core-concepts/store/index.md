# App Store

`self.store` keeps values that survive app restarts — counters, timestamps, API responses, user preferences. Every `App` instance gets one automatically, backed by its own SQLite database file. No setup required.

Values are stored as JSON. A read with `type=` rebuilds the stored value as that type, such as a model, dataclass, set or datetime. A read without `type=` returns plain JSON data (see [What Can Be Stored](#what-can-be-stored)). Renaming or moving a class never makes a stored value unreadable.

For real-time Home Assistant entity state, [`self.states`](../states/index.md) is the right tool. `self.store` is for app data, not entity state.

## Basic Usage

Every data method on `self.store` is `async` and must be awaited:

```python
--8<-- "pages/core-concepts/store/snippets/store_basic_usage.py"
```

`get` returns `None` when a key is missing, or the value passed as `default` when one is given. `type=ZonedDateTime` reads the stored datetime back as a `ZonedDateTime`. `set` stores a value indefinitely unless a `ttl` is given or a default TTL is configured (see [TTL and Expiration](#ttl-and-expiration) below). `delete` removes a key; deleting a missing key is a no-op.

## Instance-Scoped Directories

Each app instance gets its own store directory and its own SQLite file. Two instances of the same `WeatherApp` class — say, one per city — do not share stored data, so a key like `"last_forecast"` in one instance never collides with another's copy.

The default directory is `{data_dir}/{app_key}/{instance_name}/store/store.db`. `app_key` is the name of the app's table in `hassette.toml`, such as `weather` in `[hassette.apps.weather]`. Reordering `config` blocks leaves each instance's store with it, and renaming an instance starts a new store.

!!! warning "Device names on Windows"
    On a native Windows host, an instance named after a reserved device, such as `con`, `nul` or `aux`, has an unusable default store directory. Another instance name or an explicit `store_key` avoids the problem.

`store_key` on an app's section in `hassette.toml` overrides the default directory. Hassette uses it as-is with no instance name appended, so the file lives at `{data_dir}/{store_key}/store/store.db`.

The most common reason is keeping stored data across an app rename. The old file sits under the old `app_key` and the instance name, so the `store_key` that reaches it is `<old app_key>/<instance_name>`. Here the app was renamed from `weather_v1` to `weather`:

```toml
--8<-- "pages/core-concepts/store/snippets/store_key_override.toml"
```

A `store_key` that matches no existing directory starts an empty store without any error. Two apps that resolve to the same `store_key` share one store file. Sharing is usually a mistake, so Hassette logs a startup warning when different `app_key` values resolve to the same `store_key`.

Intentional sharing is declared with `store_shared = true` on every app that shares the key:

```toml
--8<-- "pages/core-concepts/store/snippets/store_shared.toml"
```

The warning is skipped only when every app sharing the key sets `store_shared`. When any of them omits it, the warning still fires and names the apps missing the flag. A new app that accidentally lands on a shared key is still caught.

## Lazy Population with `get_or_set`

`get_or_set` reads a key, and on a miss, calls an async function to compute the value, stores it, and returns it:

```python
--8<-- "pages/core-concepts/store/snippets/store_get_or_set.py:get_or_set"
```

`fetch_weather` only runs when the key is missing or the entry expired. Subsequent calls within the TTL window return the stored value without calling `fetch_weather` again. `get_or_set` takes `type=` the same way `get` does. The call that ran `fetch_weather` returns what every later call returns: the value rebuilt as `type`, or its JSON form without `type=`. With `type=`, `get_or_set` checks the creator's result against `type` before storing it. A result that doesn't fit raises pydantic's `ValidationError` and stores nothing, so the next call runs the creator again. A stored row that no longer fits `type` also raises, without calling the creator. [A Stored Value No Longer Fits Its Type](patterns.md#a-stored-value-no-longer-fits-its-type) shows how to rebuild it.

## TTL and Expiration

`set` accepts a `ttl` parameter in seconds:

```python
--8<-- "pages/core-concepts/store/snippets/store_expire.py:expire"
```

The entry expires after the given number of seconds; `get` returns `None` for an expired key and removes it from storage. Three levels resolve the default when `ttl` is omitted, in order:

1. The per-call `ttl` argument to `set`
2. The app subclass's `default_store_ttl` class attribute
3. `default_store_ttl` in `hassette.toml` (a global fallback under `[hassette]`)

When none of these are set, entries persist indefinitely. Both `default_store_ttl` settings are in seconds, like `ttl`. A class-level default applies to every `set` call in the app that omits `ttl`:

```python
--8<-- "pages/core-concepts/store/snippets/store_default_ttl.py"
```

The global fallback covers every app that sets no class-level default:

```toml
--8<-- "pages/core-concepts/store/snippets/store_global_ttl.toml"
```

!!! warning "`ttl=0` deletes, it doesn't store"
    `set(key, value, ttl=0)` deletes any existing entry at `key` and does not store the new value. Use `delete(key)` if that's the intent — `ttl=0` exists to let a computed TTL of zero (e.g., "already expired") behave the same way.

## Synchronous Access

[`AppSync`](../apps/index.md#synchronous-apps) apps run their lifecycle hooks and handlers in a thread pool, without `async`/`await`. `self.store.sync` exposes the same methods as plain synchronous calls:

```python
--8<-- "pages/core-concepts/store/snippets/store_sync.py:sync"
```

`self.store.sync` opens its own connection to the same SQLite file — it works from `AppSync` handlers, but calling it from inside a running event loop raises `RuntimeError`, matching the safety contract of `self.bus.sync`, `self.scheduler.sync`, and `self.api.sync`.

## What Can Be Stored

`set` takes anything pydantic can serialize to JSON:

- JSON types: `str`, `int`, `float`, `bool`, `None`, `list`, and `dict`
- `tuple`, `set` and `frozenset`, stored as JSON arrays
- Enums, stored as their values
- Pydantic models and dataclasses
- [`whenever`](https://whenever.readthedocs.io/) types such as `ZonedDateTime` and `Instant`, stored as ISO strings
- Any of these nested inside each other

A value pydantic can't serialize, such as a plain class with no pydantic support, raises `TypeError` at `set`. The message names the key and the type.

The type a value had is not stored, so a read names it with `type=`. `get` validates the stored JSON into that type and returns it, nested types included:

```python
--8<-- "pages/core-concepts/store/snippets/store_rebuild.py:types"

# ...

--8<-- "pages/core-concepts/store/snippets/store_rebuild.py:rebuild"
```

`type=LightSnapshot` turns the stored list back into a tuple and the ISO string back into a `ZonedDateTime`. `type=set[str]` turns the stored list back into a set. `default=set[str]()` is an empty set that type checkers read as `set[str]`; a bare `set()` would widen the result's type. The rebuilt value equals the one that was stored. `type=` accepts anything pydantic validates, including dataclasses, enums, `dict[str, Model]` and `strict=True` models.

A `default` applies only when the row is missing or expired, and it's returned as-is. A stored `None` is a present row, not a missing one. With a `type` that doesn't allow `None`, it raises like any other row that doesn't fit. Use `type=X | None` to read values that can be `None`. A stored row that doesn't fit `type` raises pydantic's `ValidationError`, a `ValueError` subclass, and the row stays in place. The app catches it and picks its own fallback.

`get` without `type=` returns the stored JSON as plain Python data (`dict`, `list`, `str`, `int`, `float`, `bool` or `None`). A set comes back as a list, a dataclass as a dict, and a datetime as a string. This raw path suits values that were plain JSON when stored.

!!! warning "An untyped read changes the type silently"
    A read without `type=` gets the JSON form. Most misuse fails loudly, such as `.brightness` on a dict. Identity and type checks on an untyped read don't: `value is Mode.AWAY` is `False` for the stored string `"away"`, and `isinstance(value, set)` is `False` for a stored list. Any value that wasn't plain JSON when it was stored needs `type=` on its reads.

A few types change shape on the way through JSON:

- `dict` keys that aren't strings are stored as strings, so `{1: "x"}` reads back as `{"1": "x"}`. `type=dict[int, str]` rebuilds the integer keys.
- Distinct keys that become the same string collapse to the last one: `{1: "a", "1": "b"}` reads back as `{"1": "b"}`.
- A model field annotated with a base class keeps a subclass's extra fields on disk. A typed read rebuilds it as the base class unless the field is a [discriminated union](https://docs.pydantic.dev/latest/concepts/unions/#discriminated-unions).
- `NaN` and `±inf` are stored as the non-standard tokens `NaN` and `Infinity`, and read back as floats. A strict JSON reader outside Hassette rejects them.

### How Reads Are Typed

A read with `type=T` is typed as `T`. `get` without a default reads as `T | None`, and `get` with a default reads as `T` or the default's type. `get_or_set` with `type=T` reads as `T`, and its creator is expected to return `T`.

`type=` also takes forms that aren't a class, such as `Instant | None`, `Literal["on", "off"]` or `Annotated[...]`. Pydantic validates them the same way, but the read is typed as `Any`, so annotate the variable that receives it. `type=None` is a typed read too: it returns a stored `None` and raises for anything else.

Without `type=`, a `str`, `int`, `float` or `bool` `default` types the read as that type: `await self.store.get("count", default=0)` reads as `int`. A `StrEnum` or `IntEnum` default narrows too, to the enum, but the read returns the plain value, and `type=` with the enum class rebuilds the member. Every other untyped read is typed as pydantic's `JsonValue`, including a read with no default and one whose default is a list or dict. A type checker then flags container reads until they pass `type=`, or casts them when they hold only plain JSON. `get_or_set` follows the same rule for its creator's return type.

On an untyped read, the type checker takes the default's type on trust. A stored value is returned as stored even when a default is passed. A key that can hold another type needs `type=`, which checks the stored value at runtime.

## Testing Apps That Use the Store

[`AppTestHarness`](../../testing/harness.md) runs an app against a real store in a temporary directory. Its `store=` argument writes values in before the app starts, so `on_initialize` reads them. [Seeding the App Store](../../testing/harness.md#seeding-the-app-store) shows it.

Code that takes a store outside an app is typed against `AsyncStore`, or `SyncStore` for the synchronous facade. Both are imported from `hassette.store`. An `AsyncStore` opens on any path, so a test can build one without an app:

```python
--8<-- "pages/core-concepts/store/snippets/store_standalone.py:standalone"
```

`initialize` opens the file and `close` releases it.

## Unreadable Values

A row whose bytes aren't JSON raises `ValueError` from `get` and `get_or_set`, naming the key. With `type=`, the error is pydantic's `ValidationError`, a `ValueError` subclass, with a note naming the key. Hassette always writes JSON, so this means the file was damaged or something outside Hassette wrote the row. The row stays in place, and `get_or_set` doesn't call its creator. `delete` removes the row.

## Damaged or Newer Store Files

Hassette checks each store file when the app starts, before writing anything to it. A file that SQLite reports as damaged, or one written by a newer Hassette, is refused. The refusal raises [`StoreRefusedError`][hassette.exceptions.StoreRefusedError]. The instance fails to start, with the file's path and the problem as the reason. Every instance that shares the file fails the same way.

Hassette never deletes, moves or recreates a refused file, so the data in it stays recoverable. Recovery means stopping Hassette, then restoring the file and its `-wal` and `-shm` companions from a backup, or deleting all three. A deleted file starts the store empty at the next start. [Troubleshooting](../../troubleshooting.md#store-file-refused) covers each case.

Writes use SQLite's `synchronous = NORMAL` setting, the same as the telemetry database. A crash or restart can't corrupt the file.

!!! warning "A power cut can roll back recent writes"
    After a power cut or an operating system crash, the last few `set()` calls before it can be lost. The file itself stays intact.

## Verify It Works

A run counter shows whether stored data survives a restart. This app reads `run_count`, stores it incremented, and logs the new value:

```python
--8<-- "pages/core-concepts/store/snippets/store_run_count.py"
```

Restart Hassette, then read the app's log:

```
hassette log --app my_app --since 1h
```

`my_app` stands for the app's key in `hassette.toml`, the `<key>` in `[hassette.apps.<key>]`.

Each restart logs a count one higher than the last. A count stuck at `1` means the store file isn't persisting.

Hassette logs one INFO line, `Created empty store at <path>`, when an app's store file is created. Normal reads and writes produce no log output.

## See Also

- [Patterns & Examples](patterns.md). Rate-limiting, counters, complex data, expiring entries, and troubleshooting.
- [Global Settings](../configuration/index.md). `data_dir` reference.
- [States](../states/index.md). Real-time HA entity state (not the store).
