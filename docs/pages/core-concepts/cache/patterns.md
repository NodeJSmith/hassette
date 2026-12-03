# App Cache: Patterns & Examples

Practical patterns for `self.cache`, the async key-value store available on every `App` instance. Each pattern addresses a specific problem with a complete, runnable example. The [Overview](index.md) covers setup, TTL, and basic usage.

`self.now()` returns the current time as a [`ZonedDateTime`](https://whenever.readthedocs.io/) from the `whenever` library. It is timezone-aware, picklable, and supports arithmetic — all time-based patterns below use it for timestamp comparisons.

## Rate-Limiting Notifications

A leak or alarm sensor can fire repeatedly during a single incident. Storing a timestamp in the cache prevents duplicate notifications from going out during a cooldown window:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_rate_limit.py"
```

`mobile_app_phone` is a placeholder for a real notify service, which Home Assistant names `mobile_app_<device>`. The app needs a service name from its own Home Assistant instance, and [`get_notify_services()`](../api/methods.md#get_notify_services) lists the valid ones. `call_service` does not wait for Home Assistant to confirm the call, so a wrong name fails silently. The cooldown log lines still appear, but no notification arrives.

`P` is `hassette.event_handling.predicates` — helper functions that filter which events trigger a handler (see [Predicates](../bus/filtering.md)). `P.StateTo("on")` fires the handler only when the entity transitions to `"on"`.

`await self.cache.get(cache_key)` returns `None` on the first call, so the notification goes out immediately. The timestamp is written after sending. On subsequent triggers, the handler compares the stored timestamp against the cooldown threshold — `last_sent > self.now().subtract(hours=4)` is true when the last notification was sent less than 4 hours ago. For per-entity rate limiting, include the entity ID in the key: `f"last_notification:{entity_id}"`.

## Persistent Counters

A counter stored only in an instance variable resets to zero whenever Hassette restarts. Loading from the cache at initialization and writing back on every increment makes the counter survive restarts:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_counter.py"
```

`await self.cache.get("motion_count", default=0)` returns the stored value, or `0` when no entry exists yet. Each call to `on_motion` increments the in-memory counter and immediately writes the new value to disk. Restart Hassette and check the logs — `"Motion count restored: N"` confirms the counter survived.

## API Response Caching

External APIs impose rate limits. Storing the response alongside a timestamp lets the app return a cached copy while the data is still fresh:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_api_response.py"
```

`get_weather` checks the cache first. The entry holds a tuple of `(timestamp, forecast)`. When the stored timestamp falls within the 30-minute window, the cached value is returned without a network call. A stale or absent entry triggers a fresh fetch and overwrites the cache entry.

!!! note "Typing cached values"
    The cache holds any picklable object, so `get()` cannot infer what a key contains. A read without a default is typed `Any | None`; annotate the target to narrow it, as `entry: WeatherEntry | None` does above. Passing a non-`None` `default=` types the result as the default's type: `await self.cache.get("count", default=0)` reads as `int`.

    The type checker takes the default's type on trust. A stored value is returned as-is even when a default is passed, so if a key can hold `None` (or a value of another type), annotate the read to include it.

## Expiring Entries

Two approaches exist for expiring cache entries, depending on whether access to the timestamp is needed.

For automatic expiry, `self.cache.set()` accepts a `ttl` parameter in seconds. The entry is removed the moment it's read past that window:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_expire.py:expire"
```

When the timestamp is needed for display or custom staleness logic, storing it explicitly alongside the value works better:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_expiring.py"
```

`get_cached_data` compares the stored timestamp against the configured TTL and returns `None` when the entry is stale. The caller decides whether to re-fetch.

## Storing Complex Data

The cache stores any picklable Python object. Dataclasses with typed fields work well for structured app state:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_complex_data.py"
```

`replace()` from `dataclasses` produces a new `EnergyStats` object rather than modifying the existing one. The cache write only happens after the new object is fully constructed. A runtime error before the write leaves the previous value intact.

## Load Once, Write on Shutdown

Cache access is a SQLite read. For values read many times per second, loading into an instance variable at initialization avoids repeated reads:

```python
--8<-- "pages/core-concepts/cache/snippets/cache_performance.py"
```

`on_initialize` reads from the cache once. All access during the run uses the in-memory copy. `on_shutdown` — the lifecycle hook that mirrors `on_initialize`, called when Hassette stops cleanly — writes the final state back.

A crash, power loss, or hard kill skips `on_shutdown`, so a shutdown-only write loses every change from that run. Values that must survive an unclean stop need a write on every change instead.

Counters and accumulators write on every change, as [Persistent Counters](#persistent-counters) does. The count lives in an instance variable, and each increment writes the new value to the cache. Within Hassette's single async event loop, two handlers that touch the same key between `await` points cannot interleave. When an `await` falls between a cache read and its write, the last write wins and an increment is lost.

## Troubleshooting

### Cache Not Persisting

If values do not survive a restart, check six common causes:

- **Write targets a local variable instead of `self.cache`.** Verify the call is `await self.cache.set("key", value)`, not an assignment to a local dict.
- **Missing `await`.** `self.cache.set(...)` without `await` returns a coroutine object and never runs: no exception and no write. The only signal is a log line containing `RuntimeWarning: coroutine 'AsyncCache.set' was never awaited`. Every data method on `self.cache` is a coroutine.
- **Exception during initialization.** The app may raise before the write executes. Check `hassette log --app <key>` for errors. A `StoreRefusedError` there means Hassette refused a damaged or newer cache file (see [Damaged or Newer Cache Files](index.md#damaged-or-newer-cache-files)).
- **No `cache.db` file exists.** After the first successful write, `{data_dir}/{app_key}/{instance_name}/cache/` holds a `cache.db` file. A missing file means no write has completed. `data_dir` is a global setting (see [Data Directory and Upgrades](../configuration/index.md#data-directory-and-upgrades)).
- **Cache directory lacks write permissions.** Check `ls -la {data_dir}/{app_key}/{instance_name}/cache/` — the Hassette process must own the directory.
- **Stored value is not picklable.** Unpicklable objects raise at write time. File handles, locks, sockets, and generators usually raise `TypeError`. Lambdas and other functions pickle cannot reference raise `pickle.PicklingError`, or `AttributeError` for local ones on Python 3.11-3.13.

### Cache Grows Large

The cache has no size limit, and nothing purges expired entries in the background. An expired entry is removed only when its key is next read. A `ttl` keeps stale values from being returned, but it frees the row only for keys read again. `await self.cache.invalidate(*keys)` deletes keys that are no longer read. `await self.cache.clear()` deletes all entries and reclaims disk space (it runs `VACUUM` and truncates the WAL after deleting, so the file actually shrinks).

## See Also

- [App Cache Overview](index.md). How it works, TTL configuration, lifecycle.
- [Global Settings](../configuration/index.md). `data_dir` reference.
