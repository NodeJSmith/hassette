# App Store: Patterns & Examples

Practical patterns for `self.store`, the async key-value store available on every `App` instance. Each pattern addresses a specific problem with a complete, runnable example. The [Overview](index.md) covers setup, TTL, and basic usage.

`self.now()` returns the current time as a [`ZonedDateTime`](https://whenever.readthedocs.io/) from the `whenever` library. It is timezone-aware and supports arithmetic, and the time-based patterns below use it for timestamp comparisons. The store keeps a `ZonedDateTime` as an ISO string, so each pattern parses or validates it back on read (see [What Can Be Stored](index.md#what-can-be-stored)).

## Rate-Limiting Notifications

A leak or alarm sensor can fire repeatedly during a single incident. Storing a timestamp in the store prevents duplicate notifications from going out during a cooldown window:

```python
--8<-- "pages/core-concepts/store/snippets/store_rate_limit.py"
```

`mobile_app_phone` is a placeholder for a real notify service, which Home Assistant names `mobile_app_<device>`. The app needs a service name from its own Home Assistant instance, and [`get_notify_services()`](../api/methods.md#get_notify_services) lists the valid ones. `call_service` does not wait for Home Assistant to confirm the call, so a wrong name fails silently. The cooldown log lines still appear, but no notification arrives.

`P` is `hassette.event_handling.predicates` — helper functions that filter which events trigger a handler (see [Predicates](../bus/filtering.md)). `P.StateTo("on")` fires the handler only when the entity transitions to `"on"`.

`await self.store.get(key)` returns `None` on the first call, so the notification goes out immediately. The timestamp is written after sending. On later triggers, `type=ZonedDateTime` reads the stored timestamp back as a `ZonedDateTime`, and the handler compares it against the cooldown threshold — `last_sent > self.now().subtract(hours=4)` is true when the last notification was sent less than 4 hours ago. For per-entity rate limiting, include the entity ID in the key: `f"last_notification:{entity_id}"`.

## Persistent Counters

A counter stored only in an instance variable resets to zero whenever Hassette restarts. Loading from the store at initialization and writing back on every increment makes the counter survive restarts:

```python
--8<-- "pages/core-concepts/store/snippets/store_counter.py"
```

`await self.store.get("motion_count", default=0)` returns the stored value, or `0` when no entry exists yet. Each call to `on_motion` increments the in-memory counter and immediately writes the new value to disk. Restart Hassette and check the logs — `"Motion count restored: N"` confirms the counter survived.

## Reusing API Responses

External APIs impose rate limits. Storing the response alongside a timestamp lets the app reuse it while the data is still fresh:

```python
--8<-- "pages/core-concepts/store/snippets/store_api_response.py"
```

`get_weather` checks the store first. The entry is a `WeatherEntry` model holding the fetch time and the forecast. `type=WeatherEntry` rebuilds it from the stored JSON, including the `ZonedDateTime`. When `fetched_at` falls within the 30-minute window, the stored forecast is returned without a network call. A stale or absent entry triggers a fresh fetch and overwrites the stored entry.

## Expiring Entries

Two approaches exist for expiring stored entries, depending on whether access to the timestamp is needed.

For automatic expiry, `self.store.set()` accepts a `ttl` parameter in seconds. The entry is removed the moment it's read past that window:

```python
--8<-- "pages/core-concepts/store/snippets/store_expire.py:expire"
```

When the timestamp is needed for display or custom staleness logic, storing it explicitly alongside the value works better:

```python
--8<-- "pages/core-concepts/store/snippets/store_expiring.py"
```

`get_fresh_data` rebuilds the `Stamped` model, compares `stored_at` against the age limit, and returns `None` when the entry is too old. The caller decides whether to re-fetch.

## Storing Complex Data

Dataclasses and pydantic models with typed fields work well for structured app state. The store writes them as JSON objects, and `type=` rebuilds them on read:

```python
--8<-- "pages/core-concepts/store/snippets/store_complex_data.py"
```

`replace()` from `dataclasses` produces a new `EnergyStats` object rather than modifying the existing one. The store write only happens after the new object is fully constructed. A runtime error before the write leaves the previous value intact.

## Load Once, Write on Shutdown

A store read is a SQLite read plus a JSON decode. For values read many times per second, loading into an instance variable at initialization avoids repeated reads:

```python
--8<-- "pages/core-concepts/store/snippets/store_performance.py"
```

`on_initialize` reads from the store once. `cast` tells the type checker the stored dict holds strings, which is safe here because the app only ever stores plain JSON under this key. All access during the run uses the in-memory copy. `on_shutdown` — the lifecycle hook that mirrors `on_initialize`, called when Hassette stops cleanly — writes the final state back.

A crash, power loss, or hard kill skips `on_shutdown`, so a shutdown-only write loses every change from that run. Values that must survive an unclean stop need a write on every change instead.

Counters and accumulators write on every change, as [Persistent Counters](#persistent-counters) does. The count lives in an instance variable, and each increment writes the new value to the store. Within Hassette's single async event loop, two handlers that touch the same key between `await` points cannot interleave. When an `await` falls between a store read and its write, the last write wins and an increment is lost.

## Troubleshooting

### Values Not Persisting

If values do not survive a restart, check six common causes:

- **Write targets a local variable instead of `self.store`.** Verify the call is `await self.store.set("key", value)`, not an assignment to a local dict.
- **Missing `await`.** `self.store.set(...)` without `await` returns a coroutine object and never runs: no exception and no write. The only signal is a log line containing `RuntimeWarning: coroutine 'AsyncStore.set' was never awaited`. Every data method on `self.store` is a coroutine.
- **Exception during initialization.** The app may raise before the write executes. Check `hassette log --app <key>` for errors. A `StoreRefusedError` there means Hassette refused a damaged or newer store file (see [Damaged or Newer Store Files](index.md#damaged-or-newer-store-files)).
- **No `store.db` file exists.** After the app first starts, `{data_dir}/{app_key}/{instance_name}/store/` holds a `store.db` file. A missing file means the app never started. `data_dir` is a global setting (see [Data Directory and Upgrades](../configuration/index.md#data-directory-and-upgrades)).
- **Store directory lacks write permissions.** Check `ls -la {data_dir}/{app_key}/{instance_name}/store/` — the Hassette process must own the directory.
- **Stored value can't be serialized.** A value pydantic can't serialize raises `TypeError` at `set`, naming the key and the type. Locks, functions and plain classes with no pydantic support all raise it. An open file is the exception: it is stored as a list of its lines, which uses up the handle.

### A Stored Value No Longer Fits Its Type

A typed `get` or `get_or_set` raises pydantic's `ValidationError` when the row was written before the app's model changed, such as after a renamed or newly required field. The error's note names the key. The row stays in place and `get_or_set` skips its creator, so the error repeats until something replaces the row. If the value can be recomputed, catch the error, delete the key and call again. Here `Forecast` is the app's own model and `fetch_forecast` its own async creator:

```python
--8<-- "pages/core-concepts/store/snippets/store_stale_row.py:import"

--8<-- "pages/core-concepts/store/snippets/store_stale_row.py:recover"
```

A `ValidationError` whose note says "creator result for store key" has a different cause: the creator returned something that doesn't fit `type`. Nothing was stored, so fix the creator, not the row.

### Store Grows Large

The store has no size limit, and nothing purges expired entries in the background. An expired entry is removed only when its key is next read. A `ttl` keeps stale values from being returned, but it frees the row only for keys read again. `await self.store.invalidate(*keys)` deletes keys that are no longer read. `await self.store.clear()` deletes all entries and reclaims disk space (it runs `VACUUM` and truncates the WAL after deleting, so the file actually shrinks).

## See Also

- [App Store Overview](index.md). How it works, what can be stored, TTL configuration.
- [Global Settings](../configuration/index.md). `data_dir` reference.
