# Backpressure Policy

The `backpressure` parameter controls what a listener does when the bus
is saturated — when all of its dispatch slots are in use. Two policies are available: `"block"` and `"drop_newest"`.

```python
--8<-- "pages/core-concepts/bus/snippets/backpressure_drop.py:drop_newest_basic"
```

`on()` and its shorthands accept `backpressure=`: `on_state_change`,
`on_attribute_change`, `on_call_service`, and the others listed on
[Subscription Methods](methods.md). The one-shot `wait_for` does not.

## The Two Policies

### `block` — wait for a slot (default)

`block` is the default for all listeners. When the bus is saturated,
the dispatch loop waits until a slot opens, then runs the handler. A full bus
never costs an event; the price is latency.

Omitting `backpressure=` is identical to passing `backpressure="block"`.
Existing listeners see no behavior change.

```python
--8<-- "pages/core-concepts/bus/snippets/backpressure_drop.py:block_explicit"
```

`block` is the right policy for handlers that must not miss events — smoke
alarms, audit logs, or any handler where a dropped event leaves the system
in an incorrect state. It only covers a full bus. The default
[`mode="single"`](execution-modes.md) still drops an event that arrives while the
handler is running, so a handler that must process every event also needs
`mode="queued"`, which holds up to 10 waiting events.

### `drop_newest` — skip if saturated

`drop_newest` skips the event immediately when the bus is saturated.
No dispatch slot is acquired, no handler task is spawned, and one drop is
recorded on the listener. The dispatch loop continues to the next listener
without waiting.

```python
--8<-- "pages/core-concepts/bus/snippets/backpressure_drop.py:drop_newest_basic"
```

`drop_newest` is the right policy for high-frequency, low-value sensors where
missing one reading is acceptable — a power meter updating every 250 ms, a
temperature sensor that bursts readings during a storm. Under normal load,
every event dispatches; the drop only fires when the bus is already saturated.

## What "Saturated" Means

The dispatch slots are **global** — shared by all listeners across all
apps. `drop_newest` does not drop when *this listener alone* is busy. It drops
when the *whole bus* has no free slots.

The slot count is set by
[`lifecycle.max_concurrent_dispatches`](../configuration/index.md#event-filtering),
under `[hassette.lifecycle]` in `hassette.toml` (default 50).
The bus is saturated when that many handlers are running at once. A handler
waiting in [`wait_for`](methods.md#wait_fortopic) doesn't count, and neither
does an event waiting its turn behind a `mode="queued"` handler. A regular (non-async) handler in `wait_for` still occupies a
worker thread, and once every thread is waiting, new non-async handlers fill the
slots while they wait for one.

This is different from `throttle` and `debounce`, which are per-listener rate
controls that operate inside the handler invoker. `backpressure` acts
when an event asks for a slot, before any handler runs.

## Non-Obvious Properties

### Starvation under sustained load

A `drop_newest` listener may not run at all while the bus stays saturated.
Every event it receives during a saturation period is dropped. The listener
resumes only once a slot frees up.

Use `block` for handlers that must run at least once, even under load.

### Fan-out order affects which listener drops

Within a single event, the bus fans out to all matching listeners in sequence.
Each `drop_newest` listener checks for a free slot at the moment it is reached
in that sequence. A `block` listener earlier in the fan-out may take the last
slot; a `drop_newest` listener reached afterward then finds none
free and drops.

The effective contract is: "drop if no free slot at the instant this listener
is reached." Which listener drops within one event depends on dispatch order.
The bus walks routes from most to least specific. For `state_changed`, that is
the entity topic, then the domain wildcard, then the base topic. Within each
route, exact-topic listeners come before glob listeners.

### Signal type: latency vs. loss

`block` converts bus saturation into **latency**: handlers start later.
`drop_newest` converts it into **loss**: the handler never runs for that event.
Under either policy, Hassette logs a rate-limited `Event dispatch saturated`
warning, but the warning doesn't name a listener. A rising drop count shows
which `drop_newest` listener lost events.

A non-zero drop count in the [monitoring UI](../../web-ui/index.md) means the bus was saturated when
that listener's events arrived. Addressing the root cause — raising
`lifecycle.max_concurrent_dispatches`, speeding up slow handlers, or reducing
event volume — is preferable to accepting permanent drop rates.

### The UI's drop count is live-only

The drop count in the monitoring UI's Handlers tab resets to zero on every app
reload and process restart. Hassette also stores each app listener's drops in the
database as hourly counts, which survive restarts. `hassette listener <id> --misses`
lists them with the reason `backpressure`.

## Observability

The monitoring UI's Handlers tab shows a **Backpressure Dropped** cell for any
listener with a non-zero drop count. The cell pairs the raw count with a rate —
drops as a fraction of total activity — so a chronically-dropping listener is
visually distinct from one that dropped a single event under a brief spike.

![Listener detail panel with the Backpressure Dropped cell showing the drop count and rate](../../../_static/web_ui_backpressure_dropped.png)

The `backpressure_dropped_count` field is also available on the listener
summary returned by the web API. Only `drop_newest` listeners count drops, so
a zero count does not prove the bus never saturated: a `block` listener waits for
a slot without touching any counter. Saturation always logs a
rate-limited `Event dispatch saturated` warning, which is the signal to watch
when your listeners use `block`.

## Composition

### With `mode`

`backpressure` and [`mode`](execution-modes.md) operate at different points in
the dispatch pipeline and do not conflict.

- `backpressure` gates at the **dispatch slot** — before any task is
  spawned.
- `mode` governs **handler overlap** — what happens when a started invocation
  is still running when the next trigger arrives.

Both can be active at the same time:

```python
--8<-- "pages/core-concepts/bus/snippets/backpressure_drop.py:drop_newest_single"
```

A `drop_newest` listener that gets a slot still has its overlap
handled by `mode`. If the handler is still running when the next event arrives
(and that event gets a slot too), `single` drops the re-fire.

### With `debounce` and `throttle`

`debounce` and `throttle` are per-listener rate controls that fire inside the
invoker — after the dispatch slot. A debounced event that gets a slot
then waits the debounce window before dispatching; a saturated bus drops it
before debounce ever runs.

The two mechanisms are independent and do not interfere.

## See Also

- [Execution Modes](execution-modes.md): `mode=` — handler overlap behavior
- [Subscription Methods](methods.md): full parameter reference, including
  `debounce`, `throttle`, `timeout`, and `if_exists`
- [Debug a Failing Handler](../../web-ui/debug-handler.md): monitoring UI
  Handlers tab where drop counts appear
