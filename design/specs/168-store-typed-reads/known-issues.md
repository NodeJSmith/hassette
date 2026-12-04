# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A `type=` pydantic can't build an adapter for is reported late

Status: open
Recorded: 2026-12-04 (4597)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/store/_helpers.py
- src/hassette/store/wrapper.py
- src/hassette/store/sync.py

Issue:
`adapter_for(type)` is first called on a present row (`decode`) or after `get_or_set`'s creator has run (`read_back_created`). So `get(k, type=Bad)` on a miss returns the default, and `get_or_set(k, creator, type=Bad)` runs the creator once before raising `PydanticSchemaGenerationError` (or D5's `TypeError: unhashable type`). Nothing is stored.

Why deferred:
It needs an unusual type form (a class with no pydantic schema, or an `Annotated` with unhashable metadata; common `Annotated` forms are hashable). It fails loudly on the first `get_or_set` and loses no data.

Recommended follow-up:
If apps hit it, or creators with costly side effects make one wasted run matter, call `adapter_for(type)` before `_lookup` in `get` and `get_or_set` in both classes when `type` is not `MISSING`.

Acceptance criteria:
- A `get` miss and a `get_or_set` with an unsupported `type=` raise before any I/O and before the creator runs.

## KI-002: `exception_message()` assumes `__notes__` is a list of strings

Status: open
Recorded: 2026-12-04 (4597)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/utils/exception_utils.py

Issue:
`exception_message` iterates `__notes__`. An exception whose `__notes__` was assigned by hand to a `str` produces one line per character; a non-iterable value raises `TypeError` inside the error-recording path, chained to the original exception.

Why deferred:
`add_note()` refuses a non-list `__notes__`, so only direct assignment triggers it, and the failure is loud.

Recommended follow-up:
If a library in an app's dependency tree is found assigning `__notes__` directly, iterate the notes only when they are a `list` or `tuple`.

Acceptance criteria:
- An exception with `__notes__` set to a string or an int records `str(exc)` without raising.

## KI-003: Typed-read failures record the offending stored value

Status: open
Recorded: 2026-12-04 (4597)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/utils/exception_utils.py
- src/hassette/utils/execution.py

Issue:
`str()` of a pydantic `ValidationError` includes `input_value` reprs (truncated), so a typed-read failure writes stored data into `error_message` in the telemetry DB, CLI and UI. Any handler-raised `ValidationError` already did this.

Why deferred:
Hassette's data is personal and deployments are single-user, so the recorded value helps debugging and exposes nothing to anyone else. Pydantic's `hide_input_in_errors` can't be set on a `BaseModel` type through `TypeAdapter`, so redaction would take extra code.

Recommended follow-up:
If hassette gains shared or multi-user deployments where telemetry is visible to people other than the data's owner, strip input values from recorded `ValidationError` messages.

Acceptance criteria:
- A typed-read failure's recorded `error_message` names the key and type but not the stored value.
