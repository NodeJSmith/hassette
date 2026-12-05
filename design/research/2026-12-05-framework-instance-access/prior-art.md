---
topic: "How HA automation frameworks give user-facing objects access to the framework instance and config"
date: 2026-12-05
status: Draft
---

# Prior Art: Framework Instance Access

## The Problem

User-facing objects (entities, app config, helpers) need to reach the framework instance and its config. Hassette resolves both through ContextVars, which fail when code runs in a context that never had them set: uvicorn request tasks, new threads, objects outliving the context that made them. Home Assistant core is removing the same kind of ambient lookup from its public APIs (the `current_entry` fallback in `DataUpdateCoordinator`, deprecated 2025.8 and removed 2026.8; `Template` now requires `hass`; `bind_hass` dropped). Does anyone else rely on ambient lookup, and what do they do instead?

## How We Do It Today

`HASSETTE_INSTANCE` and `HASSETTE_CONFIG` in `src/hassette/context.py`, read through `get_hassette()` / `get_hassette_config()`. Readers:

- `Hassette.get_instance()` and `HassetteConfig.get_config()`: public classmethods; nothing in `src/`, `docs/`, `examples/` or the hautomate corpus calls them.
- `BaseEntity.hassette` (`models/entities/base.py`): resolved at call time. `BaseEntity.api` already prefers a stored `_api`, which `api/entity_data.py` sets on entities fetched through an app's `get_entity`; the ContextVar is only the fallback.
- `get_dev_mode()` (`config/helpers.py`): `dev_mode`'s default factory; falls back to its own detection when unset.
- `hassette_env_files()` (`app/app_config.py`): `AppConfig`'s `.env` search; falls back to the default search when unset.

`web/request_context.py` exists only to restore the two vars in each uvicorn request. The test harness sets and resets them with `context.use()`.

Hassette's other ContextVars (`CURRENT_BUCKET`, `PROTECT_TASK`, `CURRENT_EXECUTION_ID`, `CURRENT_INVOCATION`, `SYNC_WORKER_HANDLE`, `ACTIVE_BUILD`, structlog bindings) carry per-task state down a call chain, the use HA still keeps ContextVars for (trace, template render info, script, chat_session). They are out of scope.

## Patterns Found

### 1. Explicit reference stored at construction
- **Used by**: AppDaemon, NetDaemon, node-red-contrib-home-assistant-websocket (by id)
- **How it works**: The framework constructs each app and hands it the framework object: AppDaemon passes `ad` into `ADBase.__init__`; NetDaemon's DI container injects `IHaContext`. Entities are built by a method on an object that holds the reference: AppDaemon's `get_entity()` returns `Entity(self, ...)`, whose `__post_init__` copies `adapi.AD`; NetDaemon's generated `Entity(IHaContext, id)` stores `HaContext`. AppDaemon's HTTP handlers are bound methods of a subsystem holding `self.AD`, so request tasks need no context. Node-RED nodes store their server config node's id and resolve it through the runtime registry, throwing "Server config node not found" if it's missing.
- **Strengths**: Works on any thread or task, web handlers included. Several instances can coexist. Nothing is lost moving to a thread pool or a fresh task.
- **Weaknesses**: Every factory has to pass the reference on, and an object built outside the factory has no way to get one, so the API steers users to the factory.
- **Example**: https://github.com/AppDaemon/appdaemon/blob/dev/appdaemon/entity.py ; https://github.com/net-daemon/netdaemon/blob/main/src/HassModel/NetDaemon.HassModel/Entities/Entity.cs
- **Read**: AppDaemon `adbase.py` L93-96, `entity.py` L22-42, `adapi.py` L3764-3768, `http.py` L117-127, plus a repo-wide grep for `ContextVar|contextvar|threading.local` (zero matches). NetDaemon `Entity.cs`, `EntityFactoryGenerator.cs` L34, `AppModelContext.cs` L26. Node-RED `src/helpers/utils.ts` L225-240 only.

### 2. Process-global singleton set once at setup
- **Used by**: pyscript
- **How it works**: `Function.hass` and `State.hass` are class attributes assigned once by `init(hass)`; every user-facing function is a classmethod reading `cls.hass`. Scripts also get `hass` injected into their namespace.
- **Strengths**: Nothing to thread through, and every thread and task sees the same value, so the fresh-context failure can't happen.
- **Weaknesses**: One instance per process. Tests must reset the class attributes.
- **Example**: https://github.com/custom-components/pyscript/blob/master/custom_components/pyscript/function.py
- **Read**: pyscript `function.py` L21-23, 87-89; `state.py` L128-134, 169-171; `global_ctx.py` L52-57.

### 3. Per-task ambient state limited to optional metadata
- **Used by**: pyscript
- **How it works**: `task2context` is a dict keyed by `asyncio.current_task()` holding the HA `Context` (user and parent-id attribution) for the running trigger. `hass` is not carried this way.
- **Strengths**: A missing entry degrades to `None`; nothing crashes.
- **Weaknesses**: New tasks and threads lose the attribution; entries need cleanup.
- **Example**: pyscript `function.py` L33, 220, 225-228
- **Read**: pyscript `function.py`.

### 4. Ambient proxy with the limitation documented, not guarded
- **Used by**: Flask (`current_app`, `g`, `request`); HA core `async_get_hass()` (a `threading.local`)
- **How it works**: A proxy resolves to whatever context is active. Flask's docs say the context is per thread or worker, proxies can't be passed to another worker, and access outside a context raises `RuntimeError: Working outside of application context`. The documented fixes are to push a context in the new worker or pass the real object. HA documents `async_get_hass()` as only for where passing `hass` is "very cumbersome or downright impossible".
- **Strengths**: Convenient inside handlers.
- **Weaknesses**: Fails in new threads and fresh tasks, and the caller works around it. Neither project tries to repair a lost context.
- **Example**: https://flask.palletsprojects.com/en/stable/appcontext/
- **Read**: Flask `docs/appcontext.rst` L120-145. HA `homeassistant/core.py` `async_get_hass` (dev branch).

## Anti-Patterns

- Letting users construct a framework-bound object directly with no way to get its reference. AppDaemon and NetDaemon avoid this by building entities only through a method on an object that already holds the reference. (Secondary: inferred from the absence of such an API in the files read.)

## Gaps

- No peer uses ContextVars or thread-locals for the framework instance, so there are no peer issues about it breaking in request tasks or threads to cite. Flask is the only documented precedent found.
- No HA maintainer rationale beyond "we should avoid relying on ContextVar" (core PR #127980, from a Discord discussion).
- NetDaemon's multi-instance test setup was not opened.

## Relevance to Us

Hassette is the only one of these that keeps the framework instance in a ContextVar. AppDaemon and NetDaemon, the closest peers, store an explicit reference; pyscript, the other single-instance one, uses a plain class attribute. HA core is moving its public APIs the same way as AppDaemon and NetDaemon.

Hassette already has most of pattern 1: apps are constructed by the framework with their `Api`, and `get_entity` stores the app's `Api` on the entity. The ContextVar is a fallback for objects built outside that path, and the fallback is what fails in uvicorn requests. `request_context.py` is machinery none of the peers needed.

A ContextVar keeps a separate value per task, which a process-wide singleton (CLAUDE.md: one live `Hassette()` per process) never uses. Its one practical benefit is test isolation through `context.use()`; pyscript gets the same by resetting a class attribute.

## Recommendation

Follow AppDaemon and NetDaemon: pass the reference at construction for user-facing objects, mainly entities, and remove the fallback. For the config readers that pydantic calls with no owner to pass (`get_dev_mode()` as a default factory, `hassette_env_files()`), the lookup either moves to whatever builds the config or becomes a plain module-level value set once at startup, like pyscript; no peer needs per-task scoping for a singleton. Delete the unused public `Hassette.get_instance()` / `HassetteConfig.get_config()`, and `request_context.py` once nothing reads the vars.

Leave the per-task ContextVars alone; that is the use HA keeps.

## Sources

**Reference implementations**
- https://github.com/AppDaemon/appdaemon (`adbase.py`, `entity.py`, `adapi.py`, `http.py`, `utils/threading.py`): constructor-injected `AD`, entities copy it.
- https://github.com/net-daemon/netdaemon (`Entity.cs`, `EntityFactoryGenerator.cs`, `AppModelContext.cs`): `IHaContext` injected by DI and stored on entities.
- https://github.com/custom-components/pyscript (`function.py`, `state.py`, `global_ctx.py`): class-attribute singleton, `task2context` per-task metadata.
- https://github.com/zachowj/node-red-contrib-home-assistant-websocket (`src/helpers/utils.ts`): server config resolved by id.
- https://github.com/home-assistant/core/pull/127980, /pull/138161: coordinator `config_entry` made explicit, ContextVar fallback deprecated.
- https://github.com/home-assistant/core/pull/169292: `Template` requires `hass`.
- https://github.com/home-assistant/core/pull/168369: `bind_hass` usage removed.

**Documentation**
- https://flask.palletsprojects.com/en/stable/appcontext/: app context is per worker; documented limitation and workarounds.
