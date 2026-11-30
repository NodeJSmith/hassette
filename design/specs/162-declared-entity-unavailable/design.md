# Design: Let an app mark a declared entity unavailable

**Date:** 2026-11-30
**Status:** built
**Mode:** sketch
**Issues:** #4464
**Prior art:** design/research/2026-11-16-app-declared-ha-entities/prior-art.md

## Summary

Today a declared entity (spec 157) is unavailable in Home Assistant only while its app instance isn't
running. An app that publishes one entity per external device, such as hautomate's `google_home` app
with one sensor per speaker, can't say "this one isn't answering" while the app itself is fine.
`set(None)` gives `unknown`, which is different from `unavailable` to HA and to templates (`has_value`,
availability conditions). So that app can't move off `api.set_state`. This is the last open issue in
the Declared Entity Parity milestone (`design/roadmap.md`).

The change adds `await handle.set_unavailable()` to the switch and sensor handles. It goes on
`IntegrationStatefulHandle` in `src/hassette/integration/handles.py`, with a matching
`set_unavailable(handle)` on `IntegrationSyncFacade` in `src/hassette/integration/sync.py`. The next
`set()` clears it. The flag goes on the wire as `available: bool = True` on `DeclaredEntity`
(`wire/src/hassette_wire/apps.py`). `EntityStateChangedData` (`wire/src/hassette_wire/ws.py`) nests
`DeclaredEntity`, so `entity_state_changed` carries it too. hass-hassette#93 (blocked by this issue)
makes HA show the entity as unavailable when the field is false.

Where each new piece lives:
- **The flag:** `is_unavailable: bool = False` on the entity's in-memory committed state, `EntityState`
  in `src/hassette/integration/declarations.py`. It is named to match `BaseState.is_unavailable`, so the
  read side and the write side share one vocabulary. `IntegrationStatefulHandle` exposes it as an
  `is_unavailable` property next to `value`/`is_on`, the way `attributes` mirrors `state` (D1). It is
  never stored (D2). `EntityState.is_unknown` is a derived property, `value is None and not
  is_unavailable`, and the handle mirrors it beside `is_unavailable`. So the read side's pair
  (`BaseState.is_unknown`/`is_unavailable`) has the same names on the write side, and a state can never
  be both (D3).
- **The unavailable state:** a fixed value-less state, `EntityState(value=None, attributes={},
  is_unavailable=True)` (D1). This bullet is its home; other sections cite it. While an entity is
  unavailable, its handle, the harness readback and the wire all report `value=None` and
  `attributes={}`.
- **The write path:** `Integration._set_state` (`src/hassette/integration/integration.py`) validates
  (`check_value`, `check_attributes`) and then runs the phase handling: hold in `_pending`, wait out an
  in-flight commit, or raise when closed. The validation splits from the phase handling. `set()`
  validates its arguments into an `EntityState` and passes it to a phase-handling method that takes a
  finished state (for example `_write_state(declaration, state)`). `set_unavailable()` passes the fixed
  unavailable state to that method. Both then go to `IntegrationService.set_job`, whose shape is unchanged.
- **Storage:** no schema change. `set_unavailable()` persists through the unchanged `update_state` like
  any write, which stores the unavailable state's `value` (NULL) and `attributes` (`{}`). The flag
  itself isn't a column. After a restart, the row restores as `value=None`: a sensor is unknown and a
  switch is unknown (D3). `restore_state` always builds `is_unavailable=False`. An app instance reload
  inside the same process re-commits from the in-memory state, and `resolve_state`
  (`src/hassette/integration/declarations.py`) returns it unchanged, so the mark carries over (D2). A
  `set_unavailable()` made during initialization is held in `_pending`. `resolve_state` puts pending
  ahead of restored, so it keeps its flag through the commit.
- **A switch's unknown:** a switch's value becomes `bool | None`, the same as a sensor's `None`
  (D3). The touch points:
  - `check_value` accepts `None` for a switch.
  - `add_switch` (`integration.py`) accepts `initial: bool | None = False`, replacing its
    `isinstance(initial, bool)` check.
  - `IntegrationSyncFacade.add_switch` (`sync.py`) widens `initial` the same way.
  - `Declaration.initial` (already `bool | None`) can now be `None` on a switch, meaning it starts
    unknown.
  - `default_state` returns `EntityState(value=declaration.initial)` for a switch, without the
    `bool()`.

  The store needs no change, because `initial` already round-trips NULL. `fits` accepts `None` for a
  switch through `check_value`, so spec 157 D12 never resets or warns on a switch restored as `None`.
- **The wire field:** filled in by `declared_entity_from` in `src/hassette/web/mappers.py`, as
  `available = not is_unavailable`.

In scope: switch and sensor handles, a switch's unknown, the sync facade, the wire field, regenerated
frontend types, harness readback, and docs. Out of scope:
- Buttons.
- A UI view. No page renders declared entities yet; `frontend/src/hooks/use-websocket.ts` says #4387
  adds the first.
- A hassette-side guard on commands sent to an unavailable switch.
- The HA side, which is hass-hassette#93.

## Posture

- **Failure handling:** happy path with loud failure. `set_unavailable()` raises exactly where `set()`
  raises (handle closed, commit failed); no retries.
- **Compatibility:** protect wire consumers at the parse level. The field is optional, defaults to
  available, and is checked by `nox -s client_compat`. Its meaning reaches only consumers that read
  `available`. On a hass-hassette without #93, an unavailable entity shows `unknown`. Python callers
  can't break: the change adds methods and widens what a switch accepts. No stored-schema change.
- **Scope:** minimal, the issue's scope plus a switch's unknown (D3). Sensor and switch only. No UI
  view. No guard on commands to an unavailable switch, because HA's service layer skips unavailable
  entities once a hass-hassette with #93 is installed. On an older integration, toggles still reach
  the app's handler. The docs say so.
- **Rollout:** ships outright in the next release, alongside the rest of the Declared Entity Parity
  milestone.
- **Hardening:** project defaults.
- **Altitude:** `build`. One session builds it, and the ledger cites files.

## Decisions

### D1: How does "unavailable" relate to the entity's value and attributes?

**Situation:** `EntityState` (`src/hassette/integration/declarations.py`) holds a switch's or sensor's
`value` and `attributes`. `set()` replaces both together. `IntegrationService.set_job`
(`src/hassette/core/integration_service.py`) skips the write when the new `EntityState` equals the
committed one (spec 157 D13). The autofix run stopped on these questions:
- What do `handle.value`, `is_on` and `state` report while the entity is unavailable?
- Does a repeated `set_unavailable()` write anything?
- Does `set()` with the value already stored clear the flag? The equality check would skip that write
  today.

On the read side, `BaseState` (`src/hassette/models/states/base.py`) turns HA's `unavailable` into
`value=None` with `is_unavailable=True`. The value of an unavailable entity is never observable in HA:
while it's unavailable HA shows `unavailable` and drops extra state attributes, and the only thing that
clears the flag is `set()`, which brings a new value.

**Deciding factor:** the write side mirrors the read side's model, and `set_unavailable()` stays a plain
whole-state write with no derivation from current state.

| | A: Flag on `EntityState`; `set_unavailable()` keeps value and attributes | B: Flag on `EntityState`; unavailable is a fixed value-less state (`None`, `{}`) | C: Separate flag on `CommittedEntity`, with its own service write job |
|---|---|---|---|
| `set()` with the stored value clears the flag | Yes, through the equality check | Yes, same | Needs a special case in `set_job`'s no-op check |
| Repeated `set_unavailable()` | No-op through the equality check | No-op, same | Needs its own no-op check |
| What the handle reads while unavailable | The last value, which is stale and looks current | `value` is `None`, `is_on` is `False`, and `is_unavailable` (a handle property next to `is_on`/`value`, also on `state`) is `True`, as on `BaseState` | The last value; the flag lives somewhere else |
| How the write is built | Derived from current state, so it needs a marker applied inside the writer, or it races a queued `set()` and hides the D12 WARNING | A constant, like `set()`'s arguments; nothing to race | Its own write job, derived from committed state |
| Matches hassette's read side | No | Yes | No |
| What peers do | HA's `Entity` keeps its internal value but writes `unavailable` with no extra attributes; MQTT's state topic keeps its last value | What every HA reader sees: HA state `unavailable`, no value (`has_value` false, `BaseState` `value=None`) | HA keeps `available` as its own property |

**Recommendation:** B. It is the model hassette's own state classes already use, so app authors meet one
vocabulary. And because the unavailable state is a constant, `set_unavailable()` is a whole-state write
exactly like `set()`: it can't overwrite a queued `set()` with a stale value. The equality no-op still gives both clearing rules. The kept value A
offered is visible only to handle readers, where it misleads.
**Pick A instead if** apps need to read back what an entity showed before it went unavailable.
**Pick C instead if** availability should change without ever touching the value, for example if a
later feature lets HA set it.
**Reversibility:** easy before the release. After it, the wire field's meaning (no value while
unavailable) is fixed.
**Ratified:** Chose a fixed value-less unavailable state (`value=None`, `attributes={}`, `is_unavailable=True`) mirroring `BaseState` over keeping the value or a separate flag, to share the read side's model and keep `set_unavailable()` a plain whole-state write that can't race a queued `set()`, accepting that apps can't read back an entity's value from before it went unavailable. An `is_unavailable` handle property sits next to `is_on`/`value` (over docs only or a three-state `is_on`), accepting one more read-only property on the handle.

### D2: Does an app-set "unavailable" survive a hassette restart or an instance reload?

**Situation:** value and attributes persist across restarts in `integration_entities` (spec 157), so a
sensor shows its last value instead of `unknown` while its app starts up. Under D1 an unavailable entity
has no value, so persisting "unavailable" would persist only the flag. That flag records an observation
from the previous run ("I tried and couldn't reach it"). After a restart nothing has checked yet, and
HA's word for that is `unknown`. hautomate's `google_home`, the only app that publishes `unavailable`,
rewrites every speaker on its first poll after start (`written` starts empty), so the restart gap lasts
one `poll_seconds`. An unavailable mark that ought to clear on restart is plausible:
- the cause was a config value, credential or session that the restart fixed;
- the app's new code no longer marks that device unavailable;
- an event-driven app only calls `set()` on the next change event.

**Deciding factor:** after a restart HA shows "not checked yet", not an observation the new run never
made, with the least machinery. An instance reload is different: the process still holds the
observation, so the ship-time challenge kept the mark across it (see the Ratified sentence).

| | A: Persist it: a 030.sql column, restored with the state | B: Runtime-only: the row stores the value-less state; a restart restores it as unknown |
|---|---|---|
| After a hassette restart, before the app re-checks | Unavailable: the previous run's observation | Unknown: not checked yet |
| After an app instance reload (file watcher, or a restart from the UI/CLI), in the same process | Unavailable | Unavailable: the reload re-commits from memory, which still holds the observation (ship-time challenge) |
| Cause fixed by the restart (config, credential) | Shows unreachable until the app's next `set()` | Shows unknown until the app checks |
| Event-driven app that only sets on change | Stuck unavailable until the next event | Unknown until the next event |
| Code | Migration, the store's upsert, select, `update_state`, `StoredRow`/`parse_row`, `restore_state`, a restore rule for unavailable rows, and the downgrade and CHECK limitations | None in the store; `restore_state` builds `is_unavailable=False` |
| What peers do | MQTT retains availability, because a subscriber has no other way to learn it after a restart | ESPHome and Node-RED recompute availability on every connect and never carry it over |

**Recommendation:** B. Once D1 removed the value, persistence would carry only a stale observation.
Restoring "unknown" is accurate, matches the peers that recompute availability, and removes a migration
and a restore rule. The cost is a switch, which had no unknown until D3.
**Pick A instead if** you want a device that stayed down across the restart to show unavailable rather
than unknown during the few seconds before the app's first check.
**Reversibility:** easy. Persisting later is an additive column.
**Ratified:** Chose runtime-only (the row stores the value-less state and restores as unknown) over persisting the flag, so a restart shows "not checked yet" rather than the previous run's observation, as ESPHome and Node-RED recompute availability, accepting that a device still down after a restart shows unknown rather than unavailable until the app checks. At the ship-time challenge, chose to keep the mark across an in-process instance reload over clearing it like a restart: hassette still holds the observation, a manual restart from the UI fixes nothing about the device, and the commit then has no silent flag change to publish. The peers' "recompute on reconnect" covers the process restart, not a reload. This accepts that a reload and a restart behave differently, and that after a reload for a config fix the entity shows unavailable rather than unknown until the app's next check.

### D3: Can a declared switch be `unknown`?

**Situation:** D2 stores an unavailable switch's value as NULL. Today a switch's value is always a
`bool`: `check_value` rejects `None`, `add_switch` requires a bool `initial`, and `default_state` does
`bool(initial)`. So spec 157 D12's `fits` check would reset a restored `None` to `initial`, with a
misleading "doesn't fit its changed declaration" WARNING. Every other layer already allows unknown:
- HA's `SwitchEntity.is_on` is `bool | None`.
- hassette's read side `BoolBaseState.value` is `bool | None`.
- hass-hassette's declared switch returns `is_on: bool | None`, so a `None` on the wire already shows
  as `unknown` (`custom_components/hassette/switch.py`, `HassetteDeclaredSwitch.is_on`).

**Deciding factor:** one "no value" rule that matches HA and the read side, without special cases.

| | A: A switch's value is `bool \| None` everywhere, like a sensor's | B: Only a restore can produce unknown | C: No unknown; restore as `initial` |
|---|---|---|---|
| Switch unavailable when its run ended, after a restart | `unknown` | `unknown` | `initial` (usually off), a false "off" |
| `set(None)` on a switch | Allowed: unknown, the same as a sensor | Rejected: a state the app can read but not set | Rejected |
| `add_switch(initial=None)` | Allowed: a new switch starts unknown. The default stays `False`, so existing switches are unchanged | Rejected | Rejected |
| Rules | One: `None` is unknown on both platforms; `fits` accepts it for free | Two: a restored state `set()` can't produce | One, plus a `fits` exemption so it doesn't warn |
| `is_on` | Stays `bool`, `False` for unknown, the same truthiness as the read side. A derived `is_unknown` (on `EntityState` and the handle) says why | Same | n/a |
| Matches HA and the read side | Yes | Partly | No |
| What peers do | HA `SwitchEntity.is_on` is `bool \| None`, and so is hass-hassette's declared switch | No peer limits unknown to restore | No peer forces a switch's unknown to off |

**Recommendation:** A. It is the model HA, the read side and hass-hassette already use, and it replaces
a special case with one rule.
**Pick B instead if** unknown should stay a framework-only outcome apps can't produce.
**Pick C instead if** switches should stay strictly on/off.
**Reversibility:** easy before the release; after it, `set(None)` on a switch is public API.
**Ratified:** Chose a switch value of `bool | None` everywhere (`set(None)`, `initial=None` and restore all allowed, default `initial=False` unchanged) over restore-only unknown or no unknown, to have one "`None` is unknown" rule shared with sensors, HA and the read side, accepting a widened public switch API and `is_on` reading `False` for unknown. A derived `is_unknown` property (`value is None and not is_unavailable`) on `EntityState` and the handle, over a stored second flag or none, matches `BaseState` without a second flag to keep in sync. Also accepted at the re-challenge: a third-party wire consumer that assumes a switch's `value` is always a bool misreads `null` for an unknown or unavailable switch.

## Assumed

- HA's entity service layer skips unavailable entities, so a toggle sent to an unavailable switch
  doesn't reach hassette through HA. No hassette-side guard is needed. While an entity is unavailable,
  HA also drops its state and extra attributes. Evidence (HA core `dev`, checked 2026-11-30):
  `homeassistant/helpers/service.py`, where entity service calls keep only `e.available` candidates;
  `homeassistant/helpers/entity.py` (`_async_calculate_state`), which adds attributes only
  `if available`.
  hass-hassette#93 maps the wire field onto that `available`. Until a user installs a hass-hassette
  with #93, an unavailable switch shows `unknown` in HA, and its toggles still reach the app's
  `on_toggle`.
- The wire field is `available: bool = True` on `DeclaredEntity`, HA's term and the one
  hass-hassette#93 reads. The wire field is positive (`available`, HA's term) and the internal flag is
  negative (`is_unavailable`, `BaseState`'s term). Its docstring says: false only when the app marked
  the entity unavailable in the current run, and then `value` and `attributes` follow Summary, "The
  unavailable state". True doesn't mean the entity is usable, because a stopped instance's entities keep
  their last flag (see `AppInstance.status`). This flag is narrower than hass-hassette's own
  `available`, which also requires the instance to be running. `EntityStateChangedData.entity` nests a
  `DeclaredEntity`, so the `entity_state_changed` message gets the field with no change of its own.
  Evidence: issue #4464 body; hass-hassette#93; `wire/src/hassette_wire/ws.py`
  (`EntityStateChangedData.entity`).
- `GET /api/apps` and `entity_state_changed` share `declared_entity_from`, so both report the flag,
  with the unavailable state's value and attributes (Summary, "The unavailable state"). An older wire
  consumer that ignores `available` sees an unavailable entity as `unknown` (`value=None`), not as a
  stale value. That is accepted under the Compatibility stance, since `client_compat` covers parsing,
  not meaning. The wire schema's `DeclaredEntity.value` already allows `null`. Evidence:
  `src/hassette/web/mappers.py` (`declared_entity_from`);
  `src/hassette/core/runtime_query_service.py` (`publish_entity_state`).
- No UI page renders declared entities yet. The frontend work is regenerating types
  (`uv run python scripts/export_schemas.py --types`), which satisfies `design-completeness.md`'s
  backend/types half. Evidence: `frontend/src/hooks/use-websocket.ts` (the `entity_state_changed` case
  comment).
- Harness readback needs no new API: `integration_entities` returns `CommittedEntity` objects whose
  `state.is_unavailable` holds the flag, and the handle's `state` property exposes it to the app.
  Evidence: `src/hassette/testing/_integration_simulation.py` (`integration_entities`);
  `src/hassette/integration/handles.py` (`IntegrationStatefulHandle.state`).
- `RecordingApi` needs nothing. Integration handles write through `IntegrationService`, not `Api`, and
  the harness runs a real service. Evidence: `src/hassette/testing/_harness_resources.py`
  (`persist_state`).
- The app-testing harness stubs persistence (`persist_state`, `persist_instance_set`,
  `prune_and_load`), so only real-SQLite tests show what a restart restores. They pin three behaviors.
  An entity marked unavailable before a restart restores with `value=None` and `is_unavailable=False`:
  unknown for a sensor and for a switch, with no D12 reset WARNING for the switch. An instance reload,
  which re-commits from memory, keeps the mark. A switch set to `None` round-trips as `None`. Evidence: `src/hassette/testing/_harness_resources.py`;
  `tests/integration/database/test_integration_service.py`.
- An older hassette-client that doesn't know `available` ignores it. `nox -s client_compat` verifies
  this. Evidence: CLAUDE.md, Workspace Packages.
- Docstrings that would go stale:
  - `IntegrationSwitch.is_on`: `False` while unknown or unavailable; it points to `is_unknown` and
    `is_unavailable`.
  - `IntegrationSwitch.set`: accepts `None`.
  - `add_switch`'s `initial`: accepts `None`.
  - `IntegrationSensor.value`: `None` is unknown or unavailable.
  - The `EntityValue` alias and `check_value`: a switch's value can be `None`.
  - `IntegrationStatefulHandle.state`.
  - `DeclaredEntity.value`: `None` is also an unknown switch, or any unavailable entity.
  - The `IntegrationSyncFacade` class docstring: it lists `set()` only.
  - `EntityState`: it says the state is replaced only by `set()`.
  - `Declaration.initial`: it says this is set for a switch only, and a switch's `initial` can now be
    `None`.
  - `default_state`: it says a switch is off by default.
  - `restore_state`.
  - `IntegrationSwitch.set`'s `Raises` text: it says "`on` isn't a bool".
  - `Integration.add_switch` and `IntegrationSyncFacade.add_switch`: the `initial` description and
    the `Raises` text ("a non-bool `initial`").

  Evidence: `src/hassette/integration/handles.py`, `src/hassette/integration/declarations.py`,
  `src/hassette/integration/integration.py`, `wire/src/hassette_wire/apps.py`,
  `src/hassette/integration/sync.py`.
- Docs to update: `docs/pages/core-concepts/apps/integration-entities.md` and its snippet
  `docs/pages/core-concepts/apps/snippets/integration_entities.py`, and `docs/pages/testing/harness.md`
  for the readback and for `simulate_switch_toggle` still delivering toggles to an unavailable switch. The integration-entities page covers:
  - `set_unavailable()`, and that the next `set()` clears it.
  - `is_unknown` and `is_unavailable` next to `is_on`/`value`.
  - A switch's unknown.
  - A restart restores an unavailable entity as unknown until the app checks again, while an instance
    reload keeps the mark; a switch holding the app's own setting loses its stored on/off. Marking entities
    unavailable in `on_shutdown` isn't needed, because HA shows them unavailable once the instance stops.
  - HA shows `unavailable`, and skips commands, only with the hass-hassette release that ships #93.

  Evidence: issue #4464 scope; the files exist.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- Binary sensors get `set_unavailable()`, `is_unavailable` and `is_unknown` too: they landed on main (#4535) after this ledger was drafted, inherit the methods from `IntegrationStatefulHandle`, and already have an unknown, so excluding them would take a special case. The user chose this at the start of the build.
- The unavailable state is a module constant, `UNAVAILABLE_STATE` in `declarations.py`, rather than built at each call: the handle passes it straight to `Integration._write_state`, and tests compare against it. Its attributes are a read-only `MappingProxyType`, since `harness.integration_entities` hands committed states out uncopied.
- `docs/pages/web-ui/python-client.md` also documents the wire `available` field and its stopped-instance caveat; the ledger's docs list didn't name that page.
- `_set_state` keeps its own closed check before validating, so a stopped handle still raises `IntegrationHandleClosedError` rather than `ValueError` for a bad value, as it did before the split.
- A `Declaration` built directly without `initial` now defaults a switch to unknown rather than off (`default_state` no longer calls `bool()`). `add_switch` still passes `False` by default, and stored rows carry their own `initial`, so only direct `Declaration(...)` construction sees the change.
