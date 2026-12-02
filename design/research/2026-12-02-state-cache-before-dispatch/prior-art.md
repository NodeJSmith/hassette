---
topic: "Updating a local state cache before state_changed callbacks run"
date: 2026-12-02
status: Draft
---

# Prior Art: State Cache Before Dispatch

## The Problem

A framework that keeps its own copy of Home Assistant state promises handlers that reading the cache inside a `state_changed` handler returns the event's new value. If the cache write races the handlers, a handler that re-reads state (rather than using the event payload) acts on the previous value. Issue #4563 is that bug in hassette.

## How We Do It Today

`StateProxy` writes the cache from an ordinary bus listener on the base `hass.event.state_changed` topic, registered through a `Bus` created with `priority=100`. `BusService.dispatch` expands a `state_changed` event into entity, domain-wildcard and base routes, most specific first, and spawns every matched listener as its own task. Priority only sorts within one route, so entity and wildcard listeners are spawned before StateProxy; and because each runs in its own task while StateProxy awaits its lock, spawn order isn't run order either. `BusService.serve` awaits `dispatch` per event, so cross-event order is already serial up to the spawn.

## Patterns Found

### P1. Write the cache synchronously, then fan out, in one inline function (no priority mechanism)
- **Used by:** HA core, AppDaemon, NetDaemon, Node-RED node.
- **How it works:** The event handler first mutates the cache (a dict or ConcurrentDictionary assignment) and then calls the dispatch step. The ordering is only program order; there is no registration or priority concept. HA core does it inside `async_set_internal`; AppDaemon in `process_event`; NetDaemon in `EntityStateCache.HandleEvent` before `Subject.OnNext`; Node-RED in `onClientEvents` before `emit`.
- **Strengths:** trivially correct per event; zero extra machinery; cost is one dict write.
- **Weaknesses:** the guarantee lives in the order of two statements, so a later edit can break it (core had to fix timer in PR #115151). It covers only the event types the handler special-cases (all four special-case `state_changed`).
- **Example:** https://github.com/home-assistant/core/blob/aa92496858eaeab089aaf958156f9ff4a4997f47/homeassistant/core.py#L2597-L2608
- **Read:** HA core `core.py` L2593-2608 (opened); AppDaemon `events.py` L232-245 (opened); NetDaemon `EntityStateCache.cs` L37-50 (opened); Node-RED `Websocket.ts` L489-516 (opened).

### P2. Don't keep a second cache; read the host's state machine, which the host already wrote
- **Used by:** pyscript (as a custom component inside HA).
- **How it works:** It reads `hass.states.get` and relies on core's write-then-fire. Its only private cache, `notify_var_last`, exists to compute trigger expressions for watched variables, and is refreshed by hand after its own `async_set`.
- **Strengths:** no ordering problem to solve; no cache to drift.
- **Weaknesses:** only possible when running in-process in HA core. A listener reading `hass.states.get` can see a newer state than the event it was handed, because the coroutine listener runs as a later task (core.py L998-1004: only `@callback` jobs run inline).
- **Example:** https://github.com/custom-components/pyscript/blob/8492ecbeb7b36219c60331618c0cef037bac3e9e/custom_components/pyscript/state.py#L272
- **Read:** pyscript `state.py` L205-232, L268-301, `__init__.py` L430-473 (all opened); HA core `async_run_hass_job` L978-1004 (opened).

### P3. Cache write at receive time, then a per-consumer ordered queue
- **Used by:** NetDaemon.
- **How it works:** The cache is written on the reader thread as the message arrives; the event is then pushed through `AllEvents`. Each app's `QueuedObservable` buffers events in a bounded channel and a single task per app calls subscribers in order. Slow apps do not block the cache or other apps.
- **Strengths:** order of delivery per app is kept; a slow handler never delays the cache; isolates apps.
- **Weaknesses:** cache runs ahead of delivery, so a handler working on event N can read the cache at N+k (not N). Drops events when the 1024 queue fills (logged at error). `StateChange` carries `Old`/`New` from the event, so handlers that want a consistent snapshot use those.
- **Example:** https://github.com/net-daemon/netdaemon/blob/469660980fa1ed75c8024c4ddf8ead4ba43fb998/src/HassModel/NetDaemon.HassModel/Internal/QueuedObservable.cs
- **Read:** `QueuedObservable.cs` (opened), `AppScopedHaContextProvider.cs` L39, L91-99 (opened), `EntityStateCache.cs` (opened).

### P4. Queue nested/re-entrant fires so dispatch order equals fire order
- **Used by:** HA core (since 2026-06, PR #173519).
- **How it works:** `async_fire_internal` sets `_dispatching`; fires made by listeners during dispatch go to a deque (capped at 10,000, raising `HomeAssistantError` beyond) and are dispatched after the current event finishes, in a while loop.
- **Strengths:** a listener that sets state (and so fires state_changed N+1) inside its handler no longer lets N+1's listeners run before N's remaining listeners. Cheap.
- **Weaknesses:** a re-entrant fire is not dispatched when the call returns, so code that fires then expects listeners to have run sees them not run yet; a runaway loop is caught only at the cap.
- **Example:** https://github.com/home-assistant/core/pull/173519
- **Read:** `core.py` L1655-1706 (opened); PR #173519 body (opened, one-line rationale).

### P5. Accept the limitation (cache only updated for known entities; periodic resync)
- **Used by:** AppDaemon.
- **How it works:** `set_state_simple` is a no-op for entities not already in the namespace; a periodic loop (said by a maintainer to run every 10 minutes) repairs drift; docs advertise push-based tracking.
- **Strengths:** simple, cheap.
- **Weaknesses:** a newly created entity reads as `None` until resync (issue #1381, closed with a workaround, not a code fix). I did not read the resync code.
- **Example:** https://github.com/AppDaemon/appdaemon/issues/1381
- **Read:** `state.py` L876-879 (opened); issue #1381 (opened, maintainer's explanation is secondary for the "10 minutes" claim: `secondary:` issue comment by ReneTode, code not opened).

## Anti-Patterns

- **Fire-then-write.** HA core's timer integration fired its event before writing state and depended on listeners being scheduled later (PR #115151). Order by luck, not by construction.
- **Dropping the event when the cache write cannot be done** (Node-RED returns early for a `state_changed` without `new_state` or `entity_id`, so no listener sees it). This hides deletion events from every consumer (Websocket.ts L497-510). Contrast pyscript, which handles a `new_state` of None as a delete and still notifies.

## Emerging Trends

- HA core moved from "dispatch inline, nested fires re-enter" to a queue for strict fire order (2026-06, #173519), so the ordering guarantee a framework can rely on is getting stronger on the host side.

## Gaps

- I did not find any documented guidance in AppDaemon, NetDaemon or pyscript docs about reading state inside a callback (searched docs sites via exa; only the NetDaemon entity page and AppDaemon API reference showed up, neither says anything about in-callback freshness).
- AppDaemon's periodic full-state resync code was not opened (only the maintainer's description).
- No won't-fix issue about stale in-callback reads was found for any peer. The only live report is the unanswered forum post (source 9).
- I did not test NetDaemon/AppDaemon at runtime; claims are from source reading.

## Per-project Answers


### Home Assistant core
1. Inline and synchronous: `async_set_internal` assigns `self._states[entity_id] = state` (core.py L2597) then calls `self._bus.async_fire_internal(EVENT_STATE_CHANGED, ...)` (L2603). `@callback` listeners run inline in dispatch; coroutine/executor listeners are scheduled as tasks (L998-1004). https://github.com/home-assistant/core/blob/aa92496858eaeab089aaf958156f9ff4a4997f47/homeassistant/core.py#L2597-L2608
2. The cache write is a plain dict assignment before the fire; if `State(...)` construction raised, the exception would propagate out of `async_set` and no event fires. Listener failures are caught per job: `except Exception: _LOGGER.exception("Error running job: %s", job)` (L1740-1743 region), and each filter error is logged and skipped (L1728-1731). So one listener cannot stop the rest.
3. Only the state machine writes `_states`; other event types do not touch it. The `EVENT_STATE_REPORTED` path (same state and attrs) updates `last_reported` in place and fires without a new State object (L2547-2563).
4. `@callback` listeners run inline (same loop iteration); coroutine ones become tasks, so a coroutine listener sees the state machine as of when it runs, possibly newer than its event. Order across events: nested fires are queued and dispatched FIFO after the current dispatch (L1677-1706, PR #173519).
5. No listener priority. There is an `event_filter` pre-filter and `run_immediately` (deprecated parameter, L1774-1796) but no pre-dispatch hook. Order is the write-then-fire sequence.
6. PR #115151 (timer fired before writing state). Earlier ordering of nested events was the motivation for #173519 (its body gives the reason only as "ensure event listeners receive events in the order they are fired").

### AppDaemon
1. Inline and awaited in the same coroutine: `set_state_simple` (events.py L242, a sync dict assignment) then `await process_state_callbacks` (L245) then `process_event_callbacks` (L260). https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/events.py#L232-L260
2. One `try` wraps the whole of `process_event` (L221-297). If the cache write raised, callbacks for that event would be skipped and a warning with traceback and the event JSON is logged (L291-297). Separately, `set_state_simple` silently skips entities not already cached, with no log (state.py L876-879), and callbacks are still dispatched in that case, so a new entity's callback can run with the cache not holding it (issue #1381). A `new_state` of None removes the entity and `return`s before any callback is dispatched (L234-238).
3. The write is only for `state_changed` (L232-248); other events go straight to `process_event_callbacks`.
4. Each websocket message is its own task (`create_task`, hassplugin.py L185), so cross-event order is task start order, FIFO, and holds for the cache write as long as nothing awaits before L242: `await self.AD.sched.kick()` (L229-230) runs first only when the scheduler is not realtime (time-travel mode), so order is not guaranteed there. Async callbacks are `ensure_future(async_worker)`, sync ones go to a worker-thread queue (threads.py L901-910), so callbacks run concurrently and out of order relative to later events; `get_state()` in a callback reads the live dict, which may already hold event N+k.
5. Hardcoded. No priority/pre-dispatch hook. (`pin_app`/`pin_thread` only choose a thread.)
6. Forum report of `get_state()` returning the old value in a `listen_state` callback (source 9, unanswered); issue #1381 (new entities not cached).

### pyscript
1. Not applicable as a cache-before-callback step: pyscript does not own the state cache. It reads `hass.states` (state.py L272, L344-373), written by core before the event. Its own `State.update` sets `notify_var_last[var]` for watched vars then `await queue.put(...)` (state.py L218-232).
2. If `State.update` raised inside the `state_changed` listener, HA core's per-job `except` logs "Error running job" and continues with other listeners; trigger queues for that event would not be fed. I did not trace pyscript's own error handling further.
3. `notify_var_last` is maintained for state changes only (watched vars incl. `.old`); other event triggers (`@event_trigger`) have their own path that I did not open.
4. Each trigger has an asyncio queue; one `state_changed` listener task per event (coroutine, so a task per event under core). Order per trigger queue is FIFO on `queue.put`; task order across events is core's scheduling order. Trigger function bodies run as their own tasks.
5. None.
6. `State.set` comment (state.py L296-301) admits propagation delay and patches `notify_var_last` by hand. No stale-read issue found in the pyscript repo search (exa only; I did not browse the issue tracker exhaustively).

### NetDaemon
1. Inline and synchronous on the reader thread: `_latestStates[entityId] = new Lazy<...>` then `_eventSubject.OnNext(hassEvent)` (EntityStateCache.cs L37-50), with the comment stating the ordering intent. https://github.com/net-daemon/netdaemon/blob/469660980fa1ed75c8024c4ddf8ead4ba43fb998/src/HassModel/NetDaemon.HassModel/Internal/EntityStateCache.cs#L37-L50
2. `HandleEvent` has no try/catch. A throw (for example `GetProperty("entity_id")` on a malformed event) skips `OnNext`, so no app gets that event, and the exception propagates to `HandleNewMessages`, which logs "Failed processing new message from Home Assistant" and also skips the rest of that message batch (HomeAssistantConnection.cs L240-250). Exceptions thrown by app handlers are caught and logged per observer (`CatchObserverExceptions`, QueuedObservable.cs) and don't affect other observers. A `Lazy` deserialization failure only throws later, when the state is read.
3. State write is only for `state_changed`; `OnNext` for every event type.
4. Per app: one `QueuedObservable` consumer task, so handlers run sequentially in order for that app. Across the singleton cache the write happens at receive time, so event N+1's cache write can land before event N's handler runs; N's handler reading `entity.State` sees N+1 (or later). Handlers should use `StateChange.New/Old` for the event's own value.
5. None; hardcoded. Per-app queue size 1024 is a constant.
6. Docs do not mention it. PR #1146 and commit 92d86b5 ("Fix order of events", 2020) exist but I only saw the change list, not a rationale. No won't-fix issue found.

### Node-RED (node-red-contrib-home-assistant-websocket)
1. Inline and synchronous: `this.states = { ...this.states, [entityId]: state }` (Websocket.ts L494, copy-on-write so readers see a stable snapshot) then `#emitEvent` on three topics (L506-516). Node's `EventEmitter.emit` is synchronous, so listeners run in registration order inside it (Node semantics, not read from this repo).
2. No try/catch around the cache write. If `new_state` or `entity_id` is missing, the event is logged via `debug(...)` and `return`s, so no listener runs (L497-510). A listener throwing inside a synchronous `emit` would propagate out of `onClientEvents` and skip later listeners (Node EventEmitter behavior, `[no source found]` in this repo for how it is handled).
3. Only `state_changed` writes `this.states`; other event types are emitted without cache work.
4. Listeners are nodes registered on an event emitter and run in the emit call stack on the single Node thread; order across events follows websocket message arrival. Per-node async work after the listener returns is not ordered by this code.
5. None.
6. None found in source or searches. The comment on L493 ("Replace the map so readers holding the old one see a stable snapshot") addresses readers seeing a map mutated under them.

## Relevance to Us

- Every peer that keeps its own cache (HA core, AppDaemon, NetDaemon, Node-RED) uses P1: write the cache inline, then fan out, as two statements in program order. None uses a listener priority or a pre-dispatch hook registry for this; the ordering is hardcoded. hassette's priority-100 subscriber is the only priority-based design in the set, and it doesn't deliver the guarantee.
- hassette already serializes events at `BusService.serve` (await per event), so an inline cache write before fan-out gives "handler for event N sees at least N". Handlers that do more awaiting can still see N+k, as in every peer; the event payload's `new_state` is the exact value.
- Failure handling varies and none is principled: AppDaemon skips the callbacks (one try/except), NetDaemon drops the event and the rest of its batch, HA core can't fail at that point. Node-RED's drop-on-missing-`new_state` is the noted anti-pattern: deletions vanish for every consumer.
- All peers restrict the cache step to `state_changed`.
- No peer exposes a priority knob for this, which counts against keeping `Bus.priority` as a mechanism once StateProxy no longer needs it.

## Recommendation

Adopt P1: have the dispatch path apply StateProxy's cache update inline, awaited, for `state_changed` only, before expanding routes and spawning listeners. Keep the generation check, lock and journal append StateProxy already does. Don't build a general pre-dispatch hook or priority mechanism; no peer has one. If the apply raises, log it and still dispatch to listeners (unlike AppDaemon and NetDaemon), since dropping events is the worse failure; removals (`new_state` None) must reach listeners. Research gaps: no runtime tests of peers, and AppDaemon's resync code was not opened.

## Sources

### Reference implementations
- 1. HA core `homeassistant/core.py` (StateMachine.async_set_internal L2493-2608, EventBus.async_fire_internal L1655-1706, _async_dispatch L1709-1745, async_run_hass_job L978-1004)
-    - https://github.com/home-assistant/core/blob/aa92496858eaeab089aaf958156f9ff4a4997f47/homeassistant/core.py
- 2. HA core PR #173519 "Queue nested firing of events" (merged 2026-06-15)
-    - https://github.com/home-assistant/core/pull/173519 (commit 2434341e04549d87708ec954b0f539543593c38e)
- 3. HA core PR #115151 "Write timer entity state before firing events" (2024-04)
-    - https://github.com/home-assistant/core/pull/115151
- 4. AppDaemon `appdaemon/events.py` `process_event` L209-297, `process_event_callbacks` L325-409
-    - https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/events.py#L232-L248
- 5. AppDaemon `appdaemon/state.py` `set_state_simple` L876-879, `entity_exists` L540-544
-    - https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/state.py#L876-L879
- 6. AppDaemon `appdaemon/plugins/hass/hassplugin.py` L174-186, L193-220, L300-307
-    - https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/plugins/hass/hassplugin.py#L185
- 7. AppDaemon `appdaemon/threads.py` `dispatch_worker` L841-910, `async_worker` L913+
-    - https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/threads.py#L896-L910
- 8. AppDaemon issue #1381 "Newly created entities are unavailable for several minutes"
-    - https://github.com/AppDaemon/appdaemon/issues/1381
- 9. HA Community "Listen_state fires, but states do not reflect the change" (2025-08)
-    - https://community.home-assistant.io/t/listen-state-fires-but-states-do-not-reflect-the-change/921281
- 10. pyscript `custom_components/pyscript/__init__.py` L430-473 and `state.py` L147-232, L286-301
-     - https://github.com/custom-components/pyscript/blob/8492ecbeb7b36219c60331618c0cef037bac3e9e/custom_components/pyscript/__init__.py#L430-L473
- 11. pyscript `State.set` comment, state.py L296-301
-     - https://github.com/custom-components/pyscript/blob/8492ecbeb7b36219c60331618c0cef037bac3e9e/custom_components/pyscript/state.py#L296-L301
- 12. NetDaemon `src/HassModel/NetDaemon.HassModel/Internal/EntityStateCache.cs` L1-68
-     - https://github.com/net-daemon/netdaemon/blob/469660980fa1ed75c8024c4ddf8ead4ba43fb998/src/HassModel/NetDaemon.HassModel/Internal/EntityStateCache.cs#L37-L50
- 13. NetDaemon `Internal/QueuedObservable.cs` and `AppScopedHaContextProvider.cs` L39, L91-99
-     - https://github.com/net-daemon/netdaemon/blob/469660980fa1ed75c8024c4ddf8ead4ba43fb998/src/HassModel/NetDaemon.HassModel/Internal/QueuedObservable.cs
- 14. NetDaemon `Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs` L232-256, L296-302
-     - https://github.com/net-daemon/netdaemon/blob/469660980fa1ed75c8024c4ddf8ead4ba43fb998/src/Client/NetDaemon.HassClient/Internal/HomeAssistantConnection.cs#L240-L250
- 15. NetDaemon docs "Working with entities"
-     - https://netdaemon.xyz/docs/user/hass_model/hass_model_working_with_entities/
- 16. NetDaemon PR #1247 `StateChangesWithCurrent` (merged 2025-02)
-     - https://github.com/net-daemon/netdaemon/pull/1247
- 17. node-red-contrib-home-assistant-websocket `src/homeAssistant/Websocket.ts` `onClientEvents` L474-518
-     - https://github.com/zachowj/node-red-contrib-home-assistant-websocket/blob/b962b584855fb4055204d9403b45c84a26a75870/src/homeAssistant/Websocket.ts#L474-L518
- 18. HA contributors docs: events and states pages
-     - https://contributors.home-assistant.io/core/internals/events/ , https://contributors.home-assistant.io/core/internals/states/
