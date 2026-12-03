# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: The fallback serializer drops subclass fields inside custom-schema types

Status: open
Recorded: 2026-12-03 (4296)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/store/_helpers.py

Issue:
`serialize()` passes `serialize_as_any=True` to `pydantic_core.to_json`, but `json_fallback` dumps through `TypeAdapter.dump_python(mode="json")` without it. A model subclass held inside a type that only the fallback serializes (a class with a hand-written `__get_pydantic_core_schema__` whose serializer returns a base-annotated model) is written with its base fields only, silently.

Why deferred:
Passing `serialize_as_any=True` in the fallback makes pydantic raise "Unable to serialize unknown type" for `whenever.Instant` and `ZonedDateTime`, which D1 supports. The trigger needs a hand-written core schema. The user accepted it at the ship-time challenge (Finding 5); both docstrings state the limit.

Recommended follow-up:
If a user reports it, find a fallback-path change that keeps subclass fields without breaking `whenever` types.

Acceptance criteria:
- A test stores a custom-schema wrapper holding a subclass and reads back the subclass's fields, and the `whenever` round-trip tests still pass.

## KI-002: Scalar `get` narrowing trusts the default's type for a row written as another type

Status: open
Recorded: 2026-12-03 (4296)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/store/_helpers.py
- src/hassette/store/wrapper.py
- src/hassette/store/sync.py

Issue:
`get(key, default: ScalarT) -> ScalarT` types a present row as the default's type. A row written as a `Decimal`, `Path`, `UUID` or `bytes` and read with `default=0` comes back as `str` but is typed `int`. (The `StrEnum`/`IntEnum` default case is part of D1's ratified acceptance and is documented.)

Why deferred:
It needs a caller to pass a default of a different type than the one stored. NetDaemon's `GetData<T>` trusts the caller the same way. The user accepted it at the ship-time challenge (Finding 6).

Recommended follow-up:
If it shows up in real apps, add a sentence to the store docs' typing section, or an overload that returns `JsonValue` for the affected cases.

Acceptance criteria:
- The docs or the overloads make the mismatch visible to the caller.

## KI-003: Direct `AppManifest(...)` construction with extra fields now raises, without an upgrade note

Status: open
Recorded: 2026-12-03 (4296)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/config/classes.py
- docs/pages/operating/upgrading.md

Issue:
`AppManifest` moved from `extra="allow"` (warn and merge into `app_config`) to `extra="forbid"`. Code that builds `AppManifest(..., some_key=1)` directly now gets a pydantic `ValidationError`. The upgrade notes cover D7's effect on config files only.

Why deferred:
The error is loud and names the field. `AppManifest` isn't documented as a type users construct, and the hautomate corpus builds it with valid fields only. The user accepted it at the ship-time challenge (Finding 8).

Recommended follow-up:
Add an upgrade note if a user reports hitting it.

Acceptance criteria:
- The upgrade page mentions that direct `AppManifest` construction rejects extra fields.
