---
title: Migrating from AppDaemon
---

# Migrating from AppDaemon

This guide covers migrating AppDaemon automations to Hassette.

## Quick Reference

Four areas change: configuration, app structure, event handlers, and API calls. Hassette splits AppDaemon's flat `self.*` surface into typed handles: `self.bus` (event subscriptions), `self.scheduler` (timed jobs), `self.api` (HA service calls), and `self.states` (entity state cache).

| Action | AppDaemon | Hassette | Guide |
|--------|-----------|----------|-------|
| Define an app | `class MyApp(Hass)` | `class MyApp(App[MyConfig])` | [Configuration](configuration.md) |
| Lifecycle hook | `def initialize(self):` | `async def on_initialize(self):` | [Mental Model](concepts.md) |
| Listen for state changes | `self.listen_state(self.cb, "light.x", new="on")` | `self.bus.on_state_change("light.x", handler=self.cb, changed_to="on", name="...")` | [Bus & Events](bus.md) |
| Listen for service calls | `self.listen_event(self.cb, "call_service", domain="light")` | `self.bus.on_call_service(domain="light", handler=self.cb, name="...")` | [Bus & Events](bus.md) |
| Cancel a listener | `self.cancel_listen_state(handle)` | `subscription.cancel()` | [Bus & Events](bus.md) |
| Schedule a timer | `self.run_in(self.cb, 60)` | `self.scheduler.run_in(self.cb, delay=60, name="...")` | [Scheduler](scheduler.md) |
| Cancel a timer | `self.cancel_timer(handle)` | `job.remove()` | [Scheduler](scheduler.md) |
| Run daily at 07:30 | `self.run_daily(self.cb, time(7, 30, 0))` | `self.scheduler.run_daily(self.cb, at="07:30", name="...")` | [Scheduler](scheduler.md) |
| Call a HA service | `self.call_service("light/turn_on", entity_id="light.x")` | `await self.api.call_service("light", "turn_on", target={"entity_id": "light.x"})` | [API Calls](api.md) |
| Get entity state | `self.get_state("light.x")` | `self.states.light.get("light.x")` or `await self.api.get_state("light.x")` | [API Calls](api.md) |
| Access app config | `self.args["entity"]` | `self.app_config.entity` | [Configuration](configuration.md) |
| Logging | `self.log("message")` | `self.logger.info("message")` | [Mental Model](concepts.md) |

`name=` in the bus and scheduler rows above is **required** — it identifies the listener or job in logs and the monitoring UI. Use a descriptive string like `"kitchen_motion"`. Omitting it raises `TypeError`; an empty bus listener name raises `ListenerNameRequiredError`. AppDaemon has no equivalent.

Hassette's API calls are `async` and need `await`. Bus and scheduler registration (`self.bus.on_*`, `self.scheduler.run_*`) are plain calls, as in AppDaemon. Without `await`, an API call never runs and raises no error; the only signals are Python's `RuntimeWarning: coroutine '...' was never awaited` and Pyright (see [Troubleshooting](../troubleshooting.md#forgotten-await)).

## Is Migration Worth It?

| Migrate if... | Stay with AppDaemon if... |
|---------------|--------------------------|
| You want IDE autocomplete and type errors at write time | Your apps work and you don't need type safety |
| You want to test automations without a running Home Assistant | You prefer synchronous code without `async`/`await` |
| You want Pydantic-validated config with clear error messages | Your team already knows AppDaemon well |
| You want dependency injection in event handlers | You rely on AppDaemon features not yet in Hassette |
| You want structured per-app logs with method and line context | |

## Known Gaps

| AppDaemon feature | Status in Hassette |
|-------------------|--------------------|
| `listen_log` / log event subscriptions | Not planned |
| HADashboard | Not planned |
| Notification helpers (`notify`, `call_action`) | Use `await self.api.call_service("notify", ...)` directly |
| MQTT plugin | Not yet supported. No workaround available. |
| Global variables / inter-app communication | Send with `await self.bus.emit(topic, data)`; receive in another app with `self.bus.on(...)`. See [Cross-app Communication](../core-concepts/bus/handlers.md#cross-app-communication). |

If a feature you depend on is missing, [open an issue](https://github.com/NodeJSmith/hassette/issues) or check [GitHub discussions](https://github.com/NodeJSmith/hassette/discussions).

## Common Pitfalls

**`name=` is required on every `on` and `on_*` bus subscription.** Omitting it raises `TypeError`; an empty name raises [`ListenerNameRequiredError`][hassette.exceptions.ListenerNameRequiredError]. Every `on_state_change`, `on_call_service`, and `on` call needs a stable string name.

**`self.api.*` calls are async and must be awaited; `self.bus.on_*` and `self.scheduler.*` registration is not.** Forgetting `await` on an API call returns a coroutine object and nothing is called. Adding `await` to a registration call raises `TypeError`.

**[`AppSync`][hassette.app.app.AppSync] apps use sync hooks and `.sync` facades.** Put setup in `def on_initialize_sync(self):` and teardown in `def on_shutdown_sync(self):`. `AppSync` runs these hooks in a thread. Don't define `on_initialize` or `on_shutdown` on an `AppSync` subclass: both are final, and overriding them raises `CannotOverrideFinalError`. Inside the sync hooks, call `self.bus.sync.on_state_change(...)` and `self.scheduler.sync.run_in(...)`, because the async methods are not available there.

```python
--8<-- "pages/migration/snippets/concepts_appsync.py"
```

## Per-App Migration Checklist

The [Migration Checklist](checklist.md) walks through converting a single app from AppDaemon to Hassette. Work through it once for your first app, then use it as a reference for the rest.
