# Triggers

A trigger determines when a scheduled job fires. Each built-in scheduling method creates a trigger internally. `schedule()` accepts a trigger directly for patterns the convenience methods do not cover.

All six built-in trigger types and [`TriggerProtocol`][hassette.types.types.TriggerProtocol] are importable from `hassette.scheduler`:

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_trigger_imports.py"
```

## Built-in Triggers

| Trigger | Fires | One-shot |
|---|---|---|
| `After(seconds=N)` | Once, after a fixed delay | Yes |
| `Once(at="HH:MM")` | Once, at a specific wall-clock time | Yes |
| `Every(seconds=N)` | Repeatedly on a fixed interval | No |
| `Daily(at="HH:MM")` | Once per day at a wall-clock time (DST-safe) | No |
| `Cron("expr")` | On a cron schedule (5- or 6-field) | No |
| `EntityTime("sensor.x")` | At a time read from an entity, rescheduling when it changes | No |

`After` also accepts `minutes=`, `hours=`, or a `whenever.TimeDelta` via `timedelta=` — `After(minutes=5)` reads better than `After(seconds=300)`. The unit arguments add together (`After(minutes=1, seconds=30)` waits 90 seconds), but `timedelta=` can't be combined with them — `After(timedelta=..., seconds=30)` raises `ValueError`. The scheduler has whole-second resolution. `After` rejects a total delay under 1 second, and `Every` rejects any interval that isn't a whole number of seconds, at least 1. `Every` accepts an optional `start=` anchor (a `ZonedDateTime` from the [`whenever`](https://whenever.readthedocs.io/) library, which ships with Hassette): with `Every(minutes=15, start=anchor)`, runs align to the anchor's minute marks (`:00`, `:15`, `:30`, `:45`) instead of starting from registration time.

!!! warning "Wall-clock times use the configured timezone"
    `Once(at="07:00")` and `Daily(at="07:00")` interpret the time in the configured timezone. The [`timezone`](../configuration/index.md#timezone) field in `hassette.toml` controls which timezone the scheduler uses; when unset, the process timezone applies. Docker containers commonly default to UTC while Home Assistant uses a local zone, so the job fires at 07:00 UTC with no warning. `timezone = "America/Chicago"` in `hassette.toml` (or `HASSETTE__TIMEZONE`) resolves this. The `TZ` environment variable works as a fallback.

Each convenience method on the scheduler maps to one trigger:

| Method | Creates |
|---|---|
| `run_in(func, delay, minutes=, hours=)` | `After(seconds=delay, minutes=minutes, hours=hours)` |
| `run_once(func, at)` | `Once(at=at)` |
| `run_every(func, ...)` | `Every(...)` |
| `run_daily(func, at)` | `Daily(at=at)` |
| `run_cron(func, expr)` | `Cron(expr)` |

Triggers are passed to `schedule()` when the convenience methods do not fit. See [Scheduling Methods](methods.md) for the full method reference.

`EntityTime` has no convenience method — it is only available through `schedule()`.

### When daylight saving starts or ends

`Daily`, `Cron` and `EntityTime(..., daily=True)` jobs keep their wall-clock time on both sides of the change. Two hours of the year are special:

- **The repeated hour in autumn.** A job that names its times, such as `Daily(at="01:30")` or `Cron("30 1 * * *")`, runs once, in the second pass. A `Cron` job with a `*` in its minute or hour field, such as `*/15 * * * *` or `0 * * * *`, runs in both passes, so it doesn't go quiet for an hour. Linux cron tells the two kinds apart the same way.
- **The skipped hour in spring.** A run set for a time that doesn't exist that day moves an hour later: 02:30 runs at 03:30.

`Once(at="HH:MM")` uses the first pass of a repeated hour.

### When the system clock changes

A computer's clock is sometimes corrected while Hassette runs. A Raspberry Pi without a clock battery, for example, can start with the wrong time and jump once it reaches a time server.

- **Delays and intervals are unaffected.** `After`, and `Every` without `start=`, count elapsed time. A 5-minute delay still takes 5 minutes, and the job's `next_run` moves to the new clock time. `run_in`, `run_every`, `run_minutely`, and `run_hourly` all use these. A subclass of `After` or `Every` is treated like its parent, even if it overrides how run times are calculated.
- **Everything else follows the clock.** `Once`, `Daily`, `Cron`, `EntityTime`, `Every` with `start=`, and [custom triggers](#custom-triggers) that don't subclass `After` or `Every` name clock times. When the clock jumps past a job's time, the job runs once, within about 30 seconds. When the clock goes back, the job waits for the clock to reach its next run again, so a `Cron` job that runs every minute pauses for an hour after a one-hour correction. Daylight saving changes don't change the system clock, so none of this applies to them.

Elapsed time may not include time the machine spends asleep. After a laptop wakes, a pending delay can take the rest of its time before it fires.

## Entity-Driven Times

`EntityTime` reads its fire time from a Home Assistant entity. The scheduler moves the job whenever that entity changes. Phone alarms, `input_datetime` helpers, and `sun.sun` attributes all name moving times. `EntityTime` follows those times without app-level remove-and-reschedule code.

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_entity_time.py:alarm"
```

The job fires when `sensor.phone_next_alarm` says it should. An earlier alarm moves the job earlier.

| Parameter | Effect |
|---|---|
| `entity_id` | The entity holding the time. Required. |
| `attribute` | Read the time from this attribute instead of the entity's state. |
| `offset` | A `TimeDelta` (`from whenever import TimeDelta`) shifting the fire time. Negative values fire early. |
| `daily` | Keep only the time of day and fire at it every day. |

`offset` covers the common "before the alarm" case. `daily=True` turns one absolute moment into a recurring wall-clock schedule:

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_entity_time.py:offset_daily"
```

That job fires 30 minutes before the configured routine time each day. Without `daily=True`, the trigger fires once at the entity's absolute date and time. It then waits until the entity names a new time.

Each change to the watched value replaces the job's pending run with one computed from the new value. The watched value is the entity's state, or the named attribute when `attribute=` is set. Home Assistant's own time trigger replaces its pending run the same way.

!!! warning "Positive offsets need an entity that keeps its time"
    Some entities move on to their next time the moment the current one arrives. A phone's next-alarm sensor and `sun.sun`'s `next_*` attributes both do this. That move replaces the pending run, so `offset=TimeDelta(minutes=10)` on such an alarm never fires. At 07:00 the sensor changes to tomorrow's alarm, and the 07:10 run moves to tomorrow's 07:10. A negative offset is safe here, because its run fires before the entity moves on. An entity that keeps its value after the time passes, such as an `input_datetime` helper, works with either sign. A `daily=True` job keeps its 07:10 run, because tomorrow's alarm has the same time of day.

`attribute=` reaches times that live outside an entity's state:

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_entity_time.py:attribute"
```

`EntityTime` parses the value shapes Home Assistant uses for times. It accepts offset-aware ISO strings, naive ISO date-times, time-only strings, and unix timestamps. Naive and time-only values are read in the configured timezone.

### Sunrise and sunset

Home Assistant's `sun` integration publishes the next solar events as `sun.sun` attributes. `next_rising` holds the next sunrise and `next_setting` holds the next sunset. Pairing one with a negative `offset` schedules a job before the sun event:

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_entity_time.py:sun_offset"
```

The porch lights turn on 30 minutes before every sunset. After each sunset, `sun.sun` advances `next_setting` to the following day. That change moves the job to tomorrow's time, so it repeats without `daily=True`. A `daily=True` trigger would follow the drift too, because it rereads the time of day on each change.

Without `daily=True`, a positive offset never fires with `next_rising` or `next_setting`. At sunset, `next_setting` jumps to tomorrow and moves the pending "30 minutes after sunset" run with it. Lights that track dusk or dawn react to the sun's height instead, through `sun.sun`'s `elevation` attribute and [`bus.on_attribute_change`](../bus/methods.md). Home Assistant [recommends elevation over offsets](https://www.home-assistant.io/docs/automation/trigger/#sun-elevation-trigger) for this, because twilight length changes with the season.

`sun.sun` exists only while the `sun` integration is loaded. Without it, the job stays in the `waiting` state described below. Home Assistant loads `sun` through `default_config`. A setup without `default_config` needs the `sun` integration added separately.

### When the entity has no time

An entity can be unavailable, report `unknown`, or hold a non-time value. A phone with no alarm set does exactly this. The job's `schedule_status` becomes `waiting`: it stays registered and watched by the entity-change listener, but carries no `next_run` and sits off the scheduler's due-time heap. The entity's next change puts it back on a real schedule — reactivation goes through the same watcher, so no polling or timer is involved.

An absolute time at or before now parks the job the same way. A restart after an alarm already went off reads the old time and waits instead of firing again. An entity reporting the current second exactly also parks. The entity's next new time puts the job back on schedule.

[`hassette job`](../../cli/commands.md#hassette-job) and the web UI render a `waiting` job as "Waiting for entity time." instead of a next-run timestamp. A missing next run means the entity currently names no time, not that the job stopped.

!!! warning "Entity-driven times still use the configured timezone"
    A time-only or naive value uses the configured timezone, like `Daily(at="07:00")`. A container defaulting to UTC can disagree with Home Assistant's local zone. That mismatch makes jobs fire at the wrong hour.

## Custom Triggers

A custom trigger expresses a timing pattern the built-in types cannot: phase-locked schedules, adaptive intervals, or schedules driven by external state. [`TriggerProtocol`][hassette.types.types.TriggerProtocol] defines the interface. Any class implementing all six methods can be passed to `schedule()`. Inheriting `TriggerProtocol` is optional — duck typing works — but it lets Pyright catch missing methods.

Trigger methods use [`ZonedDateTime`](https://whenever.readthedocs.io/) from the `whenever` library (`from whenever import ZonedDateTime`) — Hassette's date/time type for timezone-safe scheduling. The example also needs `from typing import Literal`.

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_custom_trigger.py:trigger_class"
```

```python
--8<-- "pages/core-concepts/scheduler/snippets/scheduler_custom_trigger.py:trigger_usage"
```

### What to implement

Two methods control when the job fires. They are the load-bearing part of any custom trigger.

| Method | Signature | Returns | Description |
|---|---|---|---|
| `first_run_time` | `(current_time: ZonedDateTime)` | `ZonedDateTime` | The time for the first execution. |
| `next_run_time` | `(previous_run: ZonedDateTime, current_time: ZonedDateTime)` | `ZonedDateTime \| None` | The time for the next execution. `None` makes the trigger one-shot. |

`first_run_time` receives the current time at registration. `next_run_time` receives both the previous scheduled run and the current time, allowing drift-resistant or wall-clock-aligned strategies. A trigger that returns `None` from `next_run_time` fires once. A trigger that always returns a future time repeats indefinitely.

Both methods may also return `WAITING`, exported from `hassette.scheduler`. The scheduler then parks the job as `waiting`: registered, with no `next_run`, off the due-time heap. Only `EntityTime` has a watcher that reactivates a parked job, so a custom trigger's parked job never fires again. A trigger that should stop returns `None` instead, and one that should keep running returns a future time.

The remaining four methods cover display and deduplication.

| Method | Signature | Returns | Description |
|---|---|---|---|
| `trigger_label` | `()` | `str` | Short label for logs and the web UI. Must not be a built-in name: `after`, `once`, `every`, `daily` or `cron`. Those labels make telemetry and UI rows look like a built-in trigger. |
| `trigger_detail` | `()` | `str \| None` | Optional human-readable detail string. |
| `trigger_db_type` | `()` | `str` | Canonical type string for database storage. Application triggers return `"custom"`. |
| `trigger_id` | `()` | `str` | Stable identifier for deduplication, used by [`if_exists="skip"`](methods.md#idempotent-registration). |

## See Also

- [Scheduling Methods](methods.md): `schedule()` and the convenience methods that create triggers
- [Job Management](management.md): removing, inspecting, schedule status, and handling errors on live jobs
- [Scheduler Overview](index.md): getting started with the scheduler
