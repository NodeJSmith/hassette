# Design: JSON app store values via pydantic, and `self.cache` becomes `self.store`

**Date:** 2026-12-02
**Status:** built
**Mode:** sketch
**Issues:** #4296, #3697
**Prior art:** design/research/2026-11-19-persistence-model/research.md

## Summary

An app's store (`self.cache` today) is one SQLite file per resolved `cache_key` at `data_dir/<cache_key>/cache/cache.db` (`src/hassette/cache/paths.py`). Its values are pickled (`serialize`/`deserialize` in `src/hassette/cache/_helpers.py`). So renaming or moving a class makes a stored value unreadable, and `get()` then deletes the row and returns the default (`_delete_stale` in `wrapper.py` and `sync.py`). That is a silent reset that can't be told apart from corruption. The docs promise the data survives restarts, and real apps keep durable state there.

This change:

- **Values are stored as JSON via pydantic (D1).** `serialize`/`deserialize` in the store package's `_helpers.py` (today `src/hassette/cache/_helpers.py`) switch from pickle to pydantic JSON. Reads return the JSON form, and apps rebuild rich values with their own model or `TypeAdapter`.
- **An unreadable row raises and stays.** `get()` raises a built-in `ValueError` naming the key when a row's bytes don't parse as JSON, and the row is kept. No new exception class (re-challenge Finding 4).
- **Pickle data is left behind, not migrated.** D3 moves every store to a new path, so each store starts empty in the JSON format, stamped `user_version = 1` at creation. `SUPPORTED_SCHEMA_VERSION` goes to 1. D4 settles what happens to the old files. `AsyncStore.initialize()` checks whether the file exists before opening it; for a new file it runs the version-1 DDL, sets `PRAGMA user_version = 1`, and logs D4's INFO line.
- **The rename.** `self.cache` becomes `self.store` with no alias. D3 sets how far the rename reaches. The sweep is every hit of `git grep -nE 'cache_key|cache_shared|default_cache_ttl|\.cache\b|hassette\.cache|AsyncCache|SyncCache|CacheProtocol|cache\.db|cache_entries|core-concepts/cache|\.\./cache/' -- . ':!design/' ':!CHANGELOG.md'`, each reviewed by hand, because `\.cache\b` also matches unrelated names (`functools.cache`, `~/.cache/...`, `has_cache_entries` in `tests/support/state_proxy_mocks.py`), which stay. It covers `src/`, `tests/`, `docs/pages/` and these files outside them: `mkdocs.yml` (nav entries for the docs folder; a miss breaks the docs build), `docs/index.md` and `docs/pages/core-concepts/apps/configuration.md` (inbound links to the folder), `docs/pyrightconfig.json` (the snippets root path), `examples/cover_scheduler.py`, `AGENTS.md`, `docker/addon/backup_pre.sh` (a `cache.db` comment), `.claude/skills/doc-accuracy-review/references/briefing-template.md`, and `hassette.schema.json` (regenerated, not hand-edited). A case-insensitive `\bcache\b` pass over `README.md` and `examples/README.md` catches prose the pattern misses. Non-`self` call sites such as `await app.cache.close()` in `src/hassette/testing/app_harness.py` are why the pattern is `\.cache\b` and not `self\.cache`. D5's deletions (`DummyCache`, `dummy_cache`, `cache_dummy_test.py`) are separate from the sweep. Rename these too, though the pattern misses them: `StoreKind`'s `"cache"` → `"store"` (label "app store database") and its refusal suggestions in `src/hassette/exceptions/storage.py`, the table name `store_entries` in the version-1 DDL, the TypedDict keys in `src/hassette/types/types.py`, and `REIMPORT_FIELDS` and its path regex in `src/hassette/core/app_change_detector.py` (a missed one silently breaks hot-reload of `store_key`). `docs/pages/operating/upgrading.md`'s "Default Cache Directory" section becomes history whose `cache_key` advice no longer applies.
- **Unknown app-entry keys fail startup (D7).** The unknown-key check in `src/hassette/config/checks.py` covers app entries against `RawAppDict`'s declared keys (`src/hassette/types/types.py`): `unknown_toml_keys` checks app tables (including a whole-`apps` value given as `HASSETTE__APPS='{...}'`, which reaches it), `EnvNames.is_known` checks an app's env field segment, and a new app-entry check covers a JSON-object value on `HASSETTE__APPS__<KEY>`. The existing JSON-object branch of `find_unknown_keys` doesn't fire for that route, because it only handles names in `env_names.models` (settings groups). `AppManifest` (`src/hassette/config/classes.py`) drops `validate_model_extra`, `extra="allow"` and `ExcludeExtrasMixin` and becomes `extra="forbid"`.
- **The in-memory test store goes (D5).** `DummyCache`, `DummySyncCache`, `CacheProtocol`, the `dummy_cache` fixture (`src/hassette/testing/fixtures.py`, `src/hassette/testing/__init__.py`) and `App.__init__`'s `cache=` parameter are deleted. `tests/pyright_probes/cache_get_typing_probe.py` is rewritten against `AsyncStore`/`SyncStore`.
- **The harness can seed and read a store (D6).** The `store=` keyword lives on `AppTestHarness` (`src/hassette/testing/app_harness.py`). That settles #3697, together with D5.
- **Docs** cover the durability promise, what can be stored, and that reads return JSON that the app rebuilds with `model_validate` or `TypeAdapter` (sets, datetimes, models, dataclasses, enums), what an unreadable value does, that `NaN`/`±inf` are stored as non-standard JSON tokens strict outside readers reject, that a base-annotated polymorphic field rebuilds as its subclass only through a discriminated union, and what a rollback sees (D4). They also cover using a store outside an app (D5), which replaces the `cache_dummy_test.py` snippet. The breaking-change note goes in the PR body; the Build checklist lists what it covers.

Out of scope: a store-status registry, an orphaned-file check, and any migration of pickled values. In scope through D3: the backup snapshot's path constants and snapshot name (`src/hassette/cache/paths.py`, `hassette.core.database_snapshot`), and hassette-addon issue #7, whose exclude pattern `*/cache/cache.db*` becomes `*/store/store.db*` before that issue is merged.

## Posture

- **Failure handling:** Loud. `set()` refuses a bad value, `get()` raises on an unreadable row, and open refuses a bad file (#4294, already built). No fallbacks or retries.
- **Compatibility:** Break freely with no alias (pre-v1). Pickled data is reset once, and the release and breaking-change notes say so.
- **Scope:** The issue's acceptance criteria, with AC 2 (strict JSON-native → pydantic codec, reads return JSON; D1), AC 3 (`StoredValueError` → a built-in `ValueError` naming the key; D1) and AC 4 (rollback caveat → old files left in place; D4) amended, plus D7's rejection of unknown app-entry keys (added in challenge Finding 2). No typed read, no status registry, no orphan check (research brief, 2026-12-01 scope trim).
- **Rollout:** Ship outright. The #4294 version gate (merged in #4545) isn't released yet, so both may ship in one release. The breaking-change note covers rollback, per the scope trim's "no release-ordering rule".
- **Hardening:** Project defaults. One INFO line when a store file is created new (D4), and nothing new on `/health`. `synchronous` stays as #4294 left it.
- **Altitude:** `build`. One issue with a known file set, built in one session.

## Decisions

### D1: How the store encodes values and what reads return

**Situation:** Pickle round-trips anything, but it ties stored bytes to class paths. A strict JSON-native rule (built-ins only) is safe, but it refuses what apps actually store. The corpus keeps a frozen dataclass with a tuple field (`LightSnapshot`), `set[Person]`, `ZonedDateTime`, `list[tuple[float, float]]` and enums (brief, codec table). Hassette already leans on pydantic.

Probes (2026-12-02) showed three things:
- `pydantic_core.to_json(value, fallback=<TypeAdapter(type(o)).dump_python(o, mode="json")>)` serializes all of those, including `whenever` types nested in plain containers. A class with no pydantic schema fails.
- The JSON form, read back as plain Python, rebuilds with tools apps already use: `Model.model_validate(raw)` for a model, `TypeAdapter(T).validate_python(raw)` for a dataclass, set, tuple or enum. Lax validation turns lists back into sets and tuples, and strings back into `ZonedDateTime` and enum members. The result is `==` to the original.
- A `strict=True` model rejects that form in Python mode, though it accepts the JSON bytes.

JSON carries no types, so the open question is how rich values come back.

**Deciding factor:** Rich values store without hand conversion, with the smallest new surface and with idioms pydantic users already know.

| | A: pydantic codec + `type=` on reads; an untyped read of a non-plain value raises naming the type to pass | B: pydantic codec + `type=` on reads; an untyped read returns the JSON form | C: Strict JSON-native only; `set()` refuses anything else | D: pydantic codec on write; `get()` always returns the JSON form; no `type=` |
|---|---|---|---|---|
| What `set()` accepts | Anything pydantic can serialize to JSON | Same as A | `None`, `bool`, `int`, finite `float`, `str`, `list`, `dict` with `str` keys, exact types | Same as A |
| "Read, then `model_validate` it yourself" | Breaks: the untyped read raises first (needs `type=Any`) | Works | Works, after hand conversion on write | Works |
| Silent type change for an app that skips validation | Impossible | Narrow: `x is Mode.AWAY`, `isinstance(x, set)`; most misuse fails loudly at use (`.was_on` on a dict) | Impossible | Same as B |
| App friction | `type=` on every rich read | Least | Hand conversion both ways | One `model_validate`/`TypeAdapter` line per rich read |
| Strict (`strict=True`) models | Work via `type=` | Work via `type=` | Hand conversion | Need `model_validate_json` on re-dumped JSON |
| New surface | `type=` on `get`, `get_or_set` and the sync facade; a stored plain/non-plain marker per row | `type=` on the same methods | None | None |
| What peers do | NetDaemon v2 `GetData<T>`; no peer guards the untyped read | NetDaemon v2 | HA `Store`, Node-RED (the stores' own data, not arbitrary app values) | HA `Store` users rebuild their own objects from raw JSON |

**Recommendation:** D. It removes the friction of the strict rule, and it keeps the most natural pydantic idiom working. `type=` would add only conveniences apps can already write in one line. Under the framework's "convenience APIs must earn their place" rule, it waits until apps show the boilerplate, and adding it later breaks no one. The cost is the narrow silent cases B shares, which the store docs address with "the store gives back JSON; rebuild with your model".

Behavior the build pins:
- `set()` serializes with pydantic (the fallback above). The fallback's `TypeAdapter` is cached by type in a bounded module-level `functools.lru_cache`, bounded so hot-reloaded app classes aren't pinned (re-challenge Finding 2). A value pydantic can't serialize raises at `set()` (D2).
- `get()` returns the stored JSON as plain Python (`dict`, `list`, `str`, `int`, `float`, `bool`, `None`), whatever was written. A row whose bytes don't parse as JSON raises `ValueError` naming the key, and the row is kept. Only a corrupted or externally written row can trigger this, because the codec always writes JSON (re-challenge Finding 4).
- `default` applies only when the row is missing or expired. A present row is returned as stored. An expired row is deleted on read before its bytes are decoded (a TTL expiry is an owner-scoped delete), so an expired undecodable row never raises.
- `get_or_set` on an undecodable row raises the same `ValueError` and does not call the creator; it is not treated as a miss. The sync facade behaves the same.
- `get_or_set`'s miss path returns the decoded form of the bytes it just wrote, not the creator's object, so its first call returns what every later `get` returns (challenge Finding 4).
- `NaN` and `±inf` are stored as pydantic's `NaN`/`Infinity` tokens and read back as floats. They are not refused (challenge Finding 10).
- Serialization passes `serialize_as_any=True`, so a subclass instance in a base-annotated model field keeps its extra fields on disk (challenge Finding 11).
- `dict` keys that aren't `str` are written as their JSON string form and read back as `str`, the same "rebuild with your model" case as sets and enums.
- `get`/`get_or_set` (async and sync) narrow their return type only for a scalar `default` or creator result: a `TypeVar` bound to `str | int | float | bool`. Any other `default` or creator type (a `list`, `dict`, `None`, model, dataclass, set, tuple, datetime) takes a second overload that returns pydantic's `JsonValue`. `get(key)` with no `default` returns `JsonValue` (which includes `None`, the missing-row result). So a container read type-checks only after the app casts it or rebuilds it with `TypeAdapter`/`model_validate`, because containers are where rich contents hide: a bound containing `list[Any]`/`dict[str, Any]` would narrow `[ZonedDateTime(...)]` to `list[ZonedDateTime]` while the read returns a list of strings, and a recursive JSON alias can't be the bound because `list[str]` isn't assignable to `list[JsonValue]`. `StrEnum`/`IntEnum` subclass `str`/`int` and still narrow. The pyright probe pins all three shapes (scalar default, container or rich default, no default) on `AsyncStore`/`SyncStore` (re-challenge Finding 3, then comb run 2).

**Pick B instead if** apps show repeated `TypeAdapter` boilerplate, or need strict models. **Pick A instead if** catching a forgotten validation at the read matters more than the "validate it yourself" idiom. **Pick C instead if** you want the store limited to plain data.
**Reversibility:** easy (adding `type=` later is additive)
**Ratified:** Chose D (pydantic codec on write, `get()` returns the JSON form, no `type=`) over B (D plus a `type=` shortcut), A (untyped rich reads raise) and C (strict JSON-native), to let rich values store without hand conversion while adding no read API, accepting that an app which skips validation sees plain JSON (silently, for `is`/`isinstance` checks). Also chose that `get_or_set` returns the stored form on a miss (challenge Finding 4), accepting one decode per miss. Accepted that `NaN`/`±inf` are stored as non-standard JSON tokens that strict readers outside Hassette reject (Finding 10), and that an app's own `model_validate` rebuilds a base-annotated field as the base class unless it's a discriminated union (Finding 11). Narrowed `get`/`get_or_set` only for scalar (`str`/`int`/`float`/`bool`) `T`, returning `JsonValue` for every container, rich or missing default (sketch comb, re-challenge Finding 3, then comb run 2), over a JSON-plain bound that still narrows rich container contents wrongly and over returning `JsonValue` for everything. This keeps the common scalar reads typed and makes pyright flag every container read, accepting a cast or `TypeAdapter` line on plain `list`/`dict` reads, one extra overload per method, and that `StrEnum`/`IntEnum` still narrow. Inferring a validation type from `default` was rejected: a runtime default carries no container parameters, and it would make `default` convert present rows. Cached the fallback's adapters by type in a bounded cache (re-challenge Finding 2), accepting one bounded module-level cache. Dropped the planned `StoredValueError` class: a non-JSON row raises a built-in `ValueError` naming the key (re-challenge Finding 4), accepting that issue #4296's AC 3 is amended and that the error isn't a `HassetteError`.

### D2: What `set()` raises for a value pydantic can't serialize

**Situation:** Under D1, `set()` fails when pydantic can't serialize the value, for example a plain class with no schema. An app author causes this by writing the wrong call. It is found in development or by the harness (D6), and running app code doesn't catch it. That is different from the `ValueError` `get()` raises for a stored row that isn't JSON. The issue says "a typed error". The brief said `TypeError` naming the offending path.

**Deciding factor:** The least new public surface that still tells the author exactly what to change.

| | A: Built-in `TypeError`, message names the key and the offending type | B: A new `StoreTypeError(HassetteError, TypeError)` with `.key` and `.type_name` attributes |
|---|---|---|
| New public names | None | One exception class, exported and documented |
| Catchable as `TypeError` | Yes | Yes |
| Catchable as `HassetteError` | No | Yes |
| Machine-readable key/type | No: message only | Yes |
| Python convention for a wrong-type call | Yes (`json.dumps` raises `TypeError`) | Yes, via the base |
| What peers do | Python's `json`: `TypeError`. NetDaemon: the serializer's exception propagates | HA: `SerializationError(HomeAssistantError)` from its JSON helpers |

**Recommendation:** A. Nothing in a running app should catch this error. The message is what the author needs, and a new class is surface with no consumer.
**Pick B instead if** you want every store error under `HassetteError`, to match HA's `SerializationError`.
**Reversibility:** easy (a later subclass of `TypeError` stays compatible)
**Ratified:** Chose A (built-in `TypeError`, raised from pydantic's `PydanticSerializationError`, whose message names the key and the type pydantic couldn't serialize) over B (a new `StoreTypeError`), to add no public surface for errors nothing catches at runtime, accepting no machine-readable fields.

### D3: How far the `cache` → `store` rename reaches

**Situation:** `self.store` with no alias is decided. The word "cache" also appears in:

- the Python surface: the `hassette.cache` package, `AsyncCache`/`SyncCache`/`CacheProtocol`, `App.default_cache_ttl` (ClassVar) and `App.cache_key` (property)
- the TOML keys `cache_key`, `cache_shared` and `default_cache_ttl`, read by `AppManifest` and `HassetteConfig` in `src/hassette/config/`
- the on-disk path `data_dir/<cache_key>/cache/cache.db` (`src/hassette/cache/paths.py`). The add-on's backup snapshot (#4566, `hassette.core.database_snapshot`) and hassette-addon's backup exclude patterns (`*/cache/cache.db*`) find files by this path.
- the docs folder `docs/pages/core-concepts/cache/`

Both config models use `extra="allow"`, so a renamed TOML key would make an old `cache_key = "..."` line be ignored without error. The app would quietly move to its default path and stop sharing.

**Deciding factor:** The name stops implying "disposable" wherever app code meets it, without silently breaking anyone's config or the backup coupling.

| | A: Python surface and docs only: `self.store`, package `hassette.store`, `AsyncStore`/`SyncStore`/`StoreProtocol`, docs folder `core-concepts/store/`; TOML keys, `App.cache_key`, `default_cache_ttl` and the on-disk path unchanged | B: A, plus the TOML keys (`store_key`, `store_shared`, `default_store_ttl`) and their Python mirrors | C: B, plus the on-disk path (`<key>/store/store.db`) | D: Attribute only (`self.store`); everything else keeps "cache" |
|---|---|---|---|---|
| Name app code sees says "durable" | Yes | Yes | Yes | Only the attribute; the docs, types and errors say cache |
| Old config keeps working | Yes | No: old keys silently ignored (`extra="allow"`) unless a rejection is added | No, same as B | Yes |
| Touches the backup and add-on coupling | No | No | Yes: `paths.py`, snapshot names, and the hassette-addon exclude patterns, a cross-repo change | No |
| Vocabulary is consistent | Mixed: config says cache, code says store | Consistent except the path | Fully consistent | Mostly "cache" |
| Diff size | Mechanical sweep across src, tests, docs and examples | A plus config, validators and docs | B plus the add-on PR | Small |
| What peers do | HA: `Store` class, files under `.storage/`. AppDaemon: "namespace". Node-RED: "context". None calls it a cache. | Same as A; HA's config never says "cache" either | Same as A; HA's on-disk `.storage/` path matches what C does | Keeps a name no peer uses |

**Recommendation (at drafting, not taken):** A, to avoid breaking configs and the add-on coupling. The user chose C; the Ratified line below is what the build follows, including the renamed Python mirrors `App.store_key` and `App.default_store_ttl`.
**Pick B instead if** a consistent vocabulary in config is worth breaking existing `cache_key` lines. B then needs an explicit rejection of the old keys, which is migration-only code. **Pick C instead if** you want "cache" gone entirely and will take the add-on change in the same release. **Pick D instead if** you want the smallest diff and accept that types, errors and docs keep saying cache.
**Reversibility:** easy for the Python names before v1; hard for TOML keys once users rewrite configs
**Ratified:** Chose C (rename everything: the Python surface and docs, the TOML keys to `store_key`/`store_shared`/`default_store_ttl` with their Python mirrors `App.store_key`/`App.default_store_ttl`, and the on-disk path to `data_dir/<store_key>/store/store.db`) over A (Python surface only), to leave no mixed vocabulary that has to be remembered or renamed later, accepting the add-on change in this release and no rename-specific rejection code. Old TOML keys fail startup through permanent unknown-key rules (the existing top-level check, and D7 for app tables). An app ClassVar `default_cache_ttl` stays silently unused. That is an accepted exception to the Loud posture (challenge Finding 2), named in the breaking-change note.

### D4: What happens to the old `cache/cache.db` files

**Situation:** D3 moves every store to `data_dir/<store_key>/store/store.db`. The new code never opens a pickle file. A store file at the new path is always created by the new code and stamped `user_version = 1`, so the "reset once" the issue asks for happens by construction, with no migration step. Every old `data_dir/<cache_key>/cache/cache.db` (plus `-wal`/`-shm`, plus `cache.snapshot.db` from #4566) stays where it was, unread. A release that predates this change still reads its own file intact, so a rollback gets back the pre-upgrade values (stale, but not deleted). The open question is whether hassette does anything about those leftover files.

**Deciding factor:** No migration-only code (pre-v1), and recovery never deletes owned data.

| | A: Leave them; the release and breaking-change notes say what they are and that they can be deleted once you won't roll back | B: Delete each old `cache/` directory when the new store opens beside it | C: Leave them, and log one WARNING per instance when an old `cache/cache.db` sits beside the new store |
|---|---|---|---|
| Code left in the tree | None | Deletion logic, removable at v1 | Detection logic, removable at v1 |
| Rollback to the previous release | Works: it finds its old file intact | Loses the old values | Works |
| Disk | A few small dead files until the user deletes them | Reclaimed | Same as A |
| User learns the files are dead | Release notes only | Not needed | Every start, until deleted |
| Fits "recovery never deletes owned data" | Yes | No: deletes without a human deciding | Yes |
| What peers do | HA leaves `.corrupt.<iso>` files for the user to remove | None found: HA doesn't auto-delete files it set aside | HA raises a repair issue for its moved-aside files |

**Recommendation:** A. A rollback keeps working, the code stays clean, and the leftovers are small. This replaces the "rolling back needs a restore" caveat with "rolling back gets your pre-upgrade values". The release note still says values written after the upgrade aren't visible to the older release.
**Pick B instead if** you'd rather reclaim the files automatically and give up rollback to the old values. **Pick C instead if** you think users won't read the release note and the leftovers will confuse them.
**Reversibility:** easy for A and C; B is hard (deleted values are gone)
**Ratified:** Chose A (leave the old files; the release notes say what they are and that they can be deleted) over B (delete on open) and C (warn each start), to keep rollback to the pre-upgrade values and leave no migration code, accepting small dead files until the user removes them. The store logs one INFO line whenever it creates a new store file ("created empty store at <path>"; the path carries the `store_key`, so `AsyncStore` needs no app identity and its constructor keeps its `(db_path, default_ttl)` shape). That permanent state-transition log is the reset's trace at upgrade and needs no detection of the old files (challenge Finding 3). Also accepted (re-challenge Finding 3) that a rollback that doesn't revert the `store_*` TOML/env keys to `cache_*` puts shared-key apps on their own default stores, until the keys are reverted. The shared file is untouched, so nothing is lost.

### D5: What happens to `DummyCache`, `DummySyncCache`, `CacheProtocol` and the `dummy_cache` fixture

**Situation:** `DummyCache` is an in-memory dict stand-in (`src/hassette/cache/dummy.py`), injected through `App.__init__(cache=...)` or the `dummy_cache` fixture (`src/hassette/testing/fixtures.py`). It stores object references, so today it already differs from the real store: a value mutated after `set()` changes what `get()` returns, and it accepts anything. #3697 found that users have no supported way to get it into an app: `AppTestHarness` has no cache parameter, and direct `App` construction needs a `Hassette`. The harness already backs every app with a real SQLite store in a temp `data_dir` (`app_harness.py`, `make_test_config(data_dir=...)`). `CacheProtocol` exists only so `App.cache` can hold either implementation.

**Deciding factor:** One store implementation whose test behavior is the production behavior.

| | A: Delete `DummyCache`, `DummySyncCache`, the `dummy_cache` fixture, `CacheProtocol` and `App.__init__`'s `cache=` parameter; tests use the harness's real store | B: Keep it as `DummyStore`, with D1's check at `set()` and a JSON round-trip on every read so it matches the real store | C: Keep it as `DummyStore` unchanged apart from the rename |
|---|---|---|---|
| Test behavior equals production | Yes: it is production | Close: same values, no SQLite errors or file refusal | No: accepts sets and models, aliases mutations |
| Code to maintain | Less (`dummy.py`, the protocol, the fixture and their tests go) | A second implementation kept in step with the real one | Same as today, drifting further |
| User path for tests | `AppTestHarness` (D6) | Still unsettled (#3697's question) | Still unsettled |
| Breaking | Yes: `hassette.cache.DummyCache` and the `dummy_cache` fixture removed (pre-v1) | Rename only | Rename only |
| What peers do | HA tests: the `hass_storage` fixture fakes the file layer, and its writes JSON-round-trip the data so tests catch unserializable values. AppDaemon: none | HA's round-trip is closest to B | None found: HA's fake round-trips, unlike C |

**Recommendation:** A. The harness already runs the real store in a temp directory, so a second implementation only adds a way for tests to pass where production fails. #3697's answer becomes "use the harness". The pyright probe `tests/pyright_probes/cache_get_typing_probe.py` is rewritten to check only the real classes.
**Pick B instead if** you want users to unit-test code that takes a store without a harness or SQLite, and will maintain the round-trip fake. **Pick C instead if** nothing.
**Reversibility:** easy (re-adding a fake is additive)
**Ratified:** Chose A (delete `DummyCache`, `DummySyncCache`, `CacheProtocol`, the `dummy_cache` fixture and `App.__init__`'s `cache=` parameter; tests use the real store) over B (a faithful in-memory `DummyStore`), to have one store implementation whose test behavior is production behavior, accepting that a test needs SQLite on a temp path. Replacement path (challenge Finding 12): an `AsyncStore` can be constructed on any path and used standalone, outside an app and the harness, and helper code types against `AsyncStore` (or `SyncStore` for the sync facade). The store docs show both, and the breaking-change note names them as the replacements for `CacheProtocol` and `DummyCache`/`dummy_cache`.

### D6: How the harness seeds an app's store and reads it back

**Situation:** The issue's AC is "the testing toolkit can seed values into an app's store and read them back". `AppTestHarness.__aenter__` starts the app, so `on_initialize` has already run by the time a test gets the harness. The most common durable-state use in the corpus is reading stored state in `on_initialize` (`bedtime_state.py`, `garage_proximity`). A seed applied after entry is too late for it. Reading needs nothing new: `harness.app.store.get(...)` works on the real store. A restart can already be simulated by two harnesses sharing `tmp_path`.

**Deciding factor:** Pre-start seeding, which is the gap, with the least new surface.

| | A: An `AppTestHarness(..., store={key: value})` keyword, written through the real store before the app starts; reads via `harness.app.store` (documented, no new method) | B: No new API; document the two-harness restart pattern (first harness writes, second shares `tmp_path`) and `harness.app.store` for reads | C: A, plus `harness.seed_store()` / `harness.read_store()` methods |
|---|---|---|---|
| Seeds before `on_initialize` | Yes | Yes, with a second app run | Yes |
| New public surface | One keyword | None | One keyword, two methods |
| Values pass D1's check | Yes: written through `set()` | Yes | Yes |
| Test reads clearly | `AppTestHarness(MyApp, cfg, store={"last_seen": "..."})` | Two `async with` blocks and a shared directory | Same as A, plus wrappers over `app.store` |
| Matches harness conventions | Keyword like `config=`; `seed_state`/`seed_helper` seed framework state, not app data | Adds nothing to the harness surface | Mirrors `seed_state`, but post-start seeding has no use the store itself doesn't cover |
| What peers do | HA tests: `hass_storage[key] = {...}` before the integration is set up (pre-start dict seed) | None found | None found: HA has no post-start seed helper |

**Recommendation:** A. HA's `hass_storage` pre-start seed is exactly this shape, and the post-start read is already the real API. It closes the AC with one keyword. Seed values go through `set()` with no TTL, so the app's `default_store_ttl` applies, the same as an app write.
**Pick B instead if** you want no harness API change and find the restart pattern clear enough. **Pick C instead if** you want harness methods even where `harness.app.store` already does the job.
**Reversibility:** easy
**Ratified:** Chose A (an `AppTestHarness(..., store={key: value})` keyword written through the real `set()` before the app starts, reads via `harness.app.store`) over B (no new API) and C (extra seed/read methods), to seed before `on_initialize` with one keyword, accepting one new harness parameter. Where the seed runs (sketch comb): the harness constructs the app, opens a standalone `AsyncStore` on the app's store path, writes the seeds through `set()`, closes it, then starts the app. This needs no `App` or lifecycle change, over making `initialize()` idempotent or adding a framework hook.

### D7: Unknown keys in an app entry

**Situation:** Every app entry, from a TOML app table or an env var (`HASSETTE__APPS__<KEY>__<field>`, or a JSON-object value), goes through `clean_explicit_apps` → `clean_app` (`src/hassette/config/config.py`, `src/hassette/utils/app_utils.py`). `clean_app` builds a new dict from a fixed list of keys and **silently drops every other key**. The unknown-key check doesn't catch them either: `unknown_toml_keys` (`src/hassette/config/checks.py`) skips app tables, and `EnvNames.is_known` accepts any app field segment. So after D3's rename, an old `cache_key = "household"` / `cache_shared = true` is dropped without a word, and every app that shared the store silently opens its own. The split is permanent. The hautomate corpus has eight shared-key apps (`~/source/hautomate/config/hassette.toml`). `AppManifest.validate_model_extra` and its `extra="allow"` (`src/hassette/config/classes.py`) look like the merge point, but they only run when `AppManifest` is built directly (the harness and unit tests). Production never reaches them.

**Deciding factor:** Old `cache_key`/`cache_shared` fail startup on every route that can set them, with one list of accepted keys and no migration-only code, reported like every other unknown key.

| | A: Extend the existing unknown-key check to app entries on all three routes (TOML table, env field segment, env JSON value), against `RawAppDict`'s declared keys; delete `validate_model_extra` and make `AppManifest` `extra="forbid"` | B: Reject unknown keys inside `clean_app` (always on); same deletions | C: `AppManifest` `extra="forbid"`, with `clean_app` passing unknown keys through so the model rejects them |
|---|---|---|---|
| Covers TOML, env field and env JSON routes | Yes | Yes | Yes |
| CLI client commands (`strict_inputs=False`, `src/hassette/cli/client.py`) | Lenient, like every other unknown key | A stale key stops `hassette status` | Same as B |
| Error names the source file or env var | Yes, through `format_unknown_keys` | App and key only | pydantic's "Extra inputs are not permitted", no source |
| Accepted-key list | `RawAppDict` (`src/hassette/types/types.py`), the list `clean_app` reads | Same | `AppManifest`'s fields, including `app_key`/`full_path`/`app_config`, which `clean_app` overwrites or ignores |
| Matches how other unknown keys are reported | Yes, one report | No, a second path | No, a second path |
| Migration-only code | None: a permanent rule that also catches typos | None | None |
| What peers do | HA rejects unknown keys at config validation for most integrations; AppDaemon passes app keys through as args | Same | Same |

**Recommendation:** A. It puts the rule where every other unknown key is already reported, so the error names its TOML file or env var and stays lenient for the CLI client. The accepted keys are `RawAppDict`'s declared keys, the same list `clean_app` reads, so no second list has to be kept in step. `validate_model_extra` exists only for direct construction (tests and the harness), and it goes with `extra="allow"` and `ExcludeExtrasMixin` on `AppManifest`.
**Pick B instead if** a stale app key should stop CLI client commands too. **Pick C instead if** the model should own the key list, accepting pydantic's bare error.
**Reversibility:** easy
**Ratified:** Chose A (the unknown-key check covers app entries on all three routes, against `RawAppDict`'s declared keys; `validate_model_extra`, `extra="allow"` and `ExcludeExtrasMixin` on `AppManifest` are deleted and it becomes `extra="forbid"`) over B (a check in `clean_app`) and C (model-owned keys), in challenge Finding 2 and re-challenge Finding 1, to make old keys fail loudly with no migration code. This accepts three things. First, keys outside `RawAppDict` in any app entry now fail startup. Second, the rejection must be raised outside `clean_explicit_apps`' `except ValueError` rewrap, or it reads as "unusable path". Third, no did-you-mean is found for `cache_key`, so the breaking-change note names the `cache_key` → `store_key` rename itself. An env key under an app's `CONFIG__` segment stays the app's own and isn't checked.

## Assumed

- The open-time version gate and refuse-in-place are built. `AsyncCache.initialize()` runs `check_file` (refuses `user_version > SUPPORTED_SCHEMA_VERSION` as `too_new`), then the pragmas and DDL. Evidence: `src/hassette/cache/wrapper.py` (`_setup`, `_check_file`), `src/hassette/utils/aiosqlite_utils.py` (`check_file`), spec 163 (`**Status:** built`).
- Instances sharing a `cache_key` each open their own `AsyncCache` on one file, with no per-path registry. Evidence: spec 163 D-block on #2748 ("no peer keys a registry by file path"); `App.__init__` builds one per instance (`src/hassette/app/app.py`).
- The brief's recovery policy keeps owned data on a read failure, which D1's undecodable-row behavior follows. Evidence: brief, Recovery policy and Deletion; issue #4296 AC 3 (amended per D1).
- The issue's AC 4 asked for a note that a rollback needs the files deleted or restored. D3's path change makes that unnecessary, since a rollback reads its own untouched file (D4). Evidence: issue #4296 AC 4.
- An old and a new Hassette can share a data directory without touching each other's store files, because they use different paths (D3). That resolves spec 163's known issue ("#4296's design states whether old and new processes can share a data directory, and guards it if they can") with no guard. Evidence: `design/specs/163-app-store-refuse-in-place/known-issues.md`; D3.
- hassette-addon issue #7 (open, unmerged) was updated on 2026-12-02 for D3's names: `backup_exclude` gets `*/store/store.db*`, snapshots are `store.snapshot.db`, and its merge gate is the first release containing both #4566 and #4296. It is linked as blocked by #4296. A backup from before #4296 holds `cache.snapshot.db`, which the new restore doesn't look for, so it restores as empty app stores. That is consistent with D4's reset. Evidence: `gh issue view 7 -R NodeJSmith/hassette-addon`.
- `docs/pages/core-concepts/cache/index.md:3` promises values "survive app restarts". Current pages and snippets live in `docs/pages/core-concepts/cache/` (index, patterns, 14 snippets, including `cache_complex_data.py` and `cache_dummy_test.py`). Evidence: the directory listing.
- `self.cache` call sites span `src/` (`app/app.py`, `core/app_change_detector.py`, `utils/loop_guard.py`, `testing/`), `docs/` and `examples/`. Evidence: `grep -rn "self.cache"`.
- A top-level `default_cache_ttl` in `[hassette]` (or `HASSETTE__DEFAULT_CACHE_TTL`) already fails startup through `check_unknown_keys`, with a difflib suggestion that matches `default_store_ttl`. Evidence: `src/hassette/config/checks.py` (`check_unknown_keys`, `find_unknown_keys`, `suggest_toml_name`); `difflib.get_close_matches('default_cache_ttl', ['default_store_ttl'])` returns it.
- The #4294 version gate (merged in #4545, commit `a05c603f`) is in no release yet. Evidence: `git tag --contains a05c603f` is empty (latest tag v0.68.0).

## Build

- [x] Implementation and tests committed
- [x] Snapshot path constants, snapshot name and `ADDON_EXCLUDE_PATTERNS` (`tests/unit/core/test_database_snapshot.py`) match hassette-addon#7's patterns; spec 165's ledger gets an Addendum entry for the rename (challenge Finding 5)
- [x] `hassette.schema.json` regenerated for the renamed config keys
- [x] Docs
- [x] Issue #4296's body updated so AC 2, AC 3 and AC 4 match D1 and D4 (shown to the user before editing)
- [ ] The PR's single `BREAKING CHANGE:` footer covers all of these: `self.cache` → `self.store` and the renamed package and classes (D3); the TOML keys, their startup failure on every route, and the `cache_key` → `store_key` rename named explicitly since no suggestion is printed (D3, D7); the silently unused `default_cache_ttl` ClassVar (D3); the new store path, stores starting empty, the old files left in place, and rollback reading them, provided the `store_*` keys are reverted to `cache_*` (otherwise shared-key apps open their own stores until they are) (D4); values stored as JSON and read back as JSON (D1); the removed `DummyCache`/`DummySyncCache`/`CacheProtocol`/`dummy_cache`/`cache=` and their replacements (D5)
- [x] Ship-time challenge

**Calls made during the build:**
- A new store is detected by the store table being absent (the result of `check_file`), not by the file being absent, and its DDL and `user_version` stamp run in one transaction: an open that failed after SQLite created the file would otherwise leave a JSON-format file at version 0 forever (pre-commit code review). The INFO line keys on the same flag.
- The path helper is `store_path(data_dir, store_key)` in `src/hassette/store/paths.py`. `App` gains no `store_path` property (it would widen `App`'s public surface); the harness seed reads `app.store.db_path` and `app.store.default_ttl`.
- `ScalarT` (the narrowing bound) is defined once in `store/_helpers.py` and shared by `AsyncStore` and `SyncStore`, so the ratified bound can't drift between them.
- `serialize(value, key)` takes the key second, matching `deserialize(blob, key)`.
- `SyncStore.get_or_set` now runs the event-loop guard like the other sync methods; it only reached the guard through `get()` before.
- The test helper `get_app_manifest_for_toml` writes only `APP_ENTRY_KEYS` fields; it used to dump `app_key`/`full_path`, which D7 now rejects.
- The upgrading page's 0.61 "Default Cache Directory" section keeps its history but drops the keep-your-cache steps and their snippet, since a store reset by this release leaves nothing to move. The new "App Cache Renamed to App Store" section carries the migration.
- `docs/pages/core-concepts/configuration` (unknown keys) and `apps/configuration.md` said app-table keys were unchecked or silently ignored; both now describe D7's check.
- Instances sharing a `store_key` open the new file together on the first start after the upgrade, so `_setup` re-checks the table under `BEGIN IMMEDIATE` and only the instance that runs the DDL logs `Created empty store` (ship-time challenge Finding 1). `initialize()` also closes its connections when cancelled mid-setup, so a cancelled open can't keep the write lock (pre-commit code review).
- The configuration page's per-app `forgotten_await_behavior` and `blocking_io_behavior` examples sat beside `config`, where D7 now stops startup; both moved inside `config` (doc persona review).

## Addendum

- 2026-12-03 (#4542, spec 167): `ADDON_EXCLUDE_PATTERNS` in `tests/unit/core/test_database_snapshot.py` was replaced by the exact-name `ADDON_BACKUP_EXCLUDE` in the same file, and the add-on's `data_dir` moved to `/config/data`, so the leftover `cache/cache.db` files stay in the add-on's private `/data`.
- 2026-12-04 (#4597): D1's "Pick B instead if" condition was met. hautomate's move to `self.store` needed its own `TypeAdapter` read helper at 12 call sites, and its tests caught both failure modes D1's table names: a `set[Person]` read checked with `isinstance(raw, set)` (silently always false) and a `dict[str, LightSnapshot]` read used with attribute access (crashes). `AsyncStore`/`SyncStore` `get` and `get_or_set` now take a keyword-only `type=`, as option B describes, and an untyped read still returns the JSON form. A typed read validates the row's JSON bytes (`TypeAdapter(type).validate_json`, the mode D1's probes found a `strict=True` model accepts), a row that doesn't fit raises pydantic's `ValidationError` and is kept, and `default` is returned unvalidated on a miss.
