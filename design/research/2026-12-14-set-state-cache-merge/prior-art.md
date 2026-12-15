---
topic: "set_state attribute merge: where current attributes come from, and own-write lag"
date: 2026-12-14
status: Draft
---

# Prior Art: set_state attribute merge from a client-side cache

## The Problem

Home Assistant's `POST /api/states/<entity_id>` replaces the entity's whole attribute set, so a client that wants "change these attributes, keep the rest" has to merge on its side. The merge needs the current attributes from somewhere: a read of HA before the write, the client's own state cache, or HA's state machine in-process. With a cache, two questions follow. What does an entity missing from the cache, or a cache that hasn't synced, get? And how does a second write avoid merging against attributes from before the first write, when the cache only changes when the websocket `state_changed` event arrives?

## How We Do It Today

`Api._set_state` (`src/hassette/api/entity_data.py`) runs a suppressed REST GET inside a `prepare` callable on `Api.send_write` (spec 175, D3). A 404 means no current attributes. It merges `current | caller`, POSTs, and returns HA's reply. It never touches the StateProxy cache. StateProxy (`src/hassette/core/state_proxy.py`) has one write path, `apply_state_change`, which is generation-fenced, runs under the lock, and appends to the sync journal. Apps can't start until the cache's initial snapshot commits (the app bootstrap gate), and after that a disconnect marks the cache STALE, never UNAVAILABLE.

## Per-peer answers

### AppDaemon (closest match to the hassette design)
1. **Source of merged attributes:** its own cache. `parse_state` does `deepcopy(self.state[namespace][entity])` then `attributes.update(new_attrs)`; `replace=True` swaps the dict instead (state.py#L682-L714, link above). Kwargs are also merged in as attributes.
2. **After the write:** it POSTs the merged attributes (hassplugin.py#L883-L905), and if the response is a dict it drops `entity_id` and overwrites the cache entry via `parse_state(**result)` (state.py, `if result is not None` block). So the cache comes from the **POST response**, not from the call arguments and not from the event. If the POST fails (returns None), `plugin_handled` stays False and it writes `new_state` into the cache and fires a local `state_changed` event, so the cache holds a state HA never accepted. The code comment says "We assume that the state change will come back to us via the plugin".
3. **Entity missing from cache:** `old_state` is `{"state": None, "attributes": {}}`; `parse_state` starts from `{"attributes": {}}`; `add_entity` creates a local cache entry; the POST then goes out with only the caller's attributes. `adapi.set_state` with `check_existence=True` just logs a warning (adapi.py `_check_entity`), no raise.
4. **Cache not synced:** no explicit guard in `set_state`. Apps start only after the plugin's `ready_event` and the `get_complete_state` load (hassplugin.py around L255-L265). On reconnect `ready_event` is cleared and the plugin is notified as stopped (L579-L582), but `set_state` itself does not check readiness. Otherwise it behaves as in Q3 (caller's attributes only). I did not trace what apps do while the plugin is stopped.
5. **Back-to-back writes:** `set_state` has no per-entity lock (the only locks in state.py are `callbacks_lock` around callback registration, from grep). Each call re-reads the cache, so a second write sees the first write's response because the first awaited it. Two concurrent calls on one entity can interleave: both deep-copy the same cache, and the later POST wins on attributes. Between the POST and the websocket echo, a `state_changed` event can also overwrite the cache. I found no issue or doc discussing lost attributes from quick successive `set_state` calls: `[no source found]` for a documented or accepted limitation. The only documented caveat is the docstring that `replace` on plugin entities "will mostly replace the new values, when next it updates".

### pyscript (runs inside HA)
1. **Source:** in-process `hass.states.get(var_name)` (state.py#L303-L314). Preservation is conditional: if `new_attributes` is None, it copies the current attributes; if the caller passes `new_attributes`, they **replace** outright. kwargs are layered over the copy. A bare `value` with no attributes keeps the current ones.
2. **After the write:** `hass.states.async_set(...)` is synchronous inside the event loop, so the state machine is updated immediately. For monitored vars, it refreshes `notify_var_last` right away with a comment that the event "could take a while to propagate" (L329-L334).
3. **Entity missing:** `state_value` is None, so attributes become `{}` (or the kwargs) and `async_set` creates the entity. Value stays None if the caller gave none. No raise. `setattr` is the exception: it raises `NameError` if the entity does not exist (L346-L347).
4. **Not synced:** not applicable, since `hass.states` is the source of truth.
5. **Back-to-back:** no stale-read window, because read and write happen in one loop turn with no await. `[no source found]` of any issue about it, since the design makes it impossible.

### NetDaemon
1. **Source:** none. `SetEntityStateAsync` POSTs `{state, attributes}` as given (HomeAssistantApiManagerExtensions.cs#L52-L62), so it replaces attributes and leaves preservation to the caller. The doc-comment calls it a "sets the state of a device within Home Assistant" write. The higher-level `IHaContext.SetEntityState` is `[Obsolete]` in favor of the MQTT entity manager, and sends the caller's attributes to the `netdaemon.entity_update` service, which lives in a separate integration repo that I did not open. The only cache use is `GetState(entityId)` to choose `entity_create` vs `entity_update`.
2. **After the write:** NetDaemon's `EntityStateCache` is fed by events; I found no cache update on write. Not traced further.
3-5. Not applicable (no merge). `[no source found]` of any discussion of lost attributes.

### python-hass-client and Node-RED HA nodes
No set-state call in either (greps above). They do not address the problem. Node-RED's entity nodes create entities through the companion integration, which I did not open.

## Patterns Found

### P1: Merge from own cache, then overwrite the cache from the POST response (AppDaemon)
- **Used by:** AppDaemon
- **How it works:** deep-copy cached state, update attributes with the caller's, POST the full set, then replace the cache entry with the response body.
- **Strengths:** no GET round trip; the cache holds HA's accepted state right after the write, so the next write in the same app merges against fresh attributes without waiting for the websocket event; `replace=True` is an explicit opt-out.
- **Weaknesses:** no lock, so concurrent writers to one entity race; a failed POST leaves the cache holding unaccepted state; a missing or unsynced entity silently writes only the caller's attributes; the websocket echo can briefly overwrite with an older snapshot.
- **Example:** https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/state.py#L774-L874
- **Read:** AppDaemon `appdaemon/state.py` (`parse_state`, `set_state`), `appdaemon/plugins/hass/hassplugin.py` (`set_plugin_state`), `appdaemon/adapi.py` (`set_state`, `_check_entity`).

### P2: Read-modify-write against the authoritative state in-process (pyscript)
- **Used by:** pyscript
- **How it works:** read `hass.states`, copy attributes, `async_set`; the read and write are in one synchronous step.
- **Strengths:** no staleness, no sync problem, no lock needed.
- **Weaknesses:** only possible inside HA; hassette cannot use it. Caller-supplied attributes still replace outright.
- **Example:** https://github.com/custom-components/pyscript/blob/a3a3ca5408050788d83056314c7278f12e2b1f2e/custom_components/pyscript/state.py#L290-L338
- **Read:** pyscript `custom_components/pyscript/state.py` (`State.set`, `setattr`, `exist`).

### P3: Replace outright, caller preserves (NetDaemon, HA REST itself)
- **Used by:** NetDaemon (`SetEntityStateAsync`), HA core's documented behavior
- **How it works:** pass attributes through. HA core's maintainers closed the "keep unnamed attributes" request as expected behavior ("call GET first").
- **Strengths:** no hidden state; matches the REST contract.
- **Weaknesses:** every caller rewrites the same GET-merge-POST, which is what users in AppDaemon #904 ran into.
- **Example:** https://github.com/home-assistant/home-assistant/issues/15249
- **Read:** NetDaemon `HomeAssistantApiManagerExtensions.cs` and `IntegrationHaContextExtensions.cs`; HA issue 15249 via exa excerpt (full thread text shown).

## Anti-Patterns
- **v4 AppDaemon replaced attributes silently (#904, 2020):** users lost `friendly_name`, `input_select` options. Maintainers deflected, and the merge later came back in `parse_state`. https://github.com/AppDaemon/appdaemon/issues/904
- **Optimistic cache write on POST failure** (AppDaemon `if not plugin_handled` branch): the cache and a local `state_changed` event reflect a write HA never accepted.

## Emerging Trends
Deprecation of direct state POSTs: NetDaemon marked `SetEntityState` obsolete in favor of MQTT-created entities. For states hassette does not own, this suggests merged writes are a compatibility feature, not a path peers are investing in.

## Gaps
- No issue or doc found, in any peer, about lost attributes from rapid successive `set_state` calls (searched AppDaemon issues for "set_state lost/overwrites/wipes/race/stale" and pyscript for "state.set attributes"; only #904 and #2531 came up, neither about races). So no maintainer has accepted or documented that limitation `[no source found]`.
- NetDaemon's `netdaemon.entity_update` service (separate integration repo) and its `EntityStateCache` write path not opened.
- Did not trace AppDaemon behavior while the plugin is disconnected.

## Relevance to Us

- **AppDaemon is the closest design to the proposed one, and it also writes the POST reply back into its cache.** It merges from its own cache and POSTs, then overwrites the cache entry with HA's reply, so the next write from the same coroutine merges against what HA accepted. The issue's proposal leaves out that last step. Without it, the back-to-back pattern in `tests/system/test_api.py::test_set_state_preserves_unnamed_attributes`, which writes `{a, b}` and then `{a}`, depends on the websocket echo being applied to the cache before the second call reads it.
- **In hassette, writing the reply back means a second writer to StateProxy.** Today `apply_state_change` is the only cache writer, with generation fencing and a sync journal, and `DomainStates` relies on each stored dict's identity. AppDaemon's cache has none of that. A write-back here is a structural question, not a one-liner.
- **No peer guards an unsynced cache in set_state.** AppDaemon gates app start on the initial load and does no check inside `set_state`, the same shape as hassette's bootstrap gate. A readiness check inside `set_state` would be more than any peer does.
- **A cache miss gets only the caller's attributes in every peer that merges.** AppDaemon does it, and pyscript does it in-process. That matches issue #4814's criterion.
- **No peer locks per entity, and none documents lost attributes from rapid successive writes.** A per-entity lock would be machinery no peer carries.
- **AppDaemon's optimistic cache write on POST failure is an anti-pattern** to avoid if the reply gets written back.

## Recommendation

Merge from the cache, as AppDaemon does. Treat a miss as no current attributes, and add no readiness check in `set_state` beyond what reading the cache already does (the bootstrap gate covers apps). For own-write lag, choose between AppDaemon's write-back of HA's reply, which in hassette needs a second StateProxy write path that respects its generation and journal invariants, and accepting the lag and documenting it, which no peer documents, with the system test changed to wait for the echo. Don't add a per-entity lock: no peer has one. Gaps: AppDaemon's behavior while disconnected wasn't traced, and NetDaemon's integration-side `entity_update` wasn't opened.

## Sources


| URL | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/state.py#L682-L714 | code | yes | `parse_state` deep-copies the cached state and `attributes.update(new)` unless `replace=True` | Q1: merge from own cache |
| https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/state.py#L774-L874 | code | yes | `set_state`: merge, POST via plugin, overwrite cache from POST response | Q2-Q4 |
| https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/plugins/hass/hassplugin.py#L883-L905 | code | yes | `set_plugin_state` POSTs `/api/states/<id>` with state + merged attributes, returns response dict | Q2 |
| https://github.com/AppDaemon/appdaemon/blob/49c7027b3870de4d3a8c514e05a8cff815426d8d/appdaemon/adapi.py#L1746-L1806 | code+docstring | yes | `check_existence` only logs a warning; docstring says `replace` is discouraged for plugin entities | Q3 |
| https://github.com/AppDaemon/appdaemon/issues/904 | issue | yes | v4 dropped v3's get-then-merge, so `set_state(state=1)` wiped attributes; maintainers answered "not an AD issue, copy attributes first". Later code restored cache merging | History of the problem |
| https://github.com/AppDaemon/appdaemon/issues/2531 | issue | yes | Unrelated to merging: `clean_http_kwargs` strips `False`/`0` from POST bodies. Shows a hazard of a hand-built POST body | Weak |
| https://github.com/custom-components/pyscript/blob/a3a3ca5408050788d83056314c7278f12e2b1f2e/custom_components/pyscript/state.py#L290-L338 | code | yes | `State.set` reads `hass.states.get`, copies attributes, calls `hass.states.async_set` in-process | Q1-Q5 |
| https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/Client/NetDaemon.HassClient/Common/HomeAssistant/Extensions/HomeAssistantApiManagerExtensions.cs#L52-L62 | code | yes | `SetEntityStateAsync` POSTs `{state, attributes}` as given, no merge, no cache | Q1 |
| https://github.com/net-daemon/netdaemon/blob/1a84450ecfb334222e0e048231870ba9e539d3ed/src/HassModel/NetDaemon.HassModel.Integration/IntegrationHaContextExtensions.cs#L50-L66 | code | yes | `IHaContext.SetEntityState` is `[Obsolete]`; calls the `netdaemon.entity_update` service with caller's state/attributes | Q1 |
| https://github.com/home-assistant/home-assistant/issues/15249 | issue | yes (exa excerpt of the full thread) | HA core: POST replaces all attributes by design; call GET first; no PATCH planned | Background |
| https://community.home-assistant.io/t/allow-setting-of-binary-sensors-state-via-api-without-destroying-attributes/4651 | forum | yes (exa excerpt) | 2016: AppDaemon author says AD merges attributes on `set_state` | Dates AD's merge |
| python-hass-client (marcelveldt) `hass_client/client.py` | code | partly (grep) | Only `get_states`; no set-state call | Peer without the feature |
| node-red-contrib-home-assistant-websocket `src/nodes` | code | partly (grep) | No node or code does `POST /api/states`; `set_state`/`async_set` grep empty | Peer without the feature |
