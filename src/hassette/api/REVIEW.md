# REVIEW.md — api/

## Sync Wrapper Parameter Forwarding
Does each sync wrapper in `src/hassette/api/sync.py` forward every parameter
from the corresponding async method on `Api` (`src/hassette/api/api.py` and its
mixin modules `service_calls.py` and `entity_data.py`)? A wrapper that omits or renames a newly-added parameter silently drops that feature for sync
handlers. Codex has caught double-timeout and missing-parameter bugs in this
layer.

## Write Call Sites and Re-send
`ws_send_and_wait` re-sends on a response timeout unless the caller passes
`retry_on_timeout=False`. Named writes go through `Api.send_write`
(`src/hassette/api/api.py`), which always passes `False` for waited writes, the
helper writes in `src/hassette/api/helpers.py` included. Does any new call that
can have a side effect reach `ws_send_and_wait` some other way, inheriting the
re-sending default and risking applying the command twice? Does any `except`
added on these paths catch one delivery state (`CommandNotSentError`,
`CommandRejectedError`, `OutcomeUnknownError`) and re-raise it as another,
erasing what the caller needs to know about whether the command applied?

## Write Records
Every named write builds an `ApiWrite` (`src/hassette/api/writes.py`) and sends
it with `Api.send_write`, which begins its record and resolves it on every path.
Does a new or changed write in `service_calls.py`, `entity_data.py`,
`helpers.py`, or an entity action call a transport (`ws_send_and_wait`,
`ws_send_json`, `rest_request`) directly instead? That write is missing from the
execution's API writes with nothing to show it was dropped. Are its `target` and
`data` taken from the caller's own payload rather than the unwrapped wire
request, so a `SecretStr` stays masked in the record? Does a write that reads
first do its read inside `prepare`, so a failed read still records `not_sent`?

## Mode Interaction
When two API options can be combined (e.g., `return_response` + `wait_for_ack`
in `src/hassette/api/service_calls.py`), is each combination explicitly handled? An
unhandled combination can send the wrong payload or raise an error the caller
doesn't expect.

## Helper Client Domain Coverage
`src/hassette/api/helpers.py`'s `HelperClient` has `@overload` declarations per
supported HA helper domain. When `list`/`create`/`update`/`delete` are called
with a domain not covered by an overload, does the call succeed with `Any` typing
(hiding a possible runtime error), or does the type checker catch it?
