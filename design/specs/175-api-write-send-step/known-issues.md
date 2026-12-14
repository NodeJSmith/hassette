# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A WebSocket write payload key named `record` or `retry_on_timeout` leaves the row `pending`

Status: open
Recorded: 2026-12-14 (4738)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/api/api.py
- src/hassette/api/helpers.py

Issue:
`Api.send_write` splats a WebSocket write's payload into the transport call (`ws_send_and_wait(retry_on_timeout=False, record=record, **request.payload)`, and likewise `ws_send_json`). A payload with a top-level `record` or `retry_on_timeout` key raises `TypeError` while the call is built, before the transport's own error handling, so the `api_writes` row stays `pending`. Only helper payloads put caller- or HA-controlled keys at the top level (`call_service` nests user data under `service_data`), and no helper params model or HA helper schema has either key. The caller still sees a loud `TypeError`.

Why deferred:
No current or plausible payload carries those keys, and the residue is one stale telemetry row. Catching `TypeError` around the transport call is wrong: a record keeps its first outcome, so a post-send `TypeError` would win over the real outcome. Not a regression: the old `_ws_helper_call` had the same hole.

Recommended follow-up:
If a helper schema gains such a key, or when #1347 reshapes the transport seam, have the WebSocket transports take the payload as one dict argument (`ws_send_and_wait(payload, *, retry_on_timeout=..., record=...)`) so the collision can't happen.

Acceptance criteria:
- A WebSocket write whose payload has a top-level `record` or `retry_on_timeout` key is sent with that key intact and its row resolves.

## KI-002: Patching `Api.post_rest_request` no longer intercepts `set_state`

Status: open
Recorded: 2026-12-14 (4738)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/api/api.py
- src/hassette/api/entity_data.py

Issue:
`set_state` used to send through `self.post_rest_request`; it now goes through `send_write`, which calls `rest_request("POST", ...)` directly. A user test that patched `post_rest_request` on a real `Api` to intercept `set_state` silently misses it after upgrading.

Why deferred:
The posture lets the internal transports change freely, `post_rest_request` is documented as unsupported for app code, and users testing through `AppTestHarness` (`RecordingApi`) are unaffected.

Recommended follow-up:
None unless a user reports it; then point them at `AppTestHarness` or at patching `rest_request`.

Acceptance criteria:
- A user report is answered with the supported way to intercept `set_state`.

## KI-003: A helper field named `type` is silently dropped from the payload

Status: open
Recorded: 2026-12-14 (4738)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/api/helpers.py

Issue:
Helper write payloads are built `{**fields, "type": ...}`, so a field named `type` is overwritten by the command. Before this change the same collision raised a duplicate-keyword `TypeError`.

Why deferred:
No helper params model or stored helper item has a `type` field (checked `src/hassette/models/helpers`), and the payload order guarantees the command sent is always the one the method names. Putting `type` first instead would let a field replace the command, which is worse.

Recommended follow-up:
If Home Assistant adds a `type` field to a helper schema, raise `TypeError` when `fields` contains `type`, before `send_write`, or rename the field in the params model.

Acceptance criteria:
- A helper write whose fields include `type` either fails loudly before sending or sends the field under a non-colliding name.
