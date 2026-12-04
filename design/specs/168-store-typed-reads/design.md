# Design: Typed store reads (`type=` on `get` / `get_or_set`)

**Date:** 2026-12-03
**Status:** built
**Mode:** sketch
**Issues:** #4597
**Prior art:** design/research/2026-11-19-persistence-model/research.md

## Summary

`AsyncStore.get`/`get_or_set` and their `SyncStore` twins return plain JSON, whatever was stored (spec 166 D1, option D). Apps that store dataclasses, `set[...]`, `dict[str, Model]` or `whenever` values each hand-roll a `TypeAdapter(...).validate_python(await store.get(key))` helper. An `isinstance(raw, set)` check on the untyped read is always false, so it fails silently. The hautomate migration hit both: a 12-call-site helper and a silent `set[Person]` bug (#4597). That is D1's stated reopening condition ("Pick B instead if apps show repeated `TypeAdapter` boilerplate, or need strict models").

This change adds a keyword-only `type=` to `get` and `get_or_set` on both classes. A typed read returns the stored value validated as that type. Untyped reads, their existing overloads and `set()` are unchanged.

"Challenge Finding N" citations below refer to the `sketch-challenge` record in this directory's `review-log.jsonl`; each decision states the reasoning inline.

Homes:
- **The typed-read validation** is a new free function in `src/hassette/store/_helpers.py`, beside `deserialize`. It reuses the bounded `adapter_for` cache, so both store classes call one implementation. A second free function there serializes a `get_or_set` creator's result and validates it as `T`, returning the validated value and the bytes, so D2's validate-before-write order lives in one place (challenge Finding 4).
- **Row lookup:** `_lookup` in `src/hassette/store/wrapper.py` and `src/hassette/store/sync.py` takes the read's `type` and decodes the row through `decode()` in `_helpers.py` (untyped decode when `type` is `MISSING`, typed validation otherwise), or returns `MISSING` for an absent row. The expired-row delete stays in `_lookup`, before any decode. (Built this way instead of returning bytes; see the build calls.)
- **Miss-path write:** each class's `_write_value` (TTL check, then serialize and upsert) splits its upsert into an upsert-only step that takes already-serialized bytes. The untyped `set()`/`get_or_set` path keeps calling `_write_value` unchanged; the typed miss resolves the TTL the same way (`ttl=0` deletes any existing row first and stores nothing), calls the `_helpers` function above, then calls the upsert-only step (D2).
- **The overloads** go on each class's `get`/`get_or_set`, inside the existing `dup-ignore` blocks. Each class repeats its overloads and user-facing docstring by convention.
- **Error messages:** `exception_message(exc)` in `src/hassette/utils/exception_utils.py`, beside `get_traceback_string`, called where hassette records an exception's message (`utils/execution.py`, `core/app_registry.py`) (D3).
- **Typing pin:** `tests/pyright_probes/store_get_typing_probe.py` gains the typed shapes.
- **Docs:** `docs/pages/core-concepts/store/index.md` ("What Can Be Stored", "How Reads Are Typed"), `patterns.md`, and the snippets that rebuild by hand (`store_rebuild.py`, `store_complex_data.py`, `store_api_response.py`, `store_expiring.py`) lead with `get(key, type=...)`. The untyped JSON read stays documented as the raw path. The silent `is`/`isinstance` trap moves into a warning about untyped reads. `patterns.md` and both `get_or_set` docstrings carry the stale-row recovery (D2).
- **Spec 166:** a dated `## Addendum` entry in `design/specs/166-app-store-json-values/design.md` records that D1's "Pick B instead if" condition was met and points here. Its body is not edited (status `built`).

Out of scope: a typed `set()`, per-key schema registration, inferring a type from `default` (D1 rejected it), and any change to what untyped reads return.

## Posture

- **Failure handling:** loud. A present row that doesn't fit `type` raises and the row is kept, matching D1 and the existing undecodable-row behavior. Typed reads have no fallback to `None` or `default` on mismatch.
- **Compatibility:** additive. Untyped `get()`/`get_or_set()` and their overloads are unchanged. Docs change what they lead with, but no caller breaks. hassette's recorded `error_message` for an exception carrying `__notes__` gains those notes (D3); messages only get longer. The project is pre-V1, so there are no shims either way.
- **Scope:** minimal. `type=` on the four methods, the probe, tests, docs and snippets, the spec 166 Addendum, and the small reader-side `exception_message()` change D3 chose.
- **Rollout:** ships outright. The `feat:` PR title becomes the changelog line.
- **Hardening:** project defaults. Adapters stay in the existing bounded `adapter_for` cache, with no new logging or metrics.
- **Altitude:** `build`. One session builds it.

## Decisions

### D1: How a typed read validates the stored row

**Situation:** The row is JSON bytes. Today `_lookup` decodes them with `pydantic_core.from_json`, which yields plain Python. The issue proposes `TypeAdapter(type).validate_python(decoded)` (lax mode), but its acceptance criteria also require a `strict=True` model to round-trip. A probe (2026-12-03) confirmed spec 166's note: a strict model holding `set[int]`, `tuple[int, str]` and `Instant` **fails** `validate_python` on the decoded form (2 errors) and **passes** `validate_json` on the stored bytes. `validate_python(decoded, strict=False)` also passes, because it overrides the model's own strict config. `set`, `tuple`, enum, `Instant` and `dict[int, str]` round-trip under all three.

**Deciding factor:** The typed read returns what was stored, for every type pydantic can describe, strict models included, without overriding the app's own model config.

| | A: `validate_json` on the stored bytes | B: `validate_python` on the decoded value (lax) | C: `validate_python(decoded, strict=False)` |
|---|---|---|---|
| `strict=True` model round-trips | Yes (JSON mode accepts arrays for sets/tuples, ISO strings for datetimes) | No; fails the issue's acceptance criterion | Yes |
| Respects the app's model config | Yes; pydantic's own mode for JSON input | Yes | No; a strict model silently accepts lax coercions (`"1"` → `1`) it opted out of |
| Parses per typed read | One (bytes → validated value) | Two (bytes → Python → validated value) | Two |
| Change to `_lookup` | Returns the bytes; untyped callers call `deserialize` themselves | None | None |
| Corrupt (non-JSON) row on a typed read | Pydantic's `ValidationError` (`json_invalid`), still a `ValueError` | Today's `ValueError` naming the key, from `deserialize` | Same as B |
| What peers do | msgspec `json.decode(buf, type=T)` and NetDaemon v2 `GetData<T>` (System.Text.Json `Deserialize<T>`) validate from the JSON bytes | hautomate's own `stored.read` helper | No peer found |

**Recommendation:** A. Stored rows are JSON, and `validate_json` is pydantic's mode for JSON input. It is the only option that meets the strict-model criterion without overriding the model's config, it parses once, and both peers with typed reads validate from the bytes. The cost is `_lookup` returning bytes, a small refactor in each class. A corrupt row's error class also changes (still a `ValueError`); D3 decides its message.
**Pick B instead if** strict models don't matter and keeping `_lookup` untouched is worth failing that acceptance criterion. **Pick C instead if** a strict model should be readable even when its stored form only passes lax validation.
**Reversibility:** easy (internal to the store; switching modes later changes only which edge-case rows validate)
**Ratified:** Chose A (`validate_json` on the stored bytes) over B (lax `validate_python` on the decoded value) and C (`validate_python(strict=False)`), to round-trip strict models without overriding the app's model config, accepting that `_lookup` returns bytes in both classes and that a corrupt row on a typed read raises pydantic's `json_invalid` `ValidationError`.

### D2: What `get_or_set(..., type=T)` returns on a miss, and what the creator must return

**Situation:** On a miss today, `get_or_set` writes the creator's result and returns the decoded form of the bytes it just wrote, not the creator's object. Spec 166 ratified that so the first call returns what every later `get` returns. With `type=`, the question is whether a miss validates those written bytes as `T` or hands back the creator's object directly. With `ttl=0` nothing is stored, but today's code still re-serializes the creator's result and returns its decoded form.

**Deciding factor:** The first `get_or_set` call returns exactly what every later typed read of that key returns.

| | A: validate the serialized creator result as `T` before writing it (same validation as a hit); creator typed `-> T` | B: return the creator's object as-is; creator typed `-> T` | C: validate the written bytes; creator untyped (`-> object`) |
|---|---|---|---|
| First call == later typed reads | Yes | No when the round trip changes the value (e.g. a subclass stored via a base field, a naive edge in a custom serializer) | Yes |
| A creator whose output doesn't round-trip as `T` | Fails loudly on the first call; nothing is stored, so the key stays a miss and a fixed creator recovers on its own (challenge Finding 2) | Succeeds on the first call, fails on the next read | Fails loudly on the first call |
| pyright catches a creator returning the wrong type | Yes | Yes | No |
| Cost per miss | One serialize + one `validate_json` | None beyond the write | Same as A |
| Matches spec 166's miss-path rule | Yes (returns the stored form, typed) | No | Yes |
| What peers do | Unknown, searched: msgspec has no store; NetDaemon v2 has no get-or-set | Unknown | Unknown |

**Recommendation:** A. It keeps spec 166's "first call returns what later reads return" rule and surfaces a non-round-tripping creator on the first call, not after a restart. Typing the creator as returning `T` lets pyright catch a creator that returns the wrong thing. The order on a miss is: resolve the TTL (`ttl=0` deletes any existing row and stores nothing, as today), serialize the creator's result, `validate_json` it as `T`, and only then upsert the bytes. A creator result that fails validation raises and leaves no row behind (challenge Finding 2): the write connection is autocommit, so validating after the upsert would commit a row every later typed read raises on. A present row that no longer fits `T` (for example, written before the app's model changed) still raises under the loud posture and the creator isn't called; both `get_or_set` docstrings and `patterns.md` show the recovery: catch `ValidationError`, `delete` the key, retry (challenge Finding 3).
**Pick B instead if** avoiding the extra validate on a miss matters more than first-call consistency. **Pick C instead if** creators should be free to return a raw dict that the read turns into a model.
**Reversibility:** easy
**Ratified:** Chose A (validate the serialized creator result as `T` before upserting it, creator typed `-> T`, `ttl=0` included) over B (return the creator's object) and C (untyped creator), to keep spec 166's rule that the first call returns what every later read returns and to fail a non-round-tripping creator on its first call without storing it (challenge Finding 2, chosen over a compensating delete or documenting the stuck row), accepting one `validate_json` per miss and splitting serialize from upsert in each class's miss path. Kept the loud posture for a present row that no longer fits `T` (challenge Finding 3, chosen over treating it as a miss or an opt-in recompute keyword), accepting that such a row raises until the app deletes it, with the recovery documented. Accepted as a known limitation (challenge Finding 11) that two instances sharing a `store_key` that miss at the same moment each run their creator and return their own result while the last write persists, so "first call == later reads" holds per caller, not per key; the race predates this change.

### D3: What a typed read raises when the row doesn't fit `type`

**Situation:** Under the loud posture, a mismatched row raises and is kept. Pydantic raises `ValidationError` (a `ValueError` subclass), and its message is titled with the type (`1 validation error for int`) but doesn't name the store key. Every store error today names the key (`deserialize`: `Stored value for key 'k' is not valid JSON...`; `serialize`: `Can't store a X under key 'k'`). Under D1-A, a corrupt non-JSON row on a typed read also arrives as a `ValidationError` (`json_invalid`). Posture's loud stance already settles which rows raise: a present row that no longer fits `T` (e.g. written before the app's model changed) and a stored `null` read with a `T` that doesn't admit `None` both raise (the latter recorded in D4). This decision is only about what the raised error carries. Probe (2026-12-03): `ValidationError.from_exception_data(title, exc.errors())` can retitle the error, but rebuilding from `errors()` has known caveats for custom-validator contexts.

**Deciding factor:** Every surface that shows the error names the failing key (logged traceback, CLI error columns, UI table rows), and callers can still catch it the way pydantic users do.

| | A: let `ValidationError` propagate unchanged | B: re-raise the same `ValidationError` with a note (`exc.add_note(f"reading store key {key!r} as {type!r}")`) | C: wrap in `ValueError` naming key and type, `from exc` | D: B's note, plus hassette's error recording appends `__notes__` to the stored message |
|---|---|---|---|---|
| Key visible in a logged traceback | No (only the call site's source line) | Yes; Python 3.11+ prints notes with the traceback | Yes | Yes |
| Key in `str(exc)` | No | No; notes aren't part of `str()` | Yes | No |
| Key in hassette's recorded `error_message` (CLI `log`/`executions`/`app` columns, UI table rows) | No | No; it is `str(exc)` | Yes | Yes |
| `except ValidationError` / `.errors()` still work | Yes | Yes | No; it moves to `__cause__` | Yes |
| `except ValueError` works | Yes | Yes | Yes | Yes |
| Code | None | One line in the typed-validate helper | A few lines plus a message format | B's line, plus a small message helper used at hassette's three exception-to-message sites |
| What peers do | msgspec raises its `ValidationError` with a JSON path, no outer context; NetDaemon v2 lets `JsonException` propagate | No peer found | hassette's own `deserialize`/`serialize` wrapping | No peer found; Python's own `traceback` module prints notes |

**Recommendation:** D. The note says which side failed. A stored row that doesn't fit reads `reading store key 'k' as T`. A `get_or_set` creator result that doesn't fit reads `creator result for store key 'k' does not fit T; nothing was stored` (D2 validates before writing), so the reader knows whether to fix the creator or delete a stale row (challenge Finding 5). Re-raising the same `ValidationError` keeps pydantic's exception type and `.errors()`. The note reaches the logged traceback: `utils/execution.py` stores `traceback.format_exc()`, which prints notes, and `core/command_executor.py` logs it with `logger.error`. hassette's recorded `error_message` is `str(exc)`, which never includes notes, so the CLI error columns and UI table rows would lose the key (challenge Finding 7). D fixes that at the reader: a new `exception_message(exc)` in `src/hassette/utils/exception_utils.py` returns `str(exc)` with any `__notes__` appended on their own lines, and the three sites that turn an exception into a stored message call it: `utils/execution.py` (the timeout and error branches) and `core/app_registry.py` (app init failures). Any exception carrying notes benefits, not only the store's.
**Pick A instead if** you want zero store-specific behavior on the typed path. **Pick B instead if** this PR must stay store-only; the CLI and UI table messages then lack the key. **Pick C instead if** the key must appear in `str(exc)` itself, e.g. for apps that log `f"{exc}"` without a traceback.
**Reversibility:** easy
**Ratified:** Chose D (re-raise the same `ValidationError` with a note naming the key, distinct for a stored row and a creator result, plus `exception_message()` appending `__notes__` at hassette's three exception-to-message sites) over A (propagate unchanged), B (note only) and C (wrap in `ValueError`), to name the key on every surface while keeping `except ValidationError` and `.errors()`, accepting a small framework-wide change to recorded error messages (any exception with notes now shows them) and that `str(exc)` itself doesn't name the key.

### D4: How the typed overloads type `default`

**Situation:** `default` applies only when the row is missing or expired, and spec 166 rejected having it convert present rows. With `type=T`, a missing row returns `default`, which may not be a `T` (`None`, a sentinel, an empty `set()`).

**Deciding factor:** The return type tells the truth about what can come back.

| | A: `get(key, *, type: type[T]) -> T \| None` and `get(key, default: D, *, type: type[T]) -> T \| D`; default returned as-is | B: `default: T` (same type variable) -> `T`; default returned as-is | C: as A, but validate `default` through `type` too |
|---|---|---|---|
| Return type honest | Yes | No: pyright solves `T` from both arguments, so a mismatched default widens `T` silently | Yes |
| `get(k, default=set(), type=set[P])` | `set[P] \| set[Unknown]` (probe) | `set[P]` | `set[P]` |
| Runtime cost | None | None | A validate on every miss |
| Consistent with spec 166 | Yes (default untouched) | Yes | Departs: `default` is now converted |
| What peers do | msgspec has no default; pydantic-settings returns defaults unvalidated unless `validate_default=True` | Unknown | pydantic `validate_default=True` (opt-in) |

**Recommendation:** A. It's what the issue proposes and the return type tells the truth. A caller who wants a plain `T` passes a default of type `T` and gets `T | T`, which is `T`. The `set[Unknown]` wrinkle goes away with a typed empty value (`set[P]()`).
**Pick B instead if** a clean `T` for the common "empty container default" case outweighs letting a mismatched default widen `T` silently. **Pick C instead if** defaults should be guaranteed to be `T` at runtime.
**Reversibility:** easy (typing-only for A↔B)
**Ratified:** Chose A (`T | None` without a default, `T | D` with one, default returned unvalidated) over B (`default: T`) and C (validate the default), to keep the return type honest and spec 166's "default only fills a missing row" rule, accepting `set[P] | set[Unknown]` for an untyped empty default. The `None` in `T | None` means only a missing or expired row: a stored `null` read with a `T` that doesn't admit `None` raises like any non-fitting row, as pydantic and msgspec do (challenge Finding 8, chosen over special-casing a stored null). Both classes' typed docstrings say so and a test pins it, accepting that optional reads use `type=X | None`, which D5 types as `Any`.

### D5: Which type forms `type=` accepts

**Situation:** A `type: type[T]` parameter accepts classes and generic aliases (`set[Person]`, `dict[str, Model]`, `tuple[float, float]`). A pyright probe (2026-12-03) showed it **rejects** `Instant | None`, `Literal["a", "b"]` and `Annotated[...]` with `reportArgumentType`. Pydantic validates all of them at runtime, and `adapter_for` caches them (they're hashable). An optional value (`last_seen: Instant | None`) is common app state. PEP 747 `TypeForm` would type these properly, but it isn't in `typing` yet and pyright supports it only as an experimental feature.

**Deciding factor:** Every type pydantic can validate is readable, without giving up `T` narrowing for the common case.

| | A: `type[T]` only | B: `type[T]` overloads plus a fallback overload `type: Any` returning `Any` | C: `TypeForm[T]` from `typing_extensions` |
|---|---|---|---|
| `set[P]`, models, dataclasses narrow to `T` | Yes | Yes | Yes |
| `Instant \| None`, `Literal`, `Annotated` | pyright error; app wraps in a model or uses an untyped read | Accepted, typed `Any` | Accepted and narrowed |
| Overloads added per method | 2 on `get`, 1 on `get_or_set` | 4 on `get`, 2 on `get_or_set` | Same as A |
| Toolchain risk | None | None | Experimental pyright flag; users on mypy or older pyright see errors |
| What peers do | NetDaemon v2 `GetData<T>` (generic only) | pydantic `TypeAdapter.__init__` and msgspec `decode` both pair a `type[T]` overload with an `Any` one | Not yet adopted by pydantic or msgspec |

**Recommendation:** B. It matches pydantic's and msgspec's own signatures, keeps every type pydantic validates readable, and still narrows the common class and generic-alias cases. A union read comes back `Any`, so the app annotates the variable. The cost is extra overloads inside the existing `dup-ignore` blocks. The implementation's `type=` default is the existing `MISSING` sentinel from `_helpers.py`, not `None`, so `type=None` is a real typed read that validates as `None` (a stored non-null row raises) and can't silently mean "untyped" (challenge Finding 6).
**Pick A instead if** fewer overloads matter more than optional and `Literal` reads, which apps would then wrap in a model. **Pick C instead if** you're willing to ask users to enable experimental pyright features.
**Reversibility:** easy (adding overloads later is additive; moving to `TypeForm` once PEP 747 lands is additive too)
**Ratified:** Chose B (`type[T]` overloads plus an `Any`-typed fallback returning `Any`, with `MISSING` as the untyped default so `type=None` validates as `None`) over A (`type[T]` only) and C (`TypeForm[T]`), to keep every pydantic-validatable type readable while narrowing classes and generic aliases, matching pydantic's and msgspec's signatures, accepting extra overloads per method, that union/`Literal`/`Annotated` reads type as `Any`, and (challenge Finding 10, known limitation) that an `Annotated` with unhashable metadata raises `TypeError: unhashable type` from the adapter cache.

### D6: The keyword's name

**Situation:** Callers will write the keyword at every typed read. The issue proposes `type=`. It shadows the builtin inside the method body only, and hassette's implementation doesn't call `type()` there.

**Deciding factor:** What callers already know from the libraries they use.

**Recommendation:** `type=`, matching msgspec's `decode(buf, type=T)` and pydantic's `TypeAdapter(type)` parameter name.
**Pick `as_=`/`type_=` instead if** builtin shadowing in the signature bothers you more than matching peers.
**Reversibility:** hard once released (a caller-visible keyword), though pre-V1 allows a clean rename
**Ratified:** Chose `type=` over `type_=`/`as_=`, to match msgspec and pydantic's `TypeAdapter`, accepting that the parameter shadows the builtin inside the method body.

## Assumed

- The stored bytes are always JSON written by `serialize` (`pydantic_core.to_json` with `adapter_for`'s `dump_python(mode="json")` fallback). Evidence: `src/hassette/store/_helpers.py` `serialize`/`json_fallback`; spec 166 D1.
- `adapter_for` is a bounded `functools.lru_cache` keyed by type, sized by `ADAPTER_CACHE_SIZE`, and accepts generic aliases and unions (hashable). An `Annotated[...]` with unhashable metadata (a list or dict) is the exception: the cache lookup raises `TypeError: unhashable type`; see D5. Evidence: `src/hassette/store/_helpers.py` `adapter_for`; probe 2026-12-03.
- `_lookup` deletes an expired row before decoding, so an expired undecodable row never raises; that ordering must survive `_lookup` returning bytes. A test per class pins it for typed reads: an expired row whose bytes would fail the typed validation reads as a miss (returns the default) and the row is gone (challenge Finding 9). Evidence: `wrapper.py` `AsyncStore._lookup`, `sync.py` `SyncStore._lookup` docstrings; spec 166 D1 behavior list.
- An undecodable row on `get_or_set` raises and doesn't call the creator. That holds for typed reads too. Evidence: spec 166 D1; `get_or_set` docstrings.
- `SyncStore` methods call `guard_not_in_event_loop` first; typed overloads share the same implementation, so the guard covers them. Evidence: `src/hassette/store/sync.py` `get`/`get_or_set`.
- Each store class repeats its `@overload` set and user-facing docstring by convention, inside `dup-ignore` markers. Evidence: `wrapper.py`/`sync.py` `dup-ignore-start` comments; CLAUDE.md Code Style ("User-facing API methods keep their full docstrings").
- The existing untyped overload shapes are pinned by the pyright probe and must keep their results. Evidence: `tests/pyright_probes/store_get_typing_probe.py`.
- The issue's acceptance criteria list the types tests must cover: dataclass, `set[...]`, `tuple[...]`, a `whenever` type, an enum, a `strict=True` model, and a mismatched row that raises while the row is kept. Evidence: #4597 body.
- hassette records a failed execution's traceback with `traceback.format_exc()` and logs it with `logger.error`; Python 3.11+ traceback formatting prints `__notes__`. The recorded `error_message` is `str(exc)`, which doesn't. Evidence: `src/hassette/utils/execution.py` (error branch), `src/hassette/core/command_executor.py` `log_error`, `src/hassette/core/app_registry.py` (app init failure record); CLAUDE.md targets 3.11+. The traceback is kept only when the exception isn't one of the executor's `known_errors`: app-tier commands pass `(DependencyError, HassetteError)` and framework-tier `()` (`core/command_executor.py`, `track_execution` call), and pydantic's `ValidationError` is neither, so a typed-read failure keeps its traceback.

## Build

- [x] Implementation and tests committed
- [x] Docs
- [x] Ship-time challenge

**Calls made during the build:**
- Built as a follow-up to #4600: the autofixer shipped #4597 from the issue (merged 2026-12-04, before this ledger was committed). It matched D1, D4 and D6 but wrote before validating on a miss, used one note for both failure sides, had no `exception_message()`, accepted only `type[T]`, and treated `type=None` as untyped. This build brings D2, D3 and D5 into line on top of it.
- `_lookup` takes `value_type` and decodes through `decode()` after the expired-row delete, instead of returning bytes for each caller to decode as D1 described. That leaves one decode site rather than a branch in each of the four callers, and keeps every behavior D1 specifies; tests pin the expired-row ordering per class. D1's `**Ratified:**` sentence stays as the record of what was approved.
- One upsert-only `_upsert(key, blob, resolved_ttl)` per class replaces `_write_value`, and `set()` resolves the TTL then calls it too. Both write paths share one shape, and `set()`'s ttl-first order is unchanged.
- `get` has one `Any` fallback overload with `default: object = ...` rather than two (D5's table counted 4 on `get`; 3 typed ones cover the same calls).
- The ledger's D2 table says pyright catches a creator returning the wrong type. It doesn't: pyright widens `T` to both types (`get_or_set(k, str_creator, type=int)` reads as `str | int`), because the positional `creator` is solved before the keyword `type=`. The probe pins the widening; the mistake still surfaces wherever the caller uses the result as `T`. The creator is still typed `-> T`, as ratified.
- The stored-row note reads `Stored value for key 'k' can't be read as T; the row is kept.` rather than D3's example text, because it also says the row was kept, which points the reader to the stale-row recovery; it still names the key and the failing side, as D3 requires. The creator-result note uses D3's text.
- `exception_message()` replaces `str(exc)` at every site that turns a real exception into a recorded or displayed message, beyond D3's three named sites, since D3's deciding factor is every surface: the bus and scheduler predicate-failure records (`core/bus_service.py`, `core/scheduler_dispatch.py`), `extract_exception_fields` (`events/hassette.py`, which feeds the service and app status events and the UI's app status push), `failure_reason` (`core/app_lifecycle_common.py`, outcome reasons) and `describe_error` (`utils/service_utils.py`, wave-failure causes). Sites that stringify exceptions the framework builds on the spot (no notes) and log lines that already attach the traceback keep `str()`. It skips empty parts, so an exception with no message still falls back to its callers' defaults.
- The stale-row recovery is a new snippet, `store_stale_row.py`, shown in a new `patterns.md` troubleshooting section, and `index.md` links to it.
